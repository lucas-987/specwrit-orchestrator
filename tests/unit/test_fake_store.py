from datetime import UTC, datetime, timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation, TicketAttempt
from orchestrator.core.model.decision import Decision, Severity
from orchestrator.core.model.snapshot import Hold, HoldReason, Pause, PauseCause
from orchestrator.core.model.tracker_actions import MoveTicket, PostComment, TrackerAction
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.ports.store import (
    AttemptTransition,
    DecisionEntry,
    NoSuchAttempt,
    NoSuchNotification,
    NotificationPayload,
    OutboxEntry,
    Store,
)
from support.fakes import FakeStore

NOW = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
ALPHA = ProjectId("alpha")
BETA = ProjectId("beta")
ALPHA_10 = TicketKey("ALPHA-10")
SESSION = SessionId("ALPHA-10")
SUBMIT = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.SUBMIT)
COMMENT = PostComment(issue=ALPHA_10, text="Changes addressed")
BLOCK = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.BLOCK)


def record(
    number: int = 1,
    session: SessionId = SESSION,
    state: AttemptState = AttemptState.RUNNING,
    pending: tuple[TrackerAction, ...] = (),
) -> TicketAttempt:
    return TicketAttempt(
        session=session,
        attempt=Attempt(number),
        ticket=ALPHA_10,
        milestone=Milestone("M1"),
        situation=Situation.START_TICKET,
        state=state,
        requested_at=NOW,
        profile="work",
        image="agent-runner",
        argv=("claude", "-p"),
        pending_tracker_actions=pending,
    )


def test_the_fake_is_accepted_where_the_protocol_is_expected() -> None:
    store: Store = FakeStore()

    assert store is not None


def test_an_attempt_outcome_and_its_pending_actions_are_stored_together() -> None:
    store = FakeStore()
    delivered = record(state=AttemptState.DELIVERED, pending=(SUBMIT, COMMENT))

    store.save_attempt(ALPHA, delivered)

    [stored] = store.attempts(ALPHA)
    assert stored == delivered
    assert stored.state is AttemptState.DELIVERED
    assert stored.pending_tracker_actions == (SUBMIT, COMMENT)


def test_saving_an_attempt_again_replaces_it_in_place() -> None:
    store = FakeStore()
    store.save_attempt(ALPHA, record(1))
    store.save_attempt(ALPHA, record(2))

    store.save_attempt(ALPHA, record(1, state=AttemptState.FAILED))

    assert [(a.attempt, a.state) for a in store.attempts(ALPHA)] == [
        (Attempt(1), AttemptState.FAILED),
        (Attempt(2), AttemptState.RUNNING),
    ]


def test_the_attempts_of_a_project_are_not_those_of_another() -> None:
    store = FakeStore()
    store.save_attempt(ALPHA, record())

    assert store.attempts(BETA) == ()


def test_removing_one_applied_action_leaves_the_others_in_order() -> None:
    store = FakeStore()
    store.save_attempt(ALPHA, record(pending=(SUBMIT, COMMENT, BLOCK)))

    store.remove_pending(SESSION, Attempt(1), COMMENT)

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT, BLOCK)


def test_removing_an_action_that_is_not_pending_changes_nothing() -> None:
    store = FakeStore()
    store.save_attempt(ALPHA, record(pending=(SUBMIT,)))

    store.remove_pending(SESSION, Attempt(1), COMMENT)

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT,)


def test_removing_an_action_of_an_unknown_attempt_is_refused() -> None:
    store = FakeStore()

    with pytest.raises(NoSuchAttempt) as caught:
        store.remove_pending(SESSION, Attempt(1), SUBMIT)

    assert (caught.value.session, caught.value.attempt) == (SESSION, Attempt(1))
    assert str(caught.value) == "no attempt 1 of the session ALPHA-10"


def test_the_transitions_of_an_attempt_are_numbered_and_chained_in_order() -> None:
    store = FakeStore()
    store.save_attempt(ALPHA, record())
    later = NOW + timedelta(minutes=1)

    store.record_transition(SESSION, Attempt(1), AttemptState.REQUESTED, NOW, None)
    store.record_transition(SESSION, Attempt(1), AttemptState.PREPARING, later, "moved")

    assert store.transitions(SESSION, Attempt(1)) == (
        AttemptTransition(
            attempt_id="ALPHA-10-a1",
            seq=1,
            from_state=None,
            to_state=AttemptState.REQUESTED,
            at=NOW,
            reason=None,
        ),
        AttemptTransition(
            attempt_id="ALPHA-10-a1",
            seq=2,
            from_state=AttemptState.REQUESTED,
            to_state=AttemptState.PREPARING,
            at=later,
            reason="moved",
        ),
    )


