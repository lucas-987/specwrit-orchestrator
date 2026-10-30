from dataclasses import replace
from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import (
    Action,
    HoldTicket,
    Notify,
    RecordOutcome,
    ReleaseHold,
    Severity,
    StartSession,
)
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import HoldReason
from orchestrator.core.model.tracker_actions import CommentKind, MoveTicket, PostComment
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config, with_situation
from support.histories import (
    BEFORE_START,
    FIRST,
    RESUMED,
    RESUMED_IN_AN_EARLIER_ENTRY,
    Past,
    worked,
)
from support.snapshots import ENTERED, NOW, SnapshotBuilder, given

ALPHA_10 = TicketKey("ALPHA-10")
BACKOFF = timedelta(minutes=10)
STOPPED_A_WHILE_AGO = replace(FIRST, ended_ago=BACKOFF)


def a_config(**changes: object) -> ProjectConfig:
    return with_situation(
        a_project_config(**({"retry_backoff": BACKOFF} | changes)),
        Situation.RESUME_TICKET,
        profile="resume",
        argv=("--resume", "{ticket}", "--tag", "{session}-a{attempt}"),
        prepare=("save-partial-state",),
        timeout=timedelta(hours=1),
    )


def resumption(attempt: int) -> StartSession:
    return StartSession(
        rule="ticket.resume",
        reason=f"ALPHA-10 can be resumed: attempt {attempt - 1} ended and the backoff passed",
        situation=Situation.RESUME_TICKET,
        ticket=ALPHA_10,
        milestone=Milestone("M3"),
        session=SessionId("ALPHA-10"),
        attempt=Attempt(attempt),
        profile="resume",
        argv=("--resume", "ALPHA-10", "--tag", f"ALPHA-10-a{attempt}"),
        prepare=("save-partial-state",),
        timeout=timedelta(hours=1),
        tracker_actions=(PostComment(issue=ALPHA_10, kind=CommentKind.RESUMED, text="Resumed"),),
    )


def actions_of(builder: SnapshotBuilder, **changes: object) -> tuple[Action, ...]:
    return decide(builder.build(), a_config(**changes)).actions


@pytest.mark.scenario("M1-S14")
def test_the_agent_ends_normally_without_delivering_the_ticket_is_resumed_once() -> None:
    """The agent ends normally without delivering: the ticket is resumed once."""
    collecting = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .collecting()
        .exit_code(0)
        .final_message("STOPPED: the build fails")
    )

    assert actions_of(collecting) == (
        RecordOutcome(
            rule="attempt.collect",
            reason="ALPHA-10-a1 ended agent_stopped",
            ticket=ALPHA_10,
            session=SessionId("ALPHA-10"),
            attempt=Attempt(1),
            outcome=AttemptState.AGENT_STOPPED,
            tracker_actions=(),
        ),
    )
    assert actions_of(worked(STOPPED_A_WHILE_AGO)) == (resumption(2),)
    resumed_and_stopped_again = worked(
        replace(FIRST, ended_ago=BACKOFF * 2), replace(RESUMED, ended_ago=BACKOFF)
    )
    assert actions_of(resumed_and_stopped_again) == ()


@pytest.mark.scenario("M1-S15")
def test_the_agent_crashes_the_ticket_is_resumed_within_the_budget() -> None:
    """The agent crashes: the ticket is resumed within the budget."""
    crashed = worked(replace(FIRST, state=AttemptState.FAILED, ended_ago=BACKOFF))

    assert actions_of(crashed) == (resumption(2),)


@pytest.mark.parametrize(
    ("since_the_end", "starts"),
    [
        pytest.param(BACKOFF - timedelta(seconds=1), False, id="one-second-before"),
        pytest.param(BACKOFF, True, id="at-the-backoff"),
        pytest.param(BACKOFF + timedelta(seconds=1), True, id="one-second-after"),
    ],
)
def test_the_resumption_starts_at_the_end_of_the_backoff(
    since_the_end: timedelta, starts: bool
) -> None:
    stopped = worked(replace(FIRST, ended_ago=since_the_end))

    assert actions_of(stopped) == ((resumption(2),) if starts else ())


