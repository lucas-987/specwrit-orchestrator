"""What the `Store` protocol promises, proven against the in-memory fake and the SQLite store."""

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import pytest

from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.core.model.attempts import (
    AttemptState,
    PublishingAttempt,
    Situation,
    StopCause,
    TicketAttempt,
)
from orchestrator.core.model.decision import (
    Decision,
    DropPending,
    EndPause,
    HoldTicket,
    MilestonePhase,
    Notify,
    PauseProject,
    ReapplyStep,
    RecordOutcome,
    ReleaseHold,
    Severity,
    StartSession,
    StopSession,
    TrackerStep,
)
from orchestrator.core.model.metrics import (
    AttemptMetrics,
    AttemptWithMetrics,
    BuildRun,
)
from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice, UsageWindow
from orchestrator.core.model.snapshot import Hold, HoldReason, Pause, PauseCause
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.ports.store import (
    AttemptRefused,
    AttemptTransition,
    DecisionEntry,
    NoSuchAttempt,
    NoSuchNotification,
    NotificationPayload,
    OutboxEntry,
    Store,
)
from orchestrator.redaction import Redactor
from support.fakes import FakeClock, FakeStore
from support.records import (
    ALPHA,
    ALPHA_10,
    ALPHA_11,
    BETA,
    BLOCK,
    COMMENT,
    M1,
    NOW,
    SESSION,
    SUBMIT,
    publishing,
    record,
)


