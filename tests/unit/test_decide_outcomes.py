from dataclasses import replace
from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import (
    Decision,
    HoldTicket,
    Notify,
    RecordOutcome,
    Severity,
    StartSession,
)
from orchestrator.core.model.snapshot import HoldReason
from orchestrator.core.model.tracker_actions import (
    CommentKind,
    MoveTicket,
    PostComment,
    TrackerAction,
)
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config
from support.histories import (
    BEFORE_START,
    FIRST,
    JUST_FAILED,
    RESUMED,
    RESUMED_IN_AN_EARLIER_ENTRY,
    Past,
    worked,
)
from support.snapshots import ENTERED, NOW, SnapshotBuilder, given

ALPHA_10 = TicketKey("ALPHA-10")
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
            (SUBMIT, PostComment(issue=ALPHA_10, kind=CommentKind.REVIEW_REPLIES, text=ADDRESSED)),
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


def delivered_notice(message: str) -> Notify:
    return Notify(
        rule="ticket.delivered",
        reason="ALPHA-10-a1 ended delivered",
        event="ticket.delivered",
        severity=Severity.INFO,
        subject="alpha:ALPHA-10-a1",
        one_time=True,
        message=message,
    )


def handed_notice(message: str, attempt: int = 1) -> Notify:
    return Notify(
        rule="ticket.handed_to_human",
        reason=f"ALPHA-10-a{attempt} ended handed_to_human",
        event="ticket.handed_to_human",
        severity=Severity.WARNING,
        subject=f"alpha:ALPHA-10-a{attempt}",
        one_time=True,
        message=message,
    )


@pytest.mark.scenario("M1-S21")
def test_a_delivered_ticket_is_moved_to_review_reported_and_the_next_one_starts() -> None:
    """A delivered ticket is moved to review, reported, and the next one starts."""
    waiting = (
        collected(message=DELIVERED_LINE)
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-10")
        .used_tokens(input_tokens=1000, output_tokens=500)
    )
    collecting = reconcile(waiting)

    assert collecting.actions == (
        outcome_of(AttemptState.DELIVERED, (SUBMIT,)),
        delivered_notice("ALPHA-10 is in review (wall time 2:00:00, 1500 tokens)"),
    )

    after = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .awaiting_review()
        .attempt_of("ALPHA-10")
        .ended(AttemptState.DELIVERED)
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-10")
    )
    assert reconcile(after).actions == (
        StartSession(
            rule="ticket.start",
            reason="ALPHA-11 is the first eligible ticket of M3",
            situation=Situation.START_TICKET,
            ticket=TicketKey("ALPHA-11"),
            milestone=Milestone("M3"),
            session=SessionId("ALPHA-11"),
            attempt=Attempt(1),
            profile="work",
            argv=(),
            prepare=(),
            timeout=timedelta(hours=3),
            tracker_actions=(
                MoveTicket(ticket=TicketKey("ALPHA-11"), transition=TransitionKey.START),
                PostComment(
                    issue=TicketKey("ALPHA-11"), kind=CommentKind.PICKED_UP, text="Picked up"
                ),
            ),
        ),
    )


@pytest.mark.parametrize(
    ("tokens", "ran_for", "message"),
    [
        pytest.param(
            (1000, 500),
            timedelta(hours=1, minutes=5, seconds=3),
            "ALPHA-10 is in review (wall time 1:05:03, 1500 tokens)",
            id="wall-time-and-tokens",
        ),
        pytest.param(
            (1000, 500),
            timedelta(days=1, hours=2, minutes=3, seconds=4, milliseconds=900),
            "ALPHA-10 is in review (wall time 26:03:04, 1500 tokens)",
            id="past-a-day-and-sub-second-truncated",
        ),
        pytest.param(
            (1000, 500),
            timedelta(hours=24),
            "ALPHA-10 is in review (wall time 24:00:00, 1500 tokens)",
            id="exactly-a-day",
        ),
        pytest.param(
            (1000, None),
            timedelta(minutes=1),
            "ALPHA-10 is in review (wall time 0:01:00, 1000 tokens)",
            id="one-token-count",
        ),
        pytest.param(
            (None, 500),
            timedelta(minutes=1),
            "ALPHA-10 is in review (wall time 0:01:00, 500 tokens)",
            id="the-other-token-count",
        ),
        pytest.param(
            (0, 0),
            timedelta(minutes=1),
            "ALPHA-10 is in review (wall time 0:01:00, 0 tokens)",
            id="zero-tokens-are-known",
        ),
        pytest.param(
            (None, None),
            timedelta(minutes=1),
            "ALPHA-10 is in review (wall time 0:01:00)",
            id="no-tokens",
        ),
        pytest.param((1000, 500), None, "ALPHA-10 is in review (1500 tokens)", id="no-start-time"),
        pytest.param((None, None), None, "ALPHA-10 is in review", id="nothing-known"),
    ],
)
def test_the_delivery_notice_gives_the_wall_time_and_tokens_when_known(
    tokens: tuple[int | None, int | None], ran_for: timedelta | None, message: str
) -> None:
    builder = collected(message=DELIVERED_LINE)
    if ran_for is not None:
        builder = builder.ran_for(ran_for)
    snapshot = builder.used_tokens(*tokens).build()
    if ran_for is None:
        snapshot = replace(snapshot, attempts=(replace(snapshot.attempts[0], started_at=None),))

    decision = decide(snapshot, a_project_config())

    assert decision.actions[1:] == (delivered_notice(message),)