def test_a_backoff_of_zero_resumes_at_the_next_reconcile() -> None:
    stopped = worked(replace(FIRST, ended_ago=timedelta(0)))

    assert actions_of(stopped, retry_backoff=timedelta(0)) == (resumption(2),)


def test_an_interrupted_ticket_waits_while_another_session_of_the_milestone_is_active() -> None:
    other_running = (
        worked(STOPPED_A_WHILE_AGO)
        .ticket("ALPHA-11")
        .being_worked()
        .attempt_of("ALPHA-11")
        .running()
    )

    assert actions_of(other_running, max_concurrent=2) == ()


def test_the_resumption_carries_the_comment_resumed_and_no_transition() -> None:
    (start,) = actions_of(worked(STOPPED_A_WHILE_AGO))

    assert isinstance(start, StartSession)
    assert start.tracker_actions == (
        PostComment(issue=ALPHA_10, kind=CommentKind.RESUMED, text="Resumed"),
    )
    assert start.attempt_id == "ALPHA-10-a2"


def test_the_attempt_of_a_resumption_is_the_next_number_of_the_session() -> None:
    twice = worked(replace(FIRST, ended_ago=BACKOFF * 3), replace(RESUMED, ended_ago=BACKOFF))

    assert actions_of(twice, auto_resume=2) == (resumption(3),)


def test_two_automatic_resumptions_are_allowed_when_the_budget_says_two() -> None:
    once = worked(replace(FIRST, ended_ago=BACKOFF * 3), replace(RESUMED, ended_ago=BACKOFF))
    spent = worked(
        replace(FIRST, ended_ago=BACKOFF * 3),
        RESUMED,
        replace(RESUMED, ended_ago=BACKOFF),
    )

    assert actions_of(once, auto_resume=2) == (resumption(3),)
    assert actions_of(spent, auto_resume=2) == ()


def test_the_budget_counts_only_attempts_requested_in_the_current_state_entry_to_resume() -> None:
    earlier = worked(
        replace(RESUMED_IN_AN_EARLIER_ENTRY, ended_ago=BACKOFF * 3),
        replace(FIRST, ended_ago=BACKOFF),
    )

    assert actions_of(earlier) == (resumption(3),)


def test_an_attempt_that_does_not_count_against_the_budget_leaves_the_resumption_allowed() -> None:
    not_counted = worked(
        replace(FIRST, ended_ago=BACKOFF * 3),
        replace(RESUMED, counts=False, ended_ago=BACKOFF),
    )

    assert actions_of(not_counted) == (resumption(3),)


def test_a_held_ticket_is_not_resumed() -> None:
    held = worked(STOPPED_A_WHILE_AGO).ticket("ALPHA-10").held(HoldReason.BUDGET_EXHAUSTED, ENTERED)

    assert actions_of(held) == ()


def test_a_hold_of_an_earlier_state_entry_does_not_stop_the_resumption() -> None:
    old_hold = (
        worked(STOPPED_A_WHILE_AGO)
        .ticket("ALPHA-10")
        .held(HoldReason.BUDGET_EXHAUSTED, BEFORE_START)
    )

    assert actions_of(old_hold) == (
        ReleaseHold(
            rule="ticket.release",
            reason="ALPHA-10 left the state entry it was held in (budget_exhausted)",
            ticket=ALPHA_10,
            hold=HoldReason.BUDGET_EXHAUSTED,
        ),
        resumption(2),
    )


def test_a_resumption_waits_for_the_session_still_running() -> None:
    running = worked(STOPPED_A_WHILE_AGO).attempt_of("ALPHA-10").running()

    assert actions_of(running) == ()


@pytest.mark.parametrize(
    "state",
    [
        AttemptState.DELIVERED,
        AttemptState.HANDED_TO_HUMAN,
        AttemptState.TIMED_OUT,
        AttemptState.CANCELLED,
    ],
)
def test_only_a_stopped_or_failed_attempt_is_followed_by_a_resumption(state: AttemptState) -> None:
    assert actions_of(worked(replace(FIRST, state=state, ended_ago=BACKOFF))) == ()


def test_a_stopped_review_session_is_not_resumed_as_a_ticket_session() -> None:
    review_session = Past(Situation.ADDRESS_REVIEW, ENTERED, ended_ago=BACKOFF)

    assert actions_of(worked(review_session)) == ()