@pytest.fixture(params=["fake", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Store]:
    if request.param == "fake":
        yield FakeStore()
        return
    conn = open_store(tmp_path)
    yield SqliteStore(conn, Redactor(frozenset(), ()), FakeClock())
    conn.close()


def test_an_attempt_outcome_and_its_pending_actions_are_stored_together(store: Store) -> None:
    delivered = record(state=AttemptState.DELIVERED, pending=(SUBMIT, COMMENT))

    store.save_attempt(ALPHA, delivered)

    [stored] = store.attempts(ALPHA)
    assert stored == delivered
    assert stored.state is AttemptState.DELIVERED
    assert stored.pending_tracker_actions == (SUBMIT, COMMENT)


def test_every_field_of_a_ticket_attempt_is_stored(store: Store) -> None:
    full = TicketAttempt(
        session=SESSION,
        attempt=Attempt(1),
        ticket=ALPHA_10,
        milestone=Milestone("M1"),
        situation=Situation.ADDRESS_REVIEW,
        state=AttemptState.TIMED_OUT,
        requested_at=NOW,
        profile="work",
        image="agent-runner:1.2",
        argv=("claude", "-p", "fix it"),
        outcome_reason="timeout",
        request_state_entered_at=NOW - timedelta(days=1),
        moved_state_entered_at=NOW - timedelta(hours=1),
        pending_tracker_actions=(BLOCK,),
        counts_against_budget=False,
        started_at=NOW + timedelta(seconds=5),
        ended_at=NOW + timedelta(hours=2),
        exit_code=137,
        container_id="c0ffee",
        sidecar_id="5id3c4r",
        output=ParsedOutput(final_message="STOPPED: out of time"),
        stop_cause=StopCause.TIMEOUT,
    )

    store.save_attempt(ALPHA, full)

    assert store.attempts(ALPHA) == (full,)


@pytest.mark.parametrize(
    "output",
    [
        ParsedOutput(
            usage_limit=UsageLimitNotice(
                message="5-hour limit reached", reset_at=NOW + timedelta(hours=5)
            )
        ),
        ParsedOutput(usage_limit=UsageLimitNotice(message="quota exhausted")),
        ParsedOutput(
            final_message="STOPPED: limit",
            usage_limit=UsageLimitNotice(message="limit", reset_at=NOW + timedelta(minutes=30)),
        ),
    ],
    ids=["limit-with-reset", "limit-without-reset", "limit-and-final-message"],
)
def test_the_usage_limit_of_an_attempt_is_read_back(store: Store, output: ParsedOutput) -> None:
    limited = replace(record(state=AttemptState.COLLECTING), output=output)

    store.save_attempt(ALPHA, limited)

    assert store.attempts(ALPHA) == (limited,)


def test_a_publishing_attempt_is_stored_without_a_ticket(store: Store) -> None:
    published = publishing(state=AttemptState.FAILED)

    store.save_attempt(ALPHA, published)

    [stored] = store.attempts(ALPHA)
    assert stored == published
    assert isinstance(stored, PublishingAttempt)


@pytest.mark.parametrize(
    "situation",
    [Situation.START_TICKET, Situation.RESUME_TICKET, Situation.ADDRESS_REVIEW],
    ids=lambda situation: situation.value,
)
def test_a_ticket_attempt_is_read_back_in_its_situation(
    store: Store,
    situation: Literal[Situation.START_TICKET, Situation.RESUME_TICKET, Situation.ADDRESS_REVIEW],
) -> None:
    sent = record(situation=situation)

    store.save_attempt(ALPHA, sent)

    assert store.attempts(ALPHA) == (sent,)


def test_saving_an_attempt_again_replaces_it_in_place(store: Store) -> None:
    store.save_attempt(ALPHA, record(1, state=AttemptState.FAILED))
    store.save_attempt(ALPHA, record(2))

    store.save_attempt(ALPHA, record(1, state=AttemptState.CANCELLED))

    assert store.attempts(ALPHA) == (
        record(1, state=AttemptState.CANCELLED),
        record(2),
    )


def test_saving_an_attempt_again_keeps_its_transitions(store: Store) -> None:
    store.save_attempt(ALPHA, record(1))
    store.record_transition(SESSION, Attempt(1), AttemptState.REQUESTED, NOW, "asked")

    store.save_attempt(ALPHA, record(1, state=AttemptState.COLLECTING))

    assert store.transitions(SESSION, Attempt(1)) == (
        AttemptTransition(
            attempt_id="ALPHA-10-a1",
            seq=1,
            from_state=None,
            to_state=AttemptState.REQUESTED,
            at=NOW,
            reason="asked",
        ),
    )


def test_the_attempts_of_a_project_are_not_those_of_another(store: Store) -> None:
    store.save_attempt(ALPHA, record())

    assert store.attempts(BETA) == ()


def test_an_attempt_that_skips_a_number_is_refused_and_not_stored(store: Store) -> None:
    store.save_attempt(ALPHA, record(1, state=AttemptState.FAILED))

    with pytest.raises(AttemptRefused) as caught:
        store.save_attempt(ALPHA, record(3))

    assert str(caught.value) == (
        "attempt 3 of the session ALPHA-10 cannot be saved: the next attempt is 2"
    )
    assert (caught.value.session, caught.value.attempt) == (SESSION, Attempt(3))
    assert store.attempts(ALPHA) == (record(1, state=AttemptState.FAILED),)


def test_the_first_attempt_of_a_session_cannot_be_numbered_above_one(store: Store) -> None:
    with pytest.raises(AttemptRefused) as caught:
        store.save_attempt(ALPHA, record(2))

    assert str(caught.value) == (
        "attempt 2 of the session ALPHA-10 cannot be saved: the next attempt is 1"
    )
    assert (caught.value.session, caught.value.attempt) == (SESSION, Attempt(2))


def test_a_rebuilt_attempt_keeps_its_number_though_the_earlier_ones_are_lost(
    store: Store,
) -> None:
    store.save_rebuilt_attempt(ALPHA, record(3))

    assert store.attempts(ALPHA) == (record(3),)


def test_the_numbers_after_a_rebuilt_attempt_grow_by_one(store: Store) -> None:
    store.save_rebuilt_attempt(ALPHA, record(3, state=AttemptState.FAILED))

    with pytest.raises(AttemptRefused) as caught:
        store.save_attempt(ALPHA, record(5))
    store.save_attempt(ALPHA, record(4))

    assert str(caught.value) == (
        "attempt 5 of the session ALPHA-10 cannot be saved: the next attempt is 4"
    )
    assert [a.attempt for a in store.attempts(ALPHA)] == [Attempt(3), Attempt(4)]


@pytest.mark.parametrize("number", [1, 2], ids=["below the last", "the last"])
def test_a_rebuilt_attempt_not_above_the_last_of_its_session_is_refused_and_replaces_nothing(
    store: Store, number: int
) -> None:
    store.save_attempt(ALPHA, record(1, state=AttemptState.FAILED))
    store.save_attempt(ALPHA, record(2, state=AttemptState.FAILED))

    with pytest.raises(AttemptRefused) as caught:
        store.save_rebuilt_attempt(ALPHA, record(number, outcome_reason="rebuilt"))

    assert str(caught.value) == (
        f"attempt {number} of the session ALPHA-10 cannot be saved: the last attempt is 2"
    )
    assert (caught.value.session, caught.value.attempt) == (SESSION, Attempt(number))
    assert store.attempts(ALPHA) == (
        record(1, state=AttemptState.FAILED),
        record(2, state=AttemptState.FAILED),
    )


def test_a_rebuilt_attempt_cannot_be_active_beside_another_one_of_its_milestone(
    store: Store,
) -> None:
    store.save_attempt(ALPHA, record(1))
    other = record(3, session=SessionId("ALPHA-11"), ticket=ALPHA_11)

    with pytest.raises(AttemptRefused) as caught:
        store.save_rebuilt_attempt(ALPHA, other)

    assert str(caught.value) == (
        "attempt 3 of the session ALPHA-11 cannot be saved: "
        "the attempt ALPHA-10-a1 of the milestone M1 is still active"
    )
    assert store.attempts(ALPHA) == (record(1),)


def test_a_second_attempt_of_a_milestone_cannot_start_while_one_is_active(store: Store) -> None:
    store.save_attempt(ALPHA, record(1))
    other = record(1, session=SessionId("ALPHA-11"), ticket=ALPHA_11)

    with pytest.raises(AttemptRefused) as caught:
        store.save_attempt(ALPHA, other)

    assert str(caught.value) == (
        "attempt 1 of the session ALPHA-11 cannot be saved: "
        "the attempt ALPHA-10-a1 of the milestone M1 is still active"
    )
    assert (caught.value.session, caught.value.attempt) == (SessionId("ALPHA-11"), Attempt(1))
    assert store.attempts(ALPHA) == (record(1),)


def test_an_attempt_of_a_milestone_can_start_once_the_active_one_ended(store: Store) -> None:
    store.save_attempt(ALPHA, record(1, state=AttemptState.DELIVERED))
    other = record(1, session=SessionId("ALPHA-11"), ticket=ALPHA_11)

    store.save_attempt(ALPHA, other)

    assert store.attempts(ALPHA) == (record(1, state=AttemptState.DELIVERED), other)


def test_the_active_attempt_of_a_milestone_can_be_saved_again(store: Store) -> None:
    store.save_attempt(ALPHA, record(1))

    store.save_attempt(ALPHA, record(1, state=AttemptState.COLLECTING))

    assert store.attempts(ALPHA) == (record(1, state=AttemptState.COLLECTING),)


def test_active_attempts_of_two_milestones_can_coexist(store: Store) -> None:
    first = record(1)
    other = record(1, session=SessionId("ALPHA-11"), ticket=ALPHA_11, milestone=Milestone("M2"))
    store.save_attempt(ALPHA, first)

    store.save_attempt(ALPHA, other)

    assert store.attempts(ALPHA) == (first, other)


def test_active_attempts_of_two_projects_can_coexist(store: Store) -> None:
    store.save_attempt(ALPHA, record(1))

    beta = record(1, session=SessionId("BETA-10"))

    store.save_attempt(BETA, beta)

    assert store.attempts(BETA) == (beta,)
    assert store.attempts(ALPHA) == (record(1),)


def test_removing_one_applied_action_leaves_the_others_in_order(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(SUBMIT, COMMENT, BLOCK)))

    store.remove_pending(SESSION, Attempt(1), COMMENT)

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT, BLOCK)


