from dataclasses import replace
from datetime import timedelta

import pytest
from hypothesis import given as generated
from hypothesis import strategies as st

from orchestrator.core.model.attempts import (
    TRANSITION_ACCEPTED_PENDING,
    TRANSITION_CONFIRMATION_PENDING,
    AttemptState,
    Situation,
    TicketAttempt,
)
from orchestrator.core.model.decision import (
    Action,
    Decision,
    DropPending,
    ReapplyStep,
    StartSession,
)
from orchestrator.core.model.tracker_actions import CommentKind, MoveTicket, PostComment
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config
from support.histories import BEFORE_START
from support.records import record
from support.snapshots import ENTERED, SnapshotBuilder, given

TEN = TicketKey("ALPHA-10")
SUBMIT = MoveTicket(ticket=TEN, transition=TransitionKey.SUBMIT)
BLOCK = MoveTicket(ticket=TEN, transition=TransitionKey.BLOCK)
ADDRESSED = PostComment(
    issue=TEN,
    kind=CommentKind.REVIEW_REPLIES,
    text="Changes addressed — see the pull request replies",
)
SESSION = SessionId("ALPHA-10")
ONE = Attempt(1)

STATE_OF = {
    "not_ready": WorkflowState.NOT_READY,
    "ready": WorkflowState.READY_TO_PICK,
    "being_worked": WorkflowState.BEING_WORKED,
    "needs_human": WorkflowState.NEEDS_HUMAN,
    "awaiting_review": WorkflowState.AWAITING_REVIEW,
    "changes_to_address": WorkflowState.CHANGES_TO_ADDRESS,
    "finished": WorkflowState.FINISHED,
}


@pytest.mark.parametrize("reason", [TRANSITION_ACCEPTED_PENDING, TRANSITION_CONFIRMATION_PENDING])
def test_a_move_awaiting_confirmation_is_never_reapplied(reason: str) -> None:
    move = MoveTicket(ticket=TEN, transition=TransitionKey.START)
    attempt = record(
        state=AttemptState.PREPARING,
        milestone=Milestone("M3"),
        pending=(move,),
        outcome_reason=reason,
    )
    snapshot = given().milestone("M3").ticket("ALPHA-10").ready().build()

    decision = decide(replace(snapshot, attempts=(attempt,)), a_project_config())

    assert not any(isinstance(action, (ReapplyStep, DropPending, StartSession))
                   for action in decision.actions)


def reconcile(builder: SnapshotBuilder) -> Decision:
    return decide(builder.build(), a_project_config())


def owing(
    state: str,
    *actions: MoveTicket | PostComment,
    situation: Situation = Situation.START_TICKET,
    outcome: AttemptState = AttemptState.DELIVERED,
) -> SnapshotBuilder:
    """ALPHA-10 of M3 is in `state`; the session it ran ended `outcome` and owes `actions`."""
    builder: SnapshotBuilder = getattr(given().milestone("M3").ticket("ALPHA-10"), state)()
    return (
        builder.attempt_of("ALPHA-10")
        .in_situation(situation)
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .ended(outcome)
        .owing(*actions)
    )


def reapply(action: MoveTicket | PostComment, reason: str) -> ReapplyStep:
    return ReapplyStep(
        rule="tracker.reapply", reason=reason, action=action, session=SESSION, attempt=ONE
    )


def lead(decision: Decision, *expected: Action) -> None:
    """The decision opens with exactly `expected`; the rest is other rules' and holds no pending."""
    assert decision.actions[: len(expected)] == expected
    assert [
        a for a in decision.actions[len(expected) :] if isinstance(a, ReapplyStep | DropPending)
    ] == []


def started_again() -> StartSession:
    """The second attempt of ALPHA-10, started once a human put the ticket back to ready."""
    return StartSession(
        rule="ticket.start",
        reason="ALPHA-10 is the first eligible ticket of M3",
        situation=Situation.START_TICKET,
        ticket=TEN,
        milestone=Milestone("M3"),
        session=SESSION,
        attempt=Attempt(2),
        profile="work",
        argv=(),
        prepare=(),
        timeout=timedelta(hours=3),
        tracker_actions=(
            MoveTicket(ticket=TEN, transition=TransitionKey.START),
            PostComment(issue=TEN, kind=CommentKind.PICKED_UP, text="Picked up"),
        ),
    )


def made_already(action: MoveTicket, state: str) -> DropPending:
    return DropPending(
        rule="tracker.action_made",
        reason=(
            f'the transition "{action.transition.value}" of ALPHA-10 is already made: '
            f"the ticket is {state}"
        ),
        session=SESSION,
        attempt=ONE,
        dropped=(action,),
    )


def overtaken(action: MoveTicket, state: str, *dropped: MoveTicket | PostComment) -> DropPending:
    source = "being_worked"
    return DropPending(
        rule="tracker.action_superseded",
        reason=(
            f'the transition "{action.transition.value}" of ALPHA-10 is overtaken: '
            f"the ticket is {state}, not {source}"
        ),
        session=SESSION,
        attempt=ONE,
        dropped=dropped,
    )