def test_a_transition_of_an_unknown_attempt_is_refused() -> None:
    store = FakeStore()

    with pytest.raises(NoSuchAttempt):
        store.record_transition(SESSION, Attempt(1), AttemptState.REQUESTED, NOW, None)


def test_an_attempt_without_transition_has_none() -> None:
    store = FakeStore()
    store.save_attempt(ALPHA, record())

    assert store.transitions(SESSION, Attempt(1)) == ()


def test_a_hold_is_kept_per_project_and_released_by_ticket() -> None:
    store = FakeStore()
    hold = Hold(ticket=ALPHA_10, reason=HoldReason.ORPHAN, held_at=NOW, held_state_entered_at=NOW)

    store.put_hold(ALPHA, hold)

    assert store.holds(ALPHA) == (hold,)
    assert store.holds(BETA) == ()
    store.release_hold(ALPHA_10)
    assert store.holds(ALPHA) == ()


def test_putting_a_hold_on_a_held_ticket_replaces_it() -> None:
    store = FakeStore()
    first = Hold(ticket=ALPHA_10, reason=HoldReason.ORPHAN, held_at=NOW, held_state_entered_at=NOW)
    second = Hold(
        ticket=ALPHA_10, reason=HoldReason.TIMED_OUT, held_at=NOW, held_state_entered_at=NOW
    )

    store.put_hold(ALPHA, first)
    store.put_hold(ALPHA, second)

    assert store.holds(ALPHA) == (second,)


def test_releasing_a_ticket_that_is_not_held_changes_nothing() -> None:
    store = FakeStore()

    store.release_hold(ALPHA_10)

    assert store.holds(ALPHA) == ()


def test_a_pause_is_kept_per_project_until_cleared() -> None:
    store = FakeStore()
    pause = Pause(cause=PauseCause.USAGE_LIMIT, since=NOW, until=NOW + timedelta(hours=5))
    assert store.pause(ALPHA) is None

    store.set_pause(ALPHA, pause)

    assert store.pause(ALPHA) == pause
    assert store.pause(BETA) is None
    store.clear_pause(ALPHA)
    assert store.pause(ALPHA) is None


def test_the_kill_switch_is_off_until_set_and_can_be_cleared() -> None:
    store = FakeStore()
    assert store.kill_switch() is False

    store.set_kill_switch(True)
    assert store.kill_switch() is True

    store.set_kill_switch(False)
    assert store.kill_switch() is False


def test_the_decisions_of_a_project_are_kept_in_order() -> None:
    store = FakeStore()
    first = DecisionEntry(
        id="d1",
        project=ALPHA,
        at=NOW,
        dry_run=True,
        snapshot_digest="abc",
        decision=Decision(actions=(), phases={}),
    )
    second = DecisionEntry(
        id="d2",
        project=ALPHA,
        at=NOW,
        dry_run=False,
        snapshot_digest="def",
        decision=Decision(actions=(), phases={}),
    )

    store.record_decision(first)
    store.record_decision(second)

    assert store.decisions(ALPHA) == (first, second)
    assert store.decisions(BETA) == ()


def test_a_queued_notification_is_unsent_until_marked_sent() -> None:
    store = FakeStore()

    queued = store.enqueue(
        "ticket.held", "ALPHA-10", Severity.WARNING, NotificationPayload("held"), NOW
    )

    assert queued == OutboxEntry(
        id=1,
        event="ticket.held",
        subject="ALPHA-10",
        severity=Severity.WARNING,
        payload=NotificationPayload("held"),
        created_at=NOW,
    )
    assert store.unsent() == (queued,)
    store.mark_sent(1, NOW + timedelta(seconds=2))
    assert store.unsent() == ()


def test_a_failed_send_counts_an_attempt_and_keeps_the_error_and_the_entry_unsent() -> None:
    store = FakeStore()
    store.enqueue("a", "s", Severity.INFO, NotificationPayload("m"), NOW)
    store.enqueue("b", "s", Severity.INFO, NotificationPayload("m"), NOW)

    store.mark_failed(1, "timeout")
    store.mark_failed(1, "refused")

    assert [(e.id, e.attempts, e.last_error) for e in store.unsent()] == [
        (1, 2, "refused"),
        (2, 0, None),
    ]


@pytest.mark.parametrize("call", ["sent", "failed"])
def test_marking_an_unknown_notification_is_refused(call: str) -> None:
    store = FakeStore()

    with pytest.raises(NoSuchNotification) as caught:
        if call == "sent":
            store.mark_sent(7, NOW)
        else:
            store.mark_failed(7, "x")

    assert caught.value.notification == 7
    assert str(caught.value) == "no notification 7 in the outbox"