def test_removing_an_action_drops_only_the_first_of_two_equal_ones(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(COMMENT, SUBMIT, COMMENT)))

    store.remove_pending(SESSION, Attempt(1), COMMENT)

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT, COMMENT)


def test_removing_an_action_that_is_not_pending_changes_nothing(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(SUBMIT,)))

    store.remove_pending(SESSION, Attempt(1), COMMENT)

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT,)


def test_a_refusal_is_counted_on_the_pending_move_and_on_no_other_action(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(SUBMIT, COMMENT, BLOCK)))

    store.record_tracker_refusal(SESSION, Attempt(1), BLOCK)

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT, COMMENT, replace(BLOCK, refusals=1))


def test_each_refusal_of_a_move_adds_one_to_its_count(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(SUBMIT,)))

    store.record_tracker_refusal(SESSION, Attempt(1), SUBMIT)
    store.record_tracker_refusal(SESSION, Attempt(1), replace(SUBMIT, refusals=1))

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (replace(SUBMIT, refusals=2),)


def test_the_refusals_of_two_pending_moves_are_counted_apart(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(SUBMIT, BLOCK)))

    store.record_tracker_refusal(SESSION, Attempt(1), SUBMIT)
    store.record_tracker_refusal(SESSION, Attempt(1), BLOCK)
    store.record_tracker_refusal(SESSION, Attempt(1), replace(BLOCK, refusals=1))

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (
        replace(SUBMIT, refusals=1),
        replace(BLOCK, refusals=2),
    )


def test_each_refusal_of_a_comment_adds_one_to_its_count_and_keeps_the_last_status(
    store: Store,
) -> None:
    store.save_attempt(ALPHA, record(pending=(SUBMIT, COMMENT)))

    store.record_tracker_refusal(SESSION, Attempt(1), COMMENT, 403)
    store.record_tracker_refusal(
        SESSION, Attempt(1), replace(COMMENT, refusals=1, last_refusal=403), 404
    )

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (
        SUBMIT,
        replace(COMMENT, refusals=2, last_refusal=404),
    )


def test_a_refusal_of_a_comment_without_a_status_keeps_none(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(COMMENT,)))

    store.record_tracker_refusal(SESSION, Attempt(1), COMMENT)

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (replace(COMMENT, refusals=1),)