def step_of(action: Action) -> object:
    assert isinstance(action, ReapplyStep)
    return action.action


SUBMIT_OWED = 'ALPHA-10-a1 still owes the transition "submit" of ALPHA-10'
BLOCK_OWED = 'ALPHA-10-a1 still owes the transition "block" of ALPHA-10'
COMMENT_OWED = "ALPHA-10-a1 still owes a comment on ALPHA-10"


@pytest.mark.scenario("M1-S31")
def test_a_move_left_over_from_a_delivered_session_is_made_first_in_its_milestone() -> None:
    """A move left over from a delivered session is made before anything else of its milestone."""
    builder = owing("being_worked", SUBMIT).ticket("ALPHA-11").ready().depends_on("ALPHA-10")

    decision = reconcile(builder)

    assert decision.actions == (reapply(SUBMIT, SUBMIT_OWED),)
    assert not any(isinstance(action, StartSession) for action in decision.actions)


def test_two_pending_actions_are_made_again_in_their_recorded_order() -> None:
    decision = reconcile(
        owing("being_worked", SUBMIT, ADDRESSED, situation=Situation.ADDRESS_REVIEW)
    )

    assert decision.actions == (
        reapply(SUBMIT, SUBMIT_OWED),
        reapply(ADDRESSED, COMMENT_OWED),
    )


def test_a_pending_comment_alone_is_made_again_whatever_the_state_of_its_ticket() -> None:
    decision = reconcile(owing("awaiting_review", ADDRESSED, situation=Situation.ADDRESS_REVIEW))

    lead(decision, reapply(ADDRESSED, COMMENT_OWED))


def test_a_pending_block_is_made_again_while_the_ticket_is_being_worked() -> None:
    decision = reconcile(owing("being_worked", BLOCK, outcome=AttemptState.HANDED_TO_HUMAN))

    assert decision.actions == (reapply(BLOCK, BLOCK_OWED),)


@pytest.mark.scenario("M1-S32")
def test_a_move_already_made_is_not_made_again() -> None:
    """A move already made is not made again."""
    decision = reconcile(owing("awaiting_review", SUBMIT))

    lead(decision, made_already(SUBMIT, "awaiting_review"))


def test_a_move_already_made_is_dropped_and_the_comment_after_it_is_made() -> None:
    decision = reconcile(
        owing("awaiting_review", SUBMIT, ADDRESSED, situation=Situation.ADDRESS_REVIEW)
    )

    lead(decision, made_already(SUBMIT, "awaiting_review"), reapply(ADDRESSED, COMMENT_OWED))


def test_a_block_already_made_is_dropped() -> None:
    decision = reconcile(owing("needs_human", BLOCK, outcome=AttemptState.HANDED_TO_HUMAN))

    lead(decision, made_already(BLOCK, "needs_human"))


@pytest.mark.scenario("M1-S34")
def test_a_move_overtaken_by_a_human_move_is_dropped_not_made_on_a_later_session() -> None:
    """A move overtaken by a human move is dropped, not made on a later session."""
    builder = owing("ready", SUBMIT, ADDRESSED, situation=Situation.ADDRESS_REVIEW)

    decision = reconcile(builder)

    superseded = DropPending(
        rule="tracker.action_superseded",
        reason=(
            'the transition "submit" of ALPHA-10 is overtaken: the ticket is ready_to_pick, '
            "not being_worked"
        ),
        session=SESSION,
        attempt=ONE,
        dropped=(SUBMIT, ADDRESSED),
    )
    assert decision.actions == (superseded, started_again())


@pytest.mark.parametrize(
    "state",
    ["ready", "changes_to_address", "not_ready", "needs_human", "finished"],
)
def test_a_pending_submit_on_a_ticket_a_human_moved_is_dropped_with_the_comment_after_it(
    state: str,
) -> None:
    decision = reconcile(owing(state, SUBMIT, ADDRESSED, situation=Situation.ADDRESS_REVIEW))

    lead(decision, overtaken(SUBMIT, STATE_OF[state].value, SUBMIT, ADDRESSED))


def test_a_pending_block_on_a_ticket_a_human_moved_is_dropped() -> None:
    decision = reconcile(owing("awaiting_review", BLOCK, outcome=AttemptState.HANDED_TO_HUMAN))

    lead(decision, overtaken(BLOCK, "awaiting_review", BLOCK))


def test_a_move_made_and_a_move_overtaken_of_one_record_are_each_dropped_for_their_reason() -> None:
    decision = reconcile(owing("awaiting_review", SUBMIT, BLOCK))

    lead(
        decision,
        made_already(SUBMIT, "awaiting_review"),
        overtaken(BLOCK, "awaiting_review", BLOCK),
    )