def test_the_latest_attempt_of_the_session_decides() -> None:
    delivered_last = worked(
        replace(FIRST, ended_ago=BACKOFF * 3),
        replace(RESUMED, state=AttemptState.DELIVERED, ended_ago=BACKOFF),
    )

    assert actions_of(delivered_last, auto_resume=2) == ()


def test_a_ticket_with_no_attempt_of_the_orchestrator_in_its_state_entry_is_not_resumed() -> None:
    moved_at = ENTERED + timedelta(hours=1)
    moved_by_someone = worked(STOPPED_A_WHILE_AGO).ticket("ALPHA-10").entered(moved_at)

    assert actions_of(moved_by_someone) == (
        HoldTicket(
            rule="ticket.orphan",
            reason=(
                "ALPHA-10 is being worked and the orchestrator has no session of it "
                "in its current state entry"
            ),
            ticket=ALPHA_10,
            hold=HoldReason.ORPHAN,
            state_entered_at=moved_at,
        ),
        Notify(
            rule="ticket.orphan",
            reason="orphan",
            event="ticket.held",
            severity=Severity.WARNING,
            subject="alpha:ALPHA-10",
            one_time=False,
            message="ALPHA-10 is held: it is being worked by nobody the orchestrator knows",
        ),
    )


def test_an_attempt_without_an_end_time_is_not_resumed() -> None:
    snapshot = worked(STOPPED_A_WHILE_AGO).build()
    unended = replace(snapshot, attempts=(replace(snapshot.attempts[0], ended_at=None),))

    assert decide(unended, a_config()).actions == ()


def test_a_ticket_that_is_not_being_worked_is_not_resumed() -> None:
    blocked = worked(STOPPED_A_WHILE_AGO).ticket("ALPHA-10").needs_human()

    assert actions_of(blocked) == (
        Notify(
            rule="milestone.awaiting_human",
            reason="M3 waits for the human: ALPHA-10 needs_human",
            event="milestone.awaiting_human",
            severity=Severity.INFO,
            subject="alpha:M3",
            one_time=True,
        ),
    )


@pytest.mark.parametrize("overlay", ["paused", "kill_switch"])
def test_a_paused_project_or_the_kill_switch_resumes_nothing(overlay: str) -> None:
    builder = getattr(worked(STOPPED_A_WHILE_AGO), overlay)()

    assert actions_of(builder) == ()


def test_a_failed_precondition_resumes_nothing() -> None:
    builder = worked(STOPPED_A_WHILE_AGO).failing_precondition("tracker")

    assert actions_of(builder) == (
        Notify(
            rule="project.degraded",
            reason="precondition failed: tracker",
            event="project.degraded",
            severity=Severity.CRITICAL,
            subject="alpha:tracker",
            one_time=False,
        ),
    )


def test_a_resumption_needs_a_free_session_slot() -> None:
    busy = (
        worked(STOPPED_A_WHILE_AGO)
        .milestone("M4")
        .ticket("ALPHA-20")
        .being_worked()
        .attempt_of("ALPHA-20")
        .running()
    )

    assert actions_of(busy) == ()
    assert actions_of(busy, max_concurrent=2) == (resumption(2),)


def test_a_resumption_is_not_a_first_session_of_the_milestone() -> None:
    assert actions_of(worked(STOPPED_A_WHILE_AGO)) == (resumption(2),)


def start_of_alpha_20() -> StartSession:
    key = TicketKey("ALPHA-20")
    return StartSession(
        rule="ticket.start",
        reason="ALPHA-20 is the first eligible ticket of M4",
        situation=Situation.START_TICKET,
        ticket=key,
        milestone=Milestone("M4"),
        session=SessionId("ALPHA-20"),
        attempt=Attempt(1),
        profile="work",
        argv=(),
        prepare=(),
        timeout=timedelta(hours=3),
        tracker_actions=(
            MoveTicket(ticket=key, transition=TransitionKey.START),
            PostComment(issue=key, kind=CommentKind.PICKED_UP, text="Picked up"),
        ),
    )