def test_a_refusal_of_a_comment_that_is_not_pending_changes_nothing(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(SUBMIT,)))

    store.record_tracker_refusal(SESSION, Attempt(1), COMMENT, 403)

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT,)


def test_a_comment_removed_once_made_takes_its_count_with_it(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(COMMENT, SUBMIT)))
    store.record_tracker_refusal(SESSION, Attempt(1), COMMENT, 403)

    store.remove_pending(SESSION, Attempt(1), replace(COMMENT, refusals=1, last_refusal=403))

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT,)


def test_a_refusal_of_a_move_that_is_not_pending_changes_nothing(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(SUBMIT,)))

    store.record_tracker_refusal(SESSION, Attempt(1), BLOCK)

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT,)


def test_a_refusal_of_an_unknown_attempt_is_refused(store: Store) -> None:
    with pytest.raises(NoSuchAttempt) as caught:
        store.record_tracker_refusal(SESSION, Attempt(1), SUBMIT)

    assert (caught.value.session, caught.value.attempt) == (SESSION, Attempt(1))


def test_a_move_removed_once_made_takes_its_count_with_it(store: Store) -> None:
    store.save_attempt(ALPHA, record(pending=(SUBMIT, BLOCK)))
    store.record_tracker_refusal(SESSION, Attempt(1), SUBMIT)

    store.remove_pending(SESSION, Attempt(1), replace(SUBMIT, refusals=1))

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (BLOCK,)


def test_removing_an_action_of_an_unknown_attempt_is_refused(store: Store) -> None:
    with pytest.raises(NoSuchAttempt) as caught:
        store.remove_pending(SESSION, Attempt(1), SUBMIT)

    assert (caught.value.session, caught.value.attempt) == (SESSION, Attempt(1))
    assert str(caught.value) == "no attempt 1 of the session ALPHA-10"


def test_the_transitions_of_an_attempt_are_numbered_and_chained_in_order(store: Store) -> None:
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


def test_a_transition_of_an_unknown_attempt_is_refused(store: Store) -> None:
    with pytest.raises(NoSuchAttempt) as caught:
        store.record_transition(SESSION, Attempt(1), AttemptState.REQUESTED, NOW, None)

    assert str(caught.value) == "no attempt 1 of the session ALPHA-10"


def test_an_attempt_without_transition_has_none(store: Store) -> None:
    store.save_attempt(ALPHA, record())

    assert store.transitions(SESSION, Attempt(1)) == ()


def test_the_transitions_of_two_attempts_are_kept_apart(store: Store) -> None:
    store.save_attempt(ALPHA, record(1, state=AttemptState.FAILED))
    store.save_attempt(ALPHA, record(2))

    store.record_transition(SESSION, Attempt(1), AttemptState.FAILED, NOW, "x")
    store.record_transition(SESSION, Attempt(2), AttemptState.REQUESTED, NOW, None)

    assert store.transitions(SESSION, Attempt(2)) == (
        AttemptTransition(
            attempt_id="ALPHA-10-a2",
            seq=1,
            from_state=None,
            to_state=AttemptState.REQUESTED,
            at=NOW,
            reason=None,
        ),
    )


def test_a_hold_is_kept_per_project_and_released_by_ticket(store: Store) -> None:
    hold = Hold(ticket=ALPHA_10, reason=HoldReason.ORPHAN, held_at=NOW, held_state_entered_at=NOW)

    store.put_hold(ALPHA, hold)

    assert store.holds(ALPHA) == (hold,)
    assert store.holds(BETA) == ()
    store.release_hold(ALPHA_10)
    assert store.holds(ALPHA) == ()


def test_the_holds_of_a_project_are_listed_in_the_order_they_were_put(store: Store) -> None:
    first = Hold(ticket=ALPHA_10, reason=HoldReason.ORPHAN, held_at=NOW, held_state_entered_at=NOW)
    second = Hold(ticket=ALPHA_11, reason=HoldReason.ORPHAN, held_at=NOW, held_state_entered_at=NOW)
    store.put_hold(ALPHA, first)
    store.put_hold(ALPHA, second)

    store.put_hold(ALPHA, replace(first, reason=HoldReason.TIMED_OUT))

    assert store.holds(ALPHA) == (replace(first, reason=HoldReason.TIMED_OUT), second)


def test_putting_a_hold_on_a_held_ticket_replaces_it(store: Store) -> None:
    first = Hold(ticket=ALPHA_10, reason=HoldReason.ORPHAN, held_at=NOW, held_state_entered_at=NOW)
    second = Hold(
        ticket=ALPHA_10, reason=HoldReason.TIMED_OUT, held_at=NOW, held_state_entered_at=NOW
    )

    store.put_hold(ALPHA, first)
    store.put_hold(ALPHA, second)

    assert store.holds(ALPHA) == (second,)


