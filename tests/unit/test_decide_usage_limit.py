from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import (
    Action,
    EndPause,
    HoldTicket,
    Notify,
    PauseProject,
    RecordOutcome,
    Severity,
    StartSession,
)
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import HoldReason
from orchestrator.core.model.tracker_actions import CommentKind, MoveTicket, PostComment
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config
from support.histories import FIRST, RESUMED, Past, session_of_alpha_10, worked
from support.snapshots import ENTERED, NOW, SnapshotBuilder, given

ALPHA_10 = TicketKey("ALPHA-10")
RESET = datetime(2026, 10, 15, 14, 0, tzinfo=UTC)
BACKOFF = timedelta(minutes=10)
DEFAULT_PAUSE = timedelta(hours=1)


def a_config(**changes: object) -> ProjectConfig:
    return a_project_config(
        **({"retry_backoff": BACKOFF, "default_pause": DEFAULT_PAUSE} | changes)
    )


def actions_of(builder: SnapshotBuilder, **changes: object) -> tuple[Action, ...]:
    return decide(builder.build(), a_config(**changes)).actions


def limited(reset_at: datetime | None = RESET) -> SnapshotBuilder:
    """The session of ALPHA-10 has just exited with a usage-limit message."""
    return (
        session_of_alpha_10()
        .ran_for(timedelta(hours=1))
        .collecting()
        .exit_code(1)
        .usage_limit(reset_at)
    )


def limited_record() -> RecordOutcome:
    return RecordOutcome(
        rule="attempt.collect",
        reason="ALPHA-10-a1 ended usage_limited",
        ticket=ALPHA_10,
        session=SessionId("ALPHA-10"),
        attempt=Attempt(1),
        outcome=AttemptState.USAGE_LIMITED,
        tracker_actions=(),
    )


def pauses_until(until: datetime) -> tuple[PauseProject, Notify]:
    return (
        PauseProject(
            rule="project.pause",
            reason=f"ALPHA-10-a1 ended usage_limited: paused until {until.isoformat()}",
            until=until,
        ),
        Notify(
            rule="project.paused",
            reason="ALPHA-10-a1 ended usage_limited",
            event="project.paused",
            severity=Severity.WARNING,
            subject="alpha:usage_limit",
            one_time=False,
            message=f"alpha is paused until {until.isoformat()}: usage limit reached",
        ),
    )


def resumption(attempt: int = 2, *, counts: bool) -> StartSession:
    return StartSession(
        rule="ticket.resume",
        reason=f"ALPHA-10 can be resumed: attempt {attempt - 1} ended and the backoff passed",
        situation=Situation.RESUME_TICKET,
        ticket=ALPHA_10,
        milestone=Milestone("M3"),
        session=SessionId("ALPHA-10"),
        attempt=Attempt(attempt),
        profile="work",
        argv=(),
        prepare=(),
        timeout=timedelta(hours=3),
        tracker_actions=(PostComment(issue=ALPHA_10, kind=CommentKind.RESUMED, text="Resumed"),),
        counts_against_budget=counts,
    )


def end_of_the_pause(until: datetime = RESET) -> EndPause:
    return EndPause(rule="project.resume", reason=f"the pause until {until.isoformat()} has passed")


def limited_once(ended_ago: timedelta, *, pause_until: datetime | None = RESET) -> SnapshotBuilder:
    builder = worked(replace(FIRST, state=AttemptState.USAGE_LIMITED, ended_ago=ended_ago))
    return builder if pause_until is None else builder.paused_until(pause_until)


@pytest.mark.scenario("M1-S17")
def test_a_usage_limit_pauses_the_project_not_the_ticket() -> None:
    """A usage limit pauses the project, not the ticket."""
    assert actions_of(limited()) == (limited_record(), *pauses_until(RESET))

    at_the_reset = limited_once(timedelta(hours=2)).at(RESET)
    assert actions_of(at_the_reset) == (end_of_the_pause(), resumption(counts=False))


def test_a_usage_limit_without_a_readable_reset_time_pauses_for_the_default_pause() -> None:
    assert actions_of(limited(reset_at=None)) == (
        limited_record(),
        *pauses_until(NOW + DEFAULT_PAUSE),
    )
    assert actions_of(limited(reset_at=None), default_pause=timedelta(minutes=5)) == (
        limited_record(),
        *pauses_until(NOW + timedelta(minutes=5)),
    )


def test_a_reset_time_already_passed_at_collection_is_the_end_of_the_pause() -> None:
    passed = NOW - timedelta(minutes=5)

    assert actions_of(limited(reset_at=passed)) == (limited_record(), *pauses_until(passed))