def test_a_ticket_a_human_moved_back_to_ready_is_started_again_in_the_same_decision() -> None:
    decision = reconcile(owing("ready", SUBMIT, ADDRESSED, situation=Situation.ADDRESS_REVIEW))

    assert decision.actions == (
        overtaken(SUBMIT, "ready_to_pick", SUBMIT, ADDRESSED),
        started_again(),
    )


def test_a_pending_transition_of_a_ticket_in_an_unknown_status_is_kept() -> None:
    builder = given().milestone("M3").ticket("ALPHA-10").in_status("Weird")
    builder = (
        builder.attempt_of("ALPHA-10")
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .ended(AttemptState.DELIVERED)
        .owing(SUBMIT, ADDRESSED)
    )

    decision = reconcile(builder)

    lead(decision)


def test_a_pending_transition_of_a_ticket_the_snapshot_lacks_is_kept() -> None:
    snapshot = owing("being_worked", SUBMIT, ADDRESSED).build()
    original = snapshot.attempts[0]
    assert isinstance(original, TicketAttempt)
    attempt = replace(
        original,
        ticket=TicketKey("ALPHA-99"),
        pending_tracker_actions=(
            MoveTicket(ticket=TicketKey("ALPHA-99"), transition=TransitionKey.SUBMIT),
        ),
    )

    decision = decide(replace(snapshot, attempts=(attempt,)), a_project_config())

    lead(decision)


def test_a_pending_publishing_comment_on_the_milestone_issue_is_made_again() -> None:
    links = "Pull requests of M3:\n- alpha: https://code.example/alpha/pull/7"
    comment = PostComment(
        issue=TicketKey("ALPHA-903"), kind=CommentKind.PULL_REQUEST_LINKS, text=links
    )
    builder = (
        given()
        .milestone("M3", issue="ALPHA-903")
        .ticket("ALPHA-10")
        .awaiting_review()
        .pull_requests_open()
        .publish_attempt()
        .ended(AttemptState.DELIVERED)
        .owing(comment)
    )

    decision = reconcile(builder)

    assert decision.actions == (
        ReapplyStep(
            rule="tracker.reapply",
            reason="alpha-m3-publish-a1 still owes a comment on ALPHA-903",
            action=comment,
            session=SessionId("alpha-m3-publish"),
            attempt=ONE,
        ),
    )


def test_pending_actions_of_a_milestone_do_not_delay_the_start_of_another() -> None:
    builder = owing("being_worked", SUBMIT).milestone("M4").ticket("ALPHA-20").ready()

    decision = reconcile(builder)

    assert decision.actions[0] == reapply(SUBMIT, SUBMIT_OWED)
    started = [a for a in decision.actions if isinstance(a, StartSession)]
    assert [(a.milestone.text, a.ticket) for a in started] == [("M4", TicketKey("ALPHA-20"))]


def test_the_pending_actions_of_each_milestone_come_in_the_order_of_the_milestones() -> None:
    m4_submit = MoveTicket(ticket=TicketKey("ALPHA-20"), transition=TransitionKey.SUBMIT)
    builder = (
        given()
        .milestone("M4")
        .ticket("ALPHA-20")
        .being_worked()
        .attempt_of("ALPHA-20")
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .ended(AttemptState.DELIVERED)
        .owing(m4_submit)
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .ended(AttemptState.DELIVERED)
        .owing(SUBMIT)
    )

    decision = reconcile(builder)

    assert [step_of(a) for a in decision.actions] == [SUBMIT, m4_submit]


def test_pending_actions_are_made_again_under_the_kill_switch() -> None:
    decision = reconcile(owing("being_worked", SUBMIT).kill_switch())

    assert decision.actions == (reapply(SUBMIT, SUBMIT_OWED),)


def test_an_attempt_with_nothing_pending_decides_nothing() -> None:
    decision = reconcile(owing("awaiting_review"))

    lead(decision)


@generated(
    state=st.sampled_from(sorted(STATE_OF)),
    move=st.sampled_from([(SUBMIT, AttemptState.DELIVERED), (BLOCK, AttemptState.HANDED_TO_HUMAN)]),
)
def test_a_pending_transition_is_decided_only_while_its_ticket_is_in_its_source_state(
    state: str, move: tuple[MoveTicket, AttemptState]
) -> None:
    transition, outcome = move
    decision = reconcile(owing(state, transition, outcome=outcome))

    made = [a for a in decision.actions if isinstance(a, ReapplyStep)]
    assert (made != []) == (STATE_OF[state] is WorkflowState.BEING_WORKED)
    dropped = [a for a in decision.actions if isinstance(a, DropPending)]
    assert len(dropped) == (0 if made else 1)


def test_a_comment_recorded_before_a_transition_does_not_stop_the_transition() -> None:
    decision = reconcile(owing("being_worked", ADDRESSED, SUBMIT))

    lead(decision, reapply(ADDRESSED, COMMENT_OWED), reapply(SUBMIT, SUBMIT_OWED))