def test_releasing_a_ticket_that_is_not_held_changes_nothing(store: Store) -> None:
    store.release_hold(ALPHA_10)

    assert store.holds(ALPHA) == ()


def test_the_release_of_a_ticket_is_kept_per_project_with_its_time(store: Store) -> None:
    assert store.releases(ALPHA) == {}

    store.put_release(ALPHA, ALPHA_10, NOW)

    assert store.releases(ALPHA) == {ALPHA_10: NOW}
    assert store.releases(BETA) == {}


def test_a_later_release_of_a_ticket_replaces_the_earlier_one(store: Store) -> None:
    store.put_release(ALPHA, ALPHA_10, NOW)
    store.put_release(ALPHA, ALPHA_11, NOW)

    store.put_release(ALPHA, ALPHA_10, NOW + timedelta(hours=1))

    assert store.releases(ALPHA) == {ALPHA_10: NOW + timedelta(hours=1), ALPHA_11: NOW}


def test_releasing_a_hold_keeps_the_recorded_release_of_the_ticket(store: Store) -> None:
    store.put_release(ALPHA, ALPHA_10, NOW)

    store.release_hold(ALPHA_10)

    assert store.releases(ALPHA) == {ALPHA_10: NOW}


def test_a_usage_limit_pause_keeps_its_end_and_its_message(store: Store) -> None:
    pause = Pause(
        cause=PauseCause.USAGE_LIMIT,
        since=NOW,
        until=NOW + timedelta(hours=5),
        reason="usage limit reached",
    )
    assert store.pause(ALPHA) is None

    store.set_pause(ALPHA, pause)

    assert store.pause(ALPHA) == pause
    assert store.pause(BETA) is None


def test_a_manual_pause_has_no_end(store: Store) -> None:
    pause = Pause(cause=PauseCause.MANUAL, since=NOW)

    store.set_pause(ALPHA, pause)

    assert store.pause(ALPHA) == pause


def test_setting_a_pause_replaces_the_previous_one(store: Store) -> None:
    store.set_pause(ALPHA, Pause(cause=PauseCause.MANUAL, since=NOW, reason="deploy"))
    later = Pause(cause=PauseCause.USAGE_LIMIT, since=NOW, until=NOW + timedelta(hours=1))

    store.set_pause(ALPHA, later)

    assert store.pause(ALPHA) == later


def test_clearing_a_pause_removes_it_and_clearing_none_changes_nothing(store: Store) -> None:
    store.set_pause(ALPHA, Pause(cause=PauseCause.MANUAL, since=NOW))

    store.clear_pause(ALPHA)
    store.clear_pause(ALPHA)

    assert store.pause(ALPHA) is None


def test_the_kill_switch_is_off_until_set_and_can_be_cleared(store: Store) -> None:
    assert store.kill_switch() is False

    store.set_kill_switch(True)
    assert store.kill_switch() is True

    store.set_kill_switch(False)
    assert store.kill_switch() is False


def test_the_decisions_of_a_project_are_kept_in_order(store: Store) -> None:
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


def test_a_decision_of_every_kind_of_action_is_read_back_whole(store: Store) -> None:
    ticket = ALPHA_10
    session = SESSION
    decision = Decision(
        actions=(
            StartSession(
                rule="ticket.start",
                reason="eligible",
                situation=Situation.START_TICKET,
                ticket=ticket,
                milestone=Milestone("M1"),
                session=session,
                attempt=Attempt(1),
                profile="work",
                argv=("claude", "-p"),
                prepare=("git fetch",),
                timeout=timedelta(minutes=90),
                tracker_actions=(SUBMIT, COMMENT),
                counts_against_budget=False,
            ),
            StartSession(
                rule="milestone.publish",
                reason="all merged",
                situation=Situation.PUBLISH_MILESTONE,
                ticket=None,
                milestone=Milestone("M1"),
                session=SessionId("alpha-m1-publish"),
                attempt=Attempt(2),
                profile="publish",
                argv=(),
                prepare=(),
                timeout=timedelta(seconds=1.5),
                tracker_actions=(),
            ),
            TrackerStep(rule="tracker.move", reason="r", action=BLOCK),
            ReapplyStep(
                rule="tracker.reapply",
                reason="r",
                action=COMMENT,
                session=session,
                attempt=Attempt(3),
            ),
            DropPending(
                rule="tracker.action_made",
                reason="r",
                session=session,
                attempt=Attempt(3),
                dropped=(SUBMIT, COMMENT),
            ),
            StopSession(
                rule="session.stop",
                reason="r",
                session=session,
                attempt=Attempt(1),
                cause=StopCause.OPERATOR,
            ),
            PauseProject(rule="project.pause", reason="r", until=NOW + timedelta(hours=5)),
            EndPause(rule="project.resume", reason="r"),
            RecordOutcome(
                rule="session.outcome",
                reason="r",
                ticket=None,
                session=session,
                attempt=Attempt(1),
                outcome=AttemptState.DELIVERED,
                tracker_actions=(SUBMIT,),
            ),
            HoldTicket(
                rule="ticket.hold",
                reason="r",
                ticket=ticket,
                hold=HoldReason.ORPHAN,
                state_entered_at=NOW,
            ),
            ReleaseHold(rule="ticket.release", reason="r", ticket=ticket, hold=HoldReason.ORPHAN),
            Notify(
                rule="notify",
                reason="r",
                event="ticket.held",
                severity=Severity.CRITICAL,
                subject="ALPHA-10",
                one_time=True,
                message="held",
            ),
            Notify(
                rule="notify",
                reason="r",
                event="ticket.held",
                severity=Severity.INFO,
                subject="ALPHA-10",
                one_time=False,
            ),
        ),
        phases={
            Milestone("M1"): MilestonePhase.IMPLEMENTING,
            Milestone("M2"): MilestonePhase.PLANNED,
        },
    )
    entry = DecisionEntry(
        id="d1", project=ALPHA, at=NOW, dry_run=False, snapshot_digest="abc", decision=decision
    )

    store.record_decision(entry)

    assert store.decisions(ALPHA) == (entry,)