def test_a_usage_limit_leaves_a_session_of_another_milestone_running() -> None:
    other_milestone = (
        limited().milestone("M4").ticket("ALPHA-20").being_worked().attempt_of("ALPHA-20").running()
    )

    assert actions_of(other_milestone, max_concurrent=2) == (limited_record(), *pauses_until(RESET))


def test_a_usage_limit_starts_nothing_else_in_the_same_decision() -> None:
    another_ticket_ready = limited().milestone("M4").ticket("ALPHA-20").ready()

    assert actions_of(another_ticket_ready, max_concurrent=2) == (
        limited_record(),
        *pauses_until(RESET),
    )


def test_a_usage_limit_does_not_replace_a_pause_already_in_place() -> None:
    assert actions_of(limited().paused()) == (limited_record(),)
    assert actions_of(limited().paused_until(RESET + timedelta(hours=1))) == (limited_record(),)


@pytest.mark.parametrize(
    ("until", "ends"),
    [
        pytest.param(None, False, id="manual"),
        pytest.param(NOW + timedelta(seconds=1), False, id="one-second-before"),
        pytest.param(NOW, True, id="at-the-reset"),
        pytest.param(NOW - timedelta(hours=1), True, id="long-passed"),
    ],
)
def test_the_pause_ends_when_its_reset_time_is_reached(until: datetime | None, ends: bool) -> None:
    builder = given().milestone("M3")
    builder = builder.paused() if until is None else builder.paused_until(until)

    assert actions_of(builder) == ((end_of_the_pause(until),) if until and ends else ())


def test_the_resumption_waits_for_the_backoff_counted_from_the_end_of_the_attempt() -> None:
    assert actions_of(limited_once(BACKOFF - timedelta(seconds=1), pause_until=NOW)) == (
        end_of_the_pause(NOW),
    )
    assert actions_of(limited_once(BACKOFF, pause_until=NOW)) == (
        end_of_the_pause(NOW),
        resumption(counts=False),
    )


def test_a_paused_project_does_not_resume_the_limited_ticket() -> None:
    assert actions_of(limited_once(timedelta(hours=2), pause_until=NOW + timedelta(hours=1))) == ()


def test_a_resumption_after_a_usage_limit_is_free_even_when_the_budget_is_spent() -> None:
    spent = worked(
        replace(FIRST, ended_ago=BACKOFF * 3),
        replace(RESUMED, state=AttemptState.USAGE_LIMITED, ended_ago=BACKOFF),
    )

    assert actions_of(spent) == (resumption(3, counts=False),)


def test_after_a_limited_resumption_fails_the_budget_counts_the_attempts_that_count() -> None:
    limited_then_failed = worked(
        replace(FIRST, state=AttemptState.USAGE_LIMITED, ended_ago=BACKOFF * 3),
        Past(Situation.RESUME_TICKET, ENTERED, state=None, counts=False),
    )
    failed_after_counting = worked(
        replace(FIRST, state=AttemptState.USAGE_LIMITED, ended_ago=BACKOFF * 3),
        Past(Situation.RESUME_TICKET, ENTERED, state=None),
    )

    failed = RecordOutcome(
        rule="attempt.collect",
        reason="ALPHA-10-a2 ended failed",
        ticket=ALPHA_10,
        session=SessionId("ALPHA-10"),
        attempt=Attempt(2),
        outcome=AttemptState.FAILED,
        tracker_actions=(),
    )
    assert actions_of(limited_then_failed) == (failed,)
    assert actions_of(failed_after_counting) == (
        failed,
        HoldTicket(
            rule="ticket.hold",
            reason="retry budget exhausted: 1 of 1 automatic resumptions used",
            ticket=ALPHA_10,
            hold=HoldReason.BUDGET_EXHAUSTED,
            state_entered_at=ENTERED,
        ),
        Notify(
            rule="ticket.held",
            reason="budget_exhausted",
            event="ticket.held",
            severity=Severity.WARNING,
            subject="alpha:ALPHA-10",
            one_time=False,
            message="ALPHA-10 is held: retry budget exhausted after ALPHA-10-a2 ended failed",
        ),
    )


def test_a_started_session_is_still_charged_to_the_budget() -> None:
    ready = given().milestone("M3").ticket("ALPHA-10").ready()

    (start, *_) = actions_of(ready)
    assert isinstance(start, StartSession)
    assert start.counts_against_budget is True
    assert start.tracker_actions == (
        MoveTicket(ticket=ALPHA_10, transition=TransitionKey.START),
        PostComment(issue=ALPHA_10, kind=CommentKind.PICKED_UP, text="Picked up"),
    )