@pytest.mark.scenario("M1-S22")
def test_a_ticket_handed_to_the_human_is_moved_and_reported_with_the_agents_question() -> None:
    """A ticket handed to the human is moved and reported with the agent's question."""
    final = "BLOCKED: Which currency rounding applies?"

    decision = reconcile(collected(message=final))

    assert decision.actions == (
        outcome_of(AttemptState.HANDED_TO_HUMAN, (BLOCK,)),
        handed_notice(final),
    )


def test_the_whole_final_message_goes_to_the_notice_and_not_to_the_tracker() -> None:
    final = "BLOCKED: Which rounding?\nOptions: half-up or half-even."

    decision = reconcile(collected(Situation.RESUME_TICKET, message=final, number=2))

    assert decision.actions == (
        outcome_of(AttemptState.HANDED_TO_HUMAN, (BLOCK,), attempt=2),
        handed_notice(final, attempt=2),
    )


@pytest.mark.parametrize(
    ("exit_code", "message", "outcome"),
    [
        pytest.param(0, "STOPPED: the build fails", AttemptState.AGENT_STOPPED, id="stopped"),
        pytest.param(1, DELIVERED_LINE, AttemptState.FAILED, id="crashed"),
    ],
)
def test_an_attempt_that_stopped_or_crashed_is_not_reported_as_an_outcome(
    exit_code: int, message: str, outcome: AttemptState
) -> None:
    decision = reconcile(collected(exit_code=exit_code, message=message))

    assert decision.actions == (outcome_of(outcome),)


@pytest.mark.parametrize(
    ("message", "outcome", "tracker_actions"),
    [
        pytest.param(
            DELIVERED_LINE,
            AttemptState.DELIVERED,
            (SUBMIT, PostComment(issue=ALPHA_10, kind=CommentKind.REVIEW_REPLIES, text=ADDRESSED)),
            id="delivered",
        ),
        pytest.param(
            "BLOCKED: Which rounding?", AttemptState.HANDED_TO_HUMAN, (BLOCK,), id="blocked"
        ),
    ],
)
def test_a_review_session_is_not_reported_here(
    message: str, outcome: AttemptState, tracker_actions: tuple[TrackerAction, ...]
) -> None:
    decision = reconcile(collected(Situation.ADDRESS_REVIEW, message=message))

    assert decision.actions == (outcome_of(outcome, tracker_actions),)


def held_notice(attempt: int, outcome: str) -> Notify:
    return Notify(
        rule="ticket.held",
        reason="budget_exhausted",
        event="ticket.held",
        severity=Severity.WARNING,
        subject="alpha:ALPHA-10",
        one_time=False,
        message=(
            f"ALPHA-10 is held: retry budget exhausted after ALPHA-10-a{attempt} ended {outcome}"
        ),
    )


def hold_of(spent: int, allowed: int) -> HoldTicket:
    return HoldTicket(
        rule="ticket.hold",
        reason=f"retry budget exhausted: {spent} of {allowed} automatic resumptions used",
        ticket=ALPHA_10,
        hold=HoldReason.BUDGET_EXHAUSTED,
        state_entered_at=ENTERED,
    )


def collect_with(auto_resume: int, *attempts: Past) -> tuple[object, ...]:
    return decide(worked(*attempts).build(), a_project_config(auto_resume=auto_resume)).actions


@pytest.mark.scenario("M1-S18")
def test_the_retry_budget_exhausted_the_ticket_is_held() -> None:
    """The retry budget exhausted, the ticket is held."""
    assert collect_with(1, FIRST, JUST_FAILED) == (
        outcome_of(AttemptState.FAILED, attempt=2),
        hold_of(spent=1, allowed=1),
        held_notice(2, "failed"),
    )


def test_a_held_ticket_gets_no_start_at_the_next_reconcile() -> None:
    after = worked(FIRST, replace(RESUMED, state=AttemptState.FAILED)).ticket("ALPHA-10")
    after = after.held(HoldReason.BUDGET_EXHAUSTED, ENTERED)

    assert decide(after.build(), a_project_config()).actions == ()


def test_with_no_automatic_resumption_the_first_stop_holds_the_ticket() -> None:
    assert collect_with(0, replace(FIRST, state=None)) == (
        outcome_of(AttemptState.FAILED),
        hold_of(spent=0, allowed=0),
        held_notice(1, "failed"),
    )


def test_a_stop_holds_the_ticket_as_a_crash_does() -> None:
    snapshot = collected(message="STOPPED: the build fails").build()

    assert decide(snapshot, a_project_config(auto_resume=0)).actions == (
        outcome_of(AttemptState.AGENT_STOPPED),
        hold_of(spent=0, allowed=0),
        held_notice(1, "agent_stopped"),
    )