def test_a_queued_notification_is_unsent_until_marked_sent(store: Store) -> None:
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


def test_only_the_unsent_notifications_are_listed_in_order(store: Store) -> None:
    store.enqueue("a", "s", Severity.INFO, NotificationPayload("1"), NOW)
    store.enqueue("b", "s", Severity.INFO, NotificationPayload("2"), NOW)
    store.enqueue("c", "s", Severity.INFO, NotificationPayload("3"), NOW)

    store.mark_sent(2, NOW)

    assert store.unsent() == (
        OutboxEntry(
            id=1,
            event="a",
            subject="s",
            severity=Severity.INFO,
            payload=NotificationPayload("1"),
            created_at=NOW,
        ),
        OutboxEntry(
            id=3,
            event="c",
            subject="s",
            severity=Severity.INFO,
            payload=NotificationPayload("3"),
            created_at=NOW,
        ),
    )


def test_a_failed_send_counts_an_attempt_and_keeps_the_error_and_the_entry_unsent(
    store: Store,
) -> None:
    store.enqueue("a", "s", Severity.INFO, NotificationPayload("m"), NOW)
    store.enqueue("b", "s", Severity.INFO, NotificationPayload("m"), NOW)

    store.mark_failed(1, "timeout")
    store.mark_failed(1, "refused")

    assert store.unsent() == (
        OutboxEntry(
            id=1,
            event="a",
            subject="s",
            severity=Severity.INFO,
            payload=NotificationPayload("m"),
            created_at=NOW,
            attempts=2,
            last_error="refused",
        ),
        OutboxEntry(
            id=2,
            event="b",
            subject="s",
            severity=Severity.INFO,
            payload=NotificationPayload("m"),
            created_at=NOW,
        ),
    )


@pytest.mark.parametrize(
    "mark",
    [lambda s: s.mark_sent(7, NOW), lambda s: s.mark_failed(7, "x")],
    ids=["sent", "failed"],
)
def test_marking_an_unknown_notification_is_refused(
    store: Store, mark: Callable[[Store], None]
) -> None:
    with pytest.raises(NoSuchNotification) as caught:
        mark(store)

    assert caught.value.notification == 7
    assert str(caught.value) == "no notification 7 in the outbox"


def test_a_time_in_another_zone_comes_back_as_the_same_instant(store: Store) -> None:
    paris = timezone(timedelta(hours=2))
    moment = datetime(2026, 10, 15, 14, 0, 0, 250_000, tzinfo=paris)

    store.set_pause(ALPHA, Pause(cause=PauseCause.MANUAL, since=moment))

    pause = store.pause(ALPHA)
    assert pause is not None
    assert pause.since == datetime(2026, 10, 15, 12, 0, 0, 250_000, tzinfo=UTC)


DONE = AttemptState.DELIVERED
ALPHA_11_SESSION = SessionId("ALPHA-11")
M2 = Milestone("M2")


def known_figures() -> AttemptMetrics:
    return AttemptMetrics(
        partial=False,
        queue_wait_s=12.5,
        prepare_duration_s=3.25,
        sidecar_ready_duration_s=0.0,
        wall_time_s=845.75,
        api_time_s=600.5,
        input_tokens=1200,
        output_tokens=340,
        cache_read_tokens=98000,
        cache_creation_tokens=0,
        turns=14,
        cost=1.8125,
        tool_calls={"Bash": 22, "Edit": 9},
        usage_windows={
            "five_hour": UsageWindow(utilization=0.42, resets_at=NOW + timedelta(hours=3)),
            "seven_day": UsageWindow(utilization=1.0, resets_at=NOW + timedelta(days=2)),
        },
        skipped_lines=2,
        builds=(
            BuildRun(
                seq=1,
                command="make build",
                started_at=NOW + timedelta(minutes=5),
                duration_s=61.5,
                succeeded=True,
            ),
        ),
    )


