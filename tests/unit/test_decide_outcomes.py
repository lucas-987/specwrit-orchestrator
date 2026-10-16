from dataclasses import replace
from datetime import timedelta

import pytest

from orchestrator.core.attempts import AttemptState, Situation
from orchestrator.core.decide import decide
from orchestrator.core.decision import Decision, RecordOutcome
from orchestrator.core.tracker_actions import MoveTicket, PostComment, TrackerAction
from orchestrator.core.values import Attempt, SessionId, TicketKey
from orchestrator.core.workflow import TransitionKey
from support.configs import a_project_config
from support.snapshots import ENTERED, SnapshotBuilder, given

ALPHA_10 = TicketKey("ALPHA-10")
BEFORE_START = ENTERED - timedelta(days=1)
DELIVERED_LINE = "DONE: ALPHA-10 In Review"
ADDRESSED = "Changes addressed — see the pull request replies"


def reconcile(builder: SnapshotBuilder) -> Decision:
    return decide(builder.build(), a_project_config())


def collected(
    situation: Situation = Situation.START_TICKET,
    exit_code: int = 0,
    message: str | None = None,
    number: int = 1,
) -> SnapshotBuilder:
    """ALPHA-10 is being worked and its attempt of `situation` has just exited."""
    builder = given().milestone("M3").ticket("ALPHA-10").being_worked()
    for _ in range(number):
        builder = builder.attempt_of("ALPHA-10")
    builder = builder.in_situation(situation)
    if situation is Situation.RESUME_TICKET:
        builder = builder.requested_in_state_entered_at(ENTERED)
    else:
        builder = builder.requested_in_state_entered_at(BEFORE_START).moved_to_state_entered_at(
            ENTERED
        )
    builder = builder.ran_for(timedelta(hours=2)).collecting().exit_code(exit_code)
    return builder if message is None else builder.final_message(message)


def outcome_of(
    outcome: AttemptState,
    actions: tuple[TrackerAction, ...] = (),
    attempt: int = 1,
) -> RecordOutcome:
    return RecordOutcome(
        rule="attempt.collect",
        reason=f"ALPHA-10-a{attempt} ended {outcome.value}",
        ticket=ALPHA_10,
        session=SessionId("ALPHA-10"),
        attempt=Attempt(attempt),
        outcome=outcome,
        tracker_actions=actions,
    )


def recorded(decision: Decision) -> list[RecordOutcome]:
    return [a for a in decision.actions if isinstance(a, RecordOutcome)]


SUBMIT = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.SUBMIT)
BLOCK = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.BLOCK)


@pytest.mark.scenario("M1-S30")
@pytest.mark.parametrize(
    ("situation", "message", "outcome", "tracker_actions"),
    [
        pytest.param(
            Situation.START_TICKET,
            DELIVERED_LINE,
            AttemptState.DELIVERED,
            (SUBMIT,),
            id="start-ticket-delivered",
        ),
        pytest.param(
            Situation.RESUME_TICKET,
            DELIVERED_LINE,
            AttemptState.DELIVERED,
            (SUBMIT,),
            id="resume-ticket-delivered",
        ),
        pytest.param(
            Situation.ADDRESS_REVIEW,
            DELIVERED_LINE,
            AttemptState.DELIVERED,
            (SUBMIT, PostComment(issue=ALPHA_10, text=ADDRESSED)),
            id="address-review-delivered",
        ),
        pytest.param(
            Situation.START_TICKET,
            "BLOCKED: Which rounding?",
            AttemptState.HANDED_TO_HUMAN,
            (BLOCK,),
            id="start-ticket-blocked",
        ),
        pytest.param(
            Situation.ADDRESS_REVIEW,
            "BLOCKED: Which rounding?",
            AttemptState.HANDED_TO_HUMAN,
            (BLOCK,),
            id="address-review-blocked",
        ),
        pytest.param(
            Situation.START_TICKET,
            "STOPPED: the build fails",
            AttemptState.AGENT_STOPPED,
            (),
            id="start-ticket-stopped",
        ),
    ],
)
def test_the_moves_after_a_session_follow_its_outcome_line(
    situation: Situation,
    message: str,
    outcome: AttemptState,
    tracker_actions: tuple[TrackerAction, ...],
) -> None:
    """The moves after a session follow its outcome line."""
    decision = reconcile(collected(situation, message=message))

    assert recorded(decision) == [outcome_of(outcome, tracker_actions)]


def test_a_crashed_attempt_is_recorded_failed_with_no_tracker_action() -> None:
    assert recorded(reconcile(collected(exit_code=1))) == [outcome_of(AttemptState.FAILED)]


def test_the_outcome_of_an_attempt_of_the_second_number_names_that_attempt() -> None:
    decision = reconcile(collected(message=DELIVERED_LINE, number=2))

    assert recorded(decision) == [outcome_of(AttemptState.DELIVERED, (SUBMIT,), attempt=2)]


@pytest.mark.parametrize(
    "state",
    [
        AttemptState.REQUESTED,
        AttemptState.PREPARING,
        AttemptState.STARTING,
        AttemptState.RUNNING,
    ],
)
def test_an_attempt_that_has_not_exited_is_not_collected(state: AttemptState) -> None:
    builder = given().milestone("M3").ticket("ALPHA-10").being_worked().attempt_of("ALPHA-10")
    snapshot = builder.build()
    running = replace(snapshot.attempts[0], state=state)

    decision = decide(replace(snapshot, attempts=(running,)), a_project_config())

    assert recorded(decision) == []


def test_an_attempt_already_ended_is_not_collected_again() -> None:
    builder = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .ended(AttemptState.DELIVERED)
    )

    assert recorded(reconcile(builder)) == []


def test_a_publishing_attempt_is_left_to_the_publication() -> None:
    builder = given().milestone("M3").ticket("ALPHA-10").finished().publish_attempt().collecting()

    assert recorded(reconcile(builder.exit_code(0))) == []


def test_a_usage_limited_attempt_is_left_to_its_own_reaction() -> None:
    builder = collected(message="STOPPED: limit").usage_limit()

    assert recorded(reconcile(builder)) == []


@pytest.mark.parametrize(
    "overlay",
    ["paused", "kill_switch", "failing_precondition"],
)
def test_a_finished_attempt_is_collected_whatever_the_overlay(overlay: str) -> None:
    builder = collected(message=DELIVERED_LINE)
    builder = (
        builder.failing_precondition("tracker")
        if overlay == "failing_precondition"
        else getattr(builder, overlay)()
    )

    assert recorded(reconcile(builder)) == [outcome_of(AttemptState.DELIVERED, (SUBMIT,))]