def test_two_automatic_resumptions_are_allowed_and_the_third_failure_holds() -> None:
    assert collect_with(2, replace(FIRST, state=None)) == (outcome_of(AttemptState.FAILED),)
    assert collect_with(2, FIRST, JUST_FAILED) == (outcome_of(AttemptState.FAILED, attempt=2),)
    assert collect_with(2, FIRST, RESUMED, JUST_FAILED) == (
        outcome_of(AttemptState.FAILED, attempt=3),
        hold_of(spent=2, allowed=2),
        held_notice(3, "failed"),
    )


def test_the_budget_counts_only_attempts_requested_in_the_current_state_entry() -> None:
    assert collect_with(2, FIRST, RESUMED_IN_AN_EARLIER_ENTRY, JUST_FAILED) == (
        outcome_of(AttemptState.FAILED, attempt=3),
    )


def test_the_budget_is_counted_per_ticket() -> None:
    other = (
        worked(FIRST, JUST_FAILED)
        .ticket("ALPHA-11")
        .being_worked()
        .attempt_of("ALPHA-11")
        .in_situation(Situation.RESUME_TICKET)
        .requested_in_state_entered_at(ENTERED)
        .ended(AttemptState.AGENT_STOPPED)
    )

    assert decide(other.build(), a_project_config(auto_resume=2)).actions == (
        outcome_of(AttemptState.FAILED, attempt=2),
    )


def test_an_attempt_that_does_not_count_against_the_budget_is_not_counted() -> None:
    not_counted = replace(RESUMED, counts=False)

    assert collect_with(2, FIRST, not_counted, JUST_FAILED) == (
        outcome_of(AttemptState.FAILED, attempt=3),
    )
    assert collect_with(1, FIRST, replace(JUST_FAILED, counts=False)) == (
        outcome_of(AttemptState.FAILED, attempt=2),
    )


def test_a_ticket_the_human_moved_since_is_not_held() -> None:
    moved = worked(FIRST, JUST_FAILED).ticket("ALPHA-10").ready()

    assert decide(moved.build(), a_project_config()).actions == (
        outcome_of(AttemptState.FAILED, attempt=2),
    )


def test_a_ticket_the_human_moved_to_another_entry_of_the_same_state_is_not_held() -> None:
    moved_again = worked(FIRST, JUST_FAILED).ticket("ALPHA-10").entered(NOW)

    assert decide(moved_again.build(), a_project_config()).actions == (
        outcome_of(AttemptState.FAILED, attempt=2),
    )


def test_an_attempt_of_a_ticket_the_snapshot_does_not_list_holds_nothing() -> None:
    snapshot = worked(FIRST, JUST_FAILED).build()
    milestone = snapshot.milestones[0]
    unlisted = replace(snapshot, milestones=(replace(milestone, tickets=()),))

    assert decide(unlisted, a_project_config()).actions == (
        outcome_of(AttemptState.FAILED, attempt=2),
    )


def test_an_attempt_that_is_not_collected_does_not_hide_the_next_one() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-9")
        .awaiting_review()
        .attempt_of("ALPHA-9")
        .ended(AttemptState.DELIVERED)
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .collecting()
        .exit_code(1)
    )

    assert recorded(reconcile(snapshot)) == [outcome_of(AttemptState.FAILED)]


def test_an_attempt_that_pauses_the_project_is_recorded_with_the_next_attempt() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-9")
        .being_worked()
        .attempt_of("ALPHA-9")
        .collecting()
        .usage_limit()
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .collecting()
        .exit_code(1)
    )

    assert recorded(reconcile(snapshot)) == [
        RecordOutcome(
            rule="attempt.collect",
            reason="ALPHA-9-a1 ended usage_limited",
            ticket=TicketKey("ALPHA-9"),
            session=SessionId("ALPHA-9"),
            attempt=Attempt(1),
            outcome=AttemptState.USAGE_LIMITED,
            tracker_actions=(),
        ),
        outcome_of(AttemptState.FAILED),
    ]


def collect_after_a_release(auto_resume: int, failed: Past) -> tuple[object, ...]:
    spent = (
        replace(FIRST, requested_ago=timedelta(hours=10), ended_ago=timedelta(hours=9)),
        replace(RESUMED, requested_ago=timedelta(hours=8), ended_ago=timedelta(hours=7)),
    )
    released = worked(*spent, failed).ticket("ALPHA-10").released_ago(timedelta(hours=1))
    return decide(released.build(), a_project_config(auto_resume=auto_resume)).actions


def test_a_released_ticket_is_held_again_once_its_fresh_budget_is_spent() -> None:
    failed = replace(JUST_FAILED, requested_ago=timedelta(minutes=30))

    assert collect_after_a_release(1, failed) == (
        outcome_of(AttemptState.FAILED, attempt=3),
        hold_of(spent=1, allowed=1),
        held_notice(3, "failed"),
    )


def test_a_released_ticket_is_not_held_again_while_its_fresh_budget_lasts() -> None:
    failed = replace(JUST_FAILED, requested_ago=timedelta(minutes=30))

    assert collect_after_a_release(2, failed) == (outcome_of(AttemptState.FAILED, attempt=3),)