def requested_at(moment: datetime, ticket: str = "ALPHA-10") -> TicketAttempt:
    return replace(
        record(session=SessionId(ticket), ticket=TicketKey(ticket), state=DONE),
        requested_at=moment,
    )


def test_metrics_with_every_figure_known_are_read_back_equal_with_their_attempt(
    store: Store,
) -> None:
    stored = record(state=DONE)
    store.save_attempt(ALPHA, stored)

    store.save_metrics(SESSION, Attempt(1), known_figures())

    assert store.metrics_of_ticket(ALPHA_10) == (
        AttemptWithMetrics(attempt=stored, metrics=known_figures()),
    )


def test_metrics_with_no_parser_figure_and_two_builds_the_second_without_result_read_back_null(
    store: Store,
) -> None:
    stored = record(state=DONE)
    store.save_attempt(ALPHA, stored)
    unknown = AttemptMetrics(
        partial=True,
        wall_time_s=30.0,
        builds=(
            BuildRun(
                seq=1,
                command="make build",
                started_at=NOW,
                duration_s=0.0,
                succeeded=False,
            ),
            BuildRun(seq=2, command="make test", started_at=NOW + timedelta(seconds=40)),
        ),
    )

    store.save_metrics(SESSION, Attempt(1), unknown)

    [found] = store.metrics_of_ticket(ALPHA_10)
    assert found.metrics == unknown


def test_metrics_of_an_attempt_without_a_build_read_back_with_no_build(store: Store) -> None:
    store.save_attempt(ALPHA, record(state=DONE))
    metrics = AttemptMetrics(partial=False, input_tokens=5)

    store.save_metrics(SESSION, Attempt(1), metrics)

    [found] = store.metrics_of_ticket(ALPHA_10)
    assert found.metrics == metrics


def test_metrics_written_twice_replace_the_first_row_and_its_builds(store: Store) -> None:
    store.save_attempt(ALPHA, record(state=DONE))
    store.save_metrics(SESSION, Attempt(1), known_figures())
    second = AttemptMetrics(
        partial=True,
        builds=(BuildRun(seq=1, command="make lint", started_at=NOW),),
    )

    store.save_metrics(SESSION, Attempt(1), second)

    [found] = store.metrics_of_ticket(ALPHA_10)
    assert found.metrics == second


def test_builds_are_read_in_the_order_of_their_number_whatever_the_order_written(
    store: Store,
) -> None:
    store.save_attempt(ALPHA, record(state=DONE))
    second = BuildRun(seq=2, command="make test", started_at=NOW + timedelta(seconds=40))
    first = BuildRun(seq=1, command="make build", started_at=NOW)

    store.save_metrics(SESSION, Attempt(1), AttemptMetrics(partial=False, builds=(second, first)))

    [found] = store.metrics_of_ticket(ALPHA_10)
    assert found.metrics.builds == (first, second)


def test_metrics_of_an_unknown_attempt_are_refused_and_nothing_is_stored(store: Store) -> None:
    with pytest.raises(NoSuchAttempt) as caught:
        store.save_metrics(SESSION, Attempt(3), known_figures())

    assert str(caught.value) == "no attempt 3 of the session ALPHA-10"
    assert store.metrics_of_ticket(ALPHA_10) == ()


def test_an_attempt_without_metrics_is_read_as_unreported(store: Store) -> None:
    stored = record(state=DONE)
    store.save_attempt(ALPHA, stored)
    expected = (
        AttemptWithMetrics(
            attempt=stored, metrics=AttemptMetrics(partial=False, builds=None), reported=False
        ),
    )
    assert store.metrics_of_ticket(ALPHA_10) == expected
    assert store.metrics_of_milestone(ALPHA, M1) == expected
    assert (
        store.metrics_between(ALPHA, NOW - timedelta(days=1), NOW + timedelta(days=1)) == expected
    )


def test_metrics_per_ticket_are_those_of_its_attempts_in_order(store: Store) -> None:
    first = record(1, state=AttemptState.FAILED)
    second = record(2, state=DONE)
    other = record(1, session=ALPHA_11_SESSION, ticket=ALPHA_11, state=DONE)
    published = publishing(state=DONE)
    for saved in (first, second, other, published):
        store.save_attempt(ALPHA, saved)
    store.save_metrics(published.session, published.attempt, AttemptMetrics(partial=False))
    store.save_metrics(SESSION, Attempt(1), AttemptMetrics(partial=True))
    store.save_metrics(SESSION, Attempt(2), AttemptMetrics(partial=False, turns=3))
    store.save_metrics(ALPHA_11_SESSION, Attempt(1), AttemptMetrics(partial=False, turns=9))

    assert store.metrics_of_ticket(ALPHA_10) == (
        AttemptWithMetrics(attempt=first, metrics=AttemptMetrics(partial=True)),
        AttemptWithMetrics(attempt=second, metrics=AttemptMetrics(partial=False, turns=3)),
    )
    assert store.metrics_of_ticket(TicketKey("ALPHA-99")) == ()