def test_a_resumption_takes_a_slot_and_leaves_the_others_to_the_other_milestones() -> None:
    two = worked(STOPPED_A_WHILE_AGO).milestone("M4").ticket("ALPHA-20").ready()
    first_session_of_m4 = Notify(
        rule="milestone.started",
        reason="first session of M4",
        event="milestone.started",
        severity=Severity.INFO,
        subject="alpha:M4",
        one_time=True,
    )

    assert actions_of(two, max_concurrent=2) == (
        resumption(2),
        start_of_alpha_20(),
        first_session_of_m4,
    )
    assert actions_of(two, max_concurrent=1) == (resumption(2),)


RELEASED_AGO = timedelta(hours=1)
SPENT_BEFORE_THE_RELEASE = (
    replace(FIRST, requested_ago=timedelta(hours=10), ended_ago=timedelta(hours=9)),
    replace(RESUMED, requested_ago=timedelta(hours=8), ended_ago=timedelta(hours=7)),
)


def after_the_release(*, ended_ago: timedelta) -> Past:
    return replace(RESUMED, requested_ago=timedelta(minutes=30), ended_ago=ended_ago)


def released(*attempts: Past, ago: timedelta = RELEASED_AGO) -> SnapshotBuilder:
    return worked(*attempts).ticket("ALPHA-10").released_ago(ago)


def test_a_released_ticket_whose_budget_was_spent_is_resumed() -> None:
    assert actions_of(released(*SPENT_BEFORE_THE_RELEASE)) == (resumption(3),)


def test_the_fresh_budget_allows_as_many_resumptions_as_the_configuration_says() -> None:
    once = after_the_release(ended_ago=BACKOFF)
    twice = replace(once, requested_ago=timedelta(minutes=40))

    assert actions_of(released(*SPENT_BEFORE_THE_RELEASE, once), auto_resume=2) == (resumption(4),)
    assert actions_of(released(*SPENT_BEFORE_THE_RELEASE, twice, once), auto_resume=2) == ()


@pytest.mark.parametrize(
    ("requested_after_the_release", "resumed"),
    [
        pytest.param(-timedelta(seconds=1), True, id="one-second-before"),
        pytest.param(timedelta(0), True, id="at-the-release"),
        pytest.param(timedelta(seconds=1), False, id="one-second-after"),
    ],
)
def test_only_the_attempts_requested_after_the_release_count_against_the_budget(
    requested_after_the_release: timedelta, resumed: bool
) -> None:
    stopped = replace(
        RESUMED,
        requested_ago=RELEASED_AGO - requested_after_the_release,
        ended_ago=BACKOFF,
    )
    first = replace(FIRST, requested_ago=timedelta(hours=10), ended_ago=timedelta(hours=9))

    assert actions_of(released(first, stopped)) == ((resumption(3),) if resumed else ())


def test_a_release_before_the_state_entry_leaves_the_whole_entry_counted() -> None:
    entered_after_the_release = RELEASED_AGO - timedelta(minutes=30)
    moved = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .entered(NOW - entered_after_the_release)
        .attempt_of("ALPHA-10")
        .in_situation(Situation.RESUME_TICKET)
        .requested_in_state_entered_at(NOW - entered_after_the_release)
        .ended(AttemptState.AGENT_STOPPED)
        .ended_ago(BACKOFF)
        .ticket("ALPHA-10")
        .released_ago(RELEASED_AGO)
    )

    assert actions_of(moved) == ()


@pytest.mark.parametrize("state", [AttemptState.TIMED_OUT, AttemptState.CANCELLED])
@pytest.mark.parametrize(
    ("released_ago", "resumed"),
    [
        pytest.param(None, False, id="never-released"),
        pytest.param(timedelta(hours=8), False, id="released-before-the-attempt-ended"),
        pytest.param(timedelta(hours=7), True, id="released-when-the-attempt-ended"),
        pytest.param(RELEASED_AGO, True, id="released-after-the-attempt-ended"),
    ],
)
def test_a_timed_out_or_cancelled_session_is_resumed_only_once_its_hold_was_released(
    state: AttemptState, released_ago: timedelta | None, resumed: bool
) -> None:
    ended = replace(
        FIRST, state=state, requested_ago=timedelta(hours=10), ended_ago=timedelta(hours=7)
    )
    builder = worked(ended).ticket("ALPHA-10")
    if released_ago is not None:
        builder = builder.released_ago(released_ago)

    assert actions_of(builder) == ((resumption(2),) if resumed else ())
