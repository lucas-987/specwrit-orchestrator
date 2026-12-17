from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from orchestrator.daemon.schedule import Scheduler, next_due

T0 = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)


def at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


# --- the next time of one project


@pytest.mark.parametrize(
    ("jitter", "draw", "expected"),
    [
        pytest.param(0, 0.0, 180, id="no jitter, lowest draw"),
        pytest.param(0, 0.999, 180, id="no jitter gives the exact interval"),
        pytest.param(10, 0.0, 180, id="lowest draw adds nothing"),
        pytest.param(10, 0.5, 189, id="half the draw adds half the percentage"),
        pytest.param(50, 0.5, 225, id="the widest jitter"),
    ],
)
def test_the_next_time_is_the_interval_plus_the_drawn_share_of_the_jitter(
    jitter: int, draw: float, expected: int
) -> None:
    assert next_due(T0, timedelta(minutes=3), jitter, draw) == at(expected)


@given(jitter=st.integers(0, 50), draw=st.floats(0, 1, exclude_max=True))
def test_the_jitter_stays_within_its_percentage(jitter: int, draw: float) -> None:
    wait = next_due(T0, MINUTE, jitter, draw) - T0

    assert MINUTE <= wait <= MINUTE * (1 + jitter / 100)


# --- the schedule of several projects


def scheduler() -> Scheduler:
    return Scheduler(draw=lambda: 0.0)


def test_a_project_the_scheduler_learns_of_is_due_at_once() -> None:
    schedule = scheduler()

    schedule.sync(["beta", "alpha"], T0)

    assert schedule.due(T0) == ["alpha", "beta"]


def test_two_projects_with_different_intervals_are_due_on_their_own_schedules() -> None:
    schedule = scheduler()
    schedule.sync(["alpha", "beta"], T0)
    for project, interval in (("alpha", 60), ("beta", 90)):
        schedule.started(project)
        schedule.finished(project, T0, timedelta(seconds=interval), 0)

    due = {seconds: schedule.due(at(seconds)) for seconds in (59, 60, 89, 90, 120)}

    assert due == {
        59: [],
        60: ["alpha"],
        89: ["alpha"],
        90: ["alpha", "beta"],
        120: ["alpha", "beta"],
    }


def test_a_running_project_is_not_due_again() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)

    schedule.started("alpha")

    assert schedule.due(at(3600)) == []


def test_a_finished_reconcile_schedules_the_next_one_from_its_end() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")

    schedule.finished("alpha", at(100), MINUTE, 0)

    assert (schedule.due(at(159)), schedule.due(at(160))) == ([], ["alpha"])


def test_the_jitter_of_the_draw_is_added_to_the_interval() -> None:
    schedule = Scheduler(draw=lambda: 0.5)
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")

    schedule.finished("alpha", T0, timedelta(minutes=3), 10)

    assert (schedule.due(at(188)), schedule.due(at(189))) == ([], ["alpha"])


def test_a_request_brings_an_idle_project_forward() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")
    schedule.finished("alpha", T0, timedelta(hours=1), 0)

    schedule.bring_forward("alpha", at(10))

    assert schedule.due(at(10)) == ["alpha"]


def test_a_request_for_a_running_project_is_applied_once_its_reconcile_ends() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")

    schedule.bring_forward("alpha", at(10))
    during = schedule.due(at(10))
    schedule.finished("alpha", at(20), timedelta(hours=1), 0)

    assert (during, schedule.due(at(20))) == ([], ["alpha"])


def test_a_request_is_applied_once() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")
    schedule.bring_forward("alpha", at(10))
    schedule.bring_forward("alpha", at(11))
    schedule.finished("alpha", at(20), timedelta(hours=1), 0)
    schedule.started("alpha")

    schedule.finished("alpha", at(30), timedelta(hours=1), 0)

    assert schedule.due(at(30)) == []


def test_a_request_for_a_project_nobody_schedules_is_ignored() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)

    schedule.bring_forward("gamma", T0)

    assert schedule.due(T0) == ["alpha"]


def test_a_project_the_configuration_dropped_is_no_longer_due() -> None:
    schedule = scheduler()
    schedule.sync(["alpha", "beta"], T0)

    schedule.sync(["alpha"], at(5))

    assert schedule.due(at(5)) == ["alpha"]


def test_a_project_dropped_while_it_runs_is_forgotten_when_it_ends() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")
    schedule.sync([], at(5))

    schedule.finished("alpha", at(10), MINUTE, 0)

    assert schedule.due(at(3600)) == []


def test_a_project_already_known_keeps_its_time_when_the_configuration_is_read_again() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")
    schedule.finished("alpha", T0, timedelta(hours=1), 0)

    schedule.sync(["alpha"], at(5))

    assert schedule.due(at(5)) == []


def test_the_next_wake_is_the_earliest_time_of_an_idle_project() -> None:
    schedule = scheduler()
    schedule.sync(["alpha", "beta", "gamma"], T0)
    for project, interval in (("alpha", 120), ("beta", 60)):
        schedule.started(project)
        schedule.finished(project, T0, timedelta(seconds=interval), 0)
    schedule.started("gamma")

    assert schedule.next_wake() == at(60)


def test_there_is_no_next_wake_when_nothing_is_idle() -> None:
    schedule = scheduler()
    assert schedule.next_wake() is None
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")
    assert schedule.next_wake() is None


def test_a_request_for_a_project_that_was_dropped_is_not_applied_to_its_return() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")
    schedule.bring_forward("alpha", at(10))
    schedule.sync([], at(11))
    schedule.sync(["alpha"], at(12))

    schedule.finished("alpha", at(20), timedelta(hours=1), 0)

    assert schedule.due(at(20)) == []


# --- a reconcile that does not reschedule (a dry run asked by the operator)


def test_a_project_is_running_from_its_start_to_its_end() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    before = schedule.is_running("alpha")
    schedule.started("alpha")
    during = schedule.is_running("alpha")
    schedule.finished("alpha", T0, MINUTE, 0)

    assert (before, during, schedule.is_running("alpha")) == (False, True, False)


def test_a_released_project_keeps_the_time_it_had() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")
    schedule.finished("alpha", T0, timedelta(minutes=10), 0)
    schedule.started("alpha")

    schedule.released("alpha", at(30))

    assert (schedule.due(at(599)), schedule.due(at(600))) == ([], ["alpha"])


def test_a_released_project_that_was_asked_for_meanwhile_is_due_at_once() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")
    schedule.finished("alpha", T0, timedelta(hours=1), 0)
    schedule.started("alpha")
    schedule.bring_forward("alpha", at(10))

    schedule.released("alpha", at(20))

    assert schedule.due(at(20)) == ["alpha"]


def test_a_released_project_is_not_asked_for_twice() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")
    schedule.finished("alpha", T0, timedelta(hours=1), 0)
    schedule.started("alpha")
    schedule.bring_forward("alpha", at(10))
    schedule.released("alpha", at(20))
    schedule.started("alpha")

    schedule.finished("alpha", at(30), timedelta(hours=1), 0)

    assert schedule.due(at(30)) == []


def test_a_project_dropped_while_a_reconcile_ran_stays_dropped_when_it_is_released() -> None:
    schedule = scheduler()
    schedule.sync(["alpha"], T0)
    schedule.started("alpha")
    schedule.sync([], at(5))

    schedule.released("alpha", at(10))

    assert (schedule.is_running("alpha"), schedule.due(at(3600))) == (False, [])