def test_metrics_are_read_in_the_order_the_attempts_were_first_saved(store: Store) -> None:
    first_saved = record(1, session=ALPHA_11_SESSION, ticket=ALPHA_11, state=DONE)
    second_saved = record(state=DONE)
    for saved in (first_saved, second_saved, first_saved):
        store.save_attempt(ALPHA, saved)
    store.save_metrics(SESSION, Attempt(1), AttemptMetrics(partial=True))
    store.save_metrics(ALPHA_11_SESSION, Attempt(1), AttemptMetrics(partial=False))

    assert store.metrics_of_milestone(ALPHA, M1) == (
        AttemptWithMetrics(attempt=first_saved, metrics=AttemptMetrics(partial=False)),
        AttemptWithMetrics(attempt=second_saved, metrics=AttemptMetrics(partial=True)),
    )


def test_metrics_per_milestone_are_those_of_the_project_and_milestone_only(
    store: Store,
) -> None:
    ticket = record(state=DONE)
    published = publishing(state=DONE)
    other_milestone = record(1, session=ALPHA_11_SESSION, ticket=ALPHA_11, milestone=M2, state=DONE)
    other_project = record(1, session=SessionId("BETA-1"), ticket=TicketKey("BETA-1"), state=DONE)
    for project, saved in (
        (ALPHA, ticket),
        (ALPHA, published),
        (ALPHA, other_milestone),
        (BETA, other_project),
    ):
        store.save_attempt(project, saved)
        store.save_metrics(saved.session, saved.attempt, AttemptMetrics(partial=False))

    assert store.metrics_of_milestone(ALPHA, M1) == (
        AttemptWithMetrics(attempt=ticket, metrics=AttemptMetrics(partial=False)),
        AttemptWithMetrics(attempt=published, metrics=AttemptMetrics(partial=False)),
    )
    assert store.metrics_of_milestone(BETA, M1) == (
        AttemptWithMetrics(attempt=other_project, metrics=AttemptMetrics(partial=False)),
    )


def test_metrics_per_period_include_the_start_exclude_the_end_and_keep_the_project(
    store: Store,
) -> None:
    start = NOW
    end = NOW + timedelta(days=1)
    sessions = {
        "before": NOW - timedelta(microseconds=1),
        "at-start": start,
        "inside": start + timedelta(hours=5, microseconds=500),
        "at-end": end,
    }
    saved = {
        name: requested_at(moment, ticket=f"ALPHA-{n}")
        for n, (name, moment) in enumerate(sessions.items(), start=20)
    }
    elsewhere = replace(
        record(1, session=SessionId("BETA-1"), ticket=TicketKey("BETA-1"), state=DONE),
        requested_at=start,
    )
    published = replace(publishing(state=DONE), requested_at=start)
    store.save_attempt(ALPHA, published)
    store.save_metrics(published.session, published.attempt, AttemptMetrics(partial=False))
    for entry in saved.values():
        store.save_attempt(ALPHA, entry)
        store.save_metrics(entry.session, entry.attempt, AttemptMetrics(partial=False))
    store.save_attempt(BETA, elsewhere)
    store.save_metrics(elsewhere.session, elsewhere.attempt, AttemptMetrics(partial=False))

    found = store.metrics_between(ALPHA, start, end)

    assert found == (
        AttemptWithMetrics(attempt=published, metrics=AttemptMetrics(partial=False)),
        AttemptWithMetrics(attempt=saved["at-start"], metrics=AttemptMetrics(partial=False)),
        AttemptWithMetrics(attempt=saved["inside"], metrics=AttemptMetrics(partial=False)),
    )


def test_a_period_is_read_in_instants_whatever_the_zone_of_its_bounds(store: Store) -> None:
    paris = timezone(timedelta(hours=2))
    inside = requested_at(datetime(2026, 10, 15, 12, 0, 0, tzinfo=UTC))
    store.save_attempt(ALPHA, inside)
    store.save_metrics(SESSION, Attempt(1), AttemptMetrics(partial=False))

    found = store.metrics_between(
        ALPHA,
        datetime(2026, 10, 15, 14, 0, tzinfo=paris),
        datetime(2026, 10, 15, 14, 1, tzinfo=paris),
    )

    assert [entry.attempt for entry in found] == [inside]
