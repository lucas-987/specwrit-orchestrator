from dataclasses import replace
from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation, StopCause
from orchestrator.core.model.decision import (
    Action,
    HoldTicket,
    Notify,
    RecordOutcome,
    Severity,
    StopSession,
)
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import HoldReason
from orchestrator.core.model.values import Attempt, SessionId, TicketKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config, with_situation
from support.histories import session_of_alpha_10
from support.snapshots import ENTERED, SnapshotBuilder, given

ALPHA_10 = TicketKey("ALPHA-10")
TIMEOUT = timedelta(hours=3)
ONE_SECOND = timedelta(seconds=1)


def a_config(**changes: object) -> ProjectConfig:
    return a_project_config(**changes)


def stop_of(attempt: int = 1, timeout: str = "3:00:00") -> StopSession:
    return StopSession(
        rule="session.stop",
        reason=f"ALPHA-10-a{attempt} reached its timeout of {timeout}",
        session=SessionId("ALPHA-10"),
        attempt=Attempt(attempt),
        cause=StopCause.TIMEOUT,
    )


def timed_out_record() -> RecordOutcome:
    return RecordOutcome(
        rule="attempt.collect",
        reason="ALPHA-10-a1 ended timed_out",
        ticket=ALPHA_10,
        session=SessionId("ALPHA-10"),
        attempt=Attempt(1),
        outcome=AttemptState.TIMED_OUT,
        tracker_actions=(),
    )


def timed_out_alert() -> Notify:
    return Notify(
        rule="session.timed_out",
        reason="ALPHA-10-a1 ended timed_out",
        event="session.timed_out",
        severity=Severity.CRITICAL,
        subject="alpha:ALPHA-10-a1",
        one_time=True,
        message="ALPHA-10-a1 was stopped at its timeout",
    )


def actions_of(builder: SnapshotBuilder, config: ProjectConfig | None = None) -> tuple[Action, ...]:
    return decide(builder.build(), config or a_config()).actions


@pytest.mark.parametrize(
    ("running_for", "stops"),
    [
        pytest.param(TIMEOUT - ONE_SECOND, False, id="one-second-before"),
        pytest.param(TIMEOUT, True, id="at-the-timeout"),
        pytest.param(TIMEOUT + ONE_SECOND, True, id="one-second-after"),
    ],
)
def test_a_running_session_is_stopped_at_its_timeout(running_for: timedelta, stops: bool) -> None:
    builder = session_of_alpha_10().running_for(running_for)

    assert actions_of(builder) == ((stop_of(),) if stops else ())


def test_a_situation_with_its_own_timeout_overrides_the_profile_timeout() -> None:
    resumed = session_of_alpha_10(Situation.RESUME_TICKET).running_for(timedelta(hours=1))
    config = with_situation(a_config(), Situation.RESUME_TICKET, timeout=timedelta(hours=1))

    assert actions_of(resumed, config) == (stop_of(timeout="1:00:00"),)
    assert actions_of(resumed) == ()


@pytest.mark.parametrize("cause", list(StopCause))
def test_a_session_already_asked_to_stop_is_not_stopped_twice(cause: StopCause) -> None:
    builder = session_of_alpha_10().running_for(TIMEOUT).stopped_by(cause)

    assert actions_of(builder) == ()


@pytest.mark.parametrize(
    "state",
    [AttemptState.REQUESTED, AttemptState.PREPARING, AttemptState.STARTING],
)
def test_a_session_that_has_not_started_running_is_not_stopped(state: AttemptState) -> None:
    builder = session_of_alpha_10().ran_for(TIMEOUT * 2)
    snapshot = builder.build()
    waiting = replace(snapshot, attempts=(replace(snapshot.attempts[0], state=state),))

    assert decide(waiting, a_config()).actions == ()


def test_a_running_attempt_without_a_start_time_is_not_stopped() -> None:
    snapshot = session_of_alpha_10().running().build()
    unstarted = replace(snapshot, attempts=(replace(snapshot.attempts[0], started_at=None),))

    assert decide(unstarted, a_config()).actions == ()


@pytest.mark.parametrize("overlay", ["paused", "kill_switch"])
def test_the_timeout_stops_a_session_whatever_the_overlay(overlay: str) -> None:
    builder = getattr(session_of_alpha_10().running_for(TIMEOUT), overlay)()

    assert actions_of(builder) == (stop_of(),)


def test_a_publishing_session_is_stopped_at_its_timeout_too() -> None:
    builder = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .awaiting_review()
        .publish_attempt()
        .running_for(TIMEOUT)
    )

    stop, *_ = actions_of(builder)
    assert stop == (
        StopSession(
            rule="session.stop",
            reason="alpha-m3-publish-a1 reached its timeout of 3:00:00",
            session=SessionId("alpha-m3-publish"),
            attempt=Attempt(1),
            cause=StopCause.TIMEOUT,
        )
    )


@pytest.mark.scenario("M1-S16")
def test_a_session_past_its_timeout_is_stopped_and_never_retried_automatically() -> None:
    """A session past its timeout is stopped and never retried automatically."""
    running = session_of_alpha_10().running_for(TIMEOUT)
    assert actions_of(running) == (stop_of(),)

    stopped = session_of_alpha_10().ran_for(TIMEOUT).collecting().stopped_by(StopCause.TIMEOUT)
    assert actions_of(stopped) == (
        timed_out_record(),
        timed_out_alert(),
        HoldTicket(
            rule="ticket.hold",
            reason="ALPHA-10-a1 was stopped at its timeout",
            ticket=ALPHA_10,
            hold=HoldReason.TIMED_OUT,
            state_entered_at=ENTERED,
        ),
        Notify(
            rule="ticket.held",
            reason="timed_out",
            event="ticket.held",
            severity=Severity.WARNING,
            subject="alpha:ALPHA-10",
            one_time=False,
            message="ALPHA-10 is held: ALPHA-10-a1 was stopped at its timeout",
        ),
    )

    held = (
        session_of_alpha_10()
        .ran_for(TIMEOUT)
        .ended(AttemptState.TIMED_OUT)
        .ticket("ALPHA-10")
        .held(HoldReason.TIMED_OUT, ENTERED)
    )
    assert actions_of(held) == ()
    long_after = held.at(held.build().now + timedelta(days=1))
    assert actions_of(long_after) == ()


def test_a_timed_out_attempt_of_a_ticket_moved_since_holds_nothing() -> None:
    moved = (
        session_of_alpha_10()
        .ran_for(TIMEOUT)
        .collecting()
        .stopped_by(StopCause.TIMEOUT)
        .ticket("ALPHA-10")
        .entered(ENTERED + timedelta(hours=1))
    )

    assert actions_of(moved) == (timed_out_record(), timed_out_alert())


def test_a_session_left_alone_does_not_hide_the_next_one_past_its_timeout() -> None:
    builder = (
        session_of_alpha_10()
        .running_for(TIMEOUT)
        .stopped_by(StopCause.TIMEOUT)
        .milestone("M4")
        .ticket("ALPHA-20")
        .being_worked()
        .attempt_of("ALPHA-20")
        .requested_in_state_entered_at(ENTERED)
        .running_for(TIMEOUT)
    )

    assert actions_of(builder) == (
        StopSession(
            rule="session.stop",
            reason="ALPHA-20-a1 reached its timeout of 3:00:00",
            session=SessionId("ALPHA-20"),
            attempt=Attempt(1),
            cause=StopCause.TIMEOUT,
        ),
    )


@pytest.mark.parametrize(
    ("stop", "expected"),
    [
        pytest.param(StopCause.TIMEOUT, (timed_out_record(), timed_out_alert()), id="timed-out"),
        pytest.param(
            StopCause.OPERATOR,
            (
                replace(
                    timed_out_record(),
                    reason="ALPHA-10-a1 ended cancelled",
                    outcome=AttemptState.CANCELLED,
                ),
            ),
            id="cancelled",
        ),
    ],
)
def test_a_stopped_session_of_a_ticket_no_longer_being_worked_holds_nothing(
    stop: StopCause, expected: tuple[Action, ...]
) -> None:
    left = (
        session_of_alpha_10()
        .ran_for(TIMEOUT)
        .collecting()
        .stopped_by(stop)
        .ticket("ALPHA-10")
        .needs_human()
    )

    assert actions_of(left) == expected
