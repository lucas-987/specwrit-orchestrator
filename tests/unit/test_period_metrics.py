import time
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from orchestrator.core.metrics.period_metrics import PeriodMetrics, by_day, by_week, period_metrics
from orchestrator.core.metrics.totals import Total
from orchestrator.core.metrics.usage import usage_of
from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.metrics import AttemptMetrics
from orchestrator.core.model.output import UsageWindow
from support.measured import measured

RESET = datetime(2026, 10, 13, 0, 0, tzinfo=UTC)


def window(utilization: float) -> UsageWindow:
    return UsageWindow(utilization=utilization, resets_at=RESET)


def test_a_period_counts_usage_limit_pauses_and_timeouts() -> None:
    attempts = [
        measured(1, state=AttemptState.USAGE_LIMITED),
        measured(2, state=AttemptState.TIMED_OUT),
        measured(3, state=AttemptState.USAGE_LIMITED),
        measured(4, state=AttemptState.DELIVERED),
        measured(5, state=AttemptState.FAILED),
    ]

    metrics = period_metrics(attempts)

    assert (metrics.usage_limit_pauses, metrics.timeouts) == (2, 1)


def test_a_period_totals_the_usage_of_its_attempts() -> None:
    attempts = [
        measured(1, metrics=AttemptMetrics(partial=False, input_tokens=120000, cost=1.20)),
        measured(2, metrics=AttemptMetrics(partial=False, input_tokens=50000, cost=0.50)),
    ]

    metrics = period_metrics(attempts)

    assert metrics.usage == usage_of(attempts)
    assert (metrics.usage.input_tokens, metrics.usage.cost) == (Total(170000, 0), Total(1.70, 0))


def test_a_period_keeps_the_highest_utilization_seen_per_window() -> None:
    attempts = [
        measured(
            1,
            metrics=AttemptMetrics(
                partial=False, usage_windows={"five_hour": window(0.4), "seven_day": window(0.9)}
            ),
        ),
        measured(
            2, metrics=AttemptMetrics(partial=False, usage_windows={"five_hour": window(0.7)})
        ),
        measured(
            3,
            metrics=AttemptMetrics(
                partial=False, usage_windows={"five_hour": window(0.2), "seven_day": window(0.3)}
            ),
        ),
    ]

    assert period_metrics(attempts).peak_utilization == {"five_hour": 0.7, "seven_day": 0.9}


def test_a_period_with_no_attempt_has_nothing_to_count() -> None:
    assert period_metrics([]) == PeriodMetrics(
        usage=usage_of([]), usage_limit_pauses=0, timeouts=0, peak_utilization={}
    )


SUNDAY_LAST_SECOND = datetime(2026, 10, 11, 23, 59, 59, tzinfo=UTC)
MONDAY_MIDNIGHT = datetime(2026, 10, 12, 0, 0, tzinfo=UTC)
MONDAY_LATER = datetime(2026, 10, 12, 15, 0, tzinfo=UTC)
MONDAY_PARIS_NIGHT = datetime(2026, 10, 12, 1, 0, tzinfo=timezone(timedelta(hours=2)))


def test_attempts_are_bucketed_per_day_in_utc() -> None:
    attempts = [
        measured(1, requested_at=MONDAY_MIDNIGHT),
        measured(2, requested_at=SUNDAY_LAST_SECOND),
        measured(3, requested_at=MONDAY_LATER, state=AttemptState.TIMED_OUT),
        measured(4, requested_at=MONDAY_PARIS_NIGHT, state=AttemptState.USAGE_LIMITED),
    ]

    days = by_day(attempts)

    assert list(days) == [date(2026, 10, 11), date(2026, 10, 12)]
    assert days[date(2026, 10, 11)] == period_metrics([attempts[1], attempts[3]])
    assert days[date(2026, 10, 12)] == period_metrics([attempts[0], attempts[2]])


def test_attempts_are_bucketed_per_iso_week_starting_on_monday() -> None:
    attempts = [
        measured(1, requested_at=MONDAY_MIDNIGHT),
        measured(2, requested_at=SUNDAY_LAST_SECOND),
        measured(3, requested_at=datetime(2026, 10, 18, 22, 0, tzinfo=UTC)),
        measured(4, requested_at=datetime(2026, 10, 19, 0, 0, tzinfo=UTC)),
    ]

    weeks = by_week(attempts)

    assert list(weeks) == [date(2026, 10, 5), date(2026, 10, 12), date(2026, 10, 19)]
    assert weeks[date(2026, 10, 5)] == period_metrics([attempts[1]])
    assert weeks[date(2026, 10, 12)] == period_metrics([attempts[0], attempts[2]])
    assert weeks[date(2026, 10, 19)] == period_metrics([attempts[3]])


def test_no_attempt_gives_no_bucket() -> None:
    assert (by_day([]), by_week([])) == ({}, {})


@pytest.fixture
def tokyo_time(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("tokyo_time")
def test_the_day_is_the_utc_day_whatever_the_time_zone_of_the_host() -> None:
    evening_utc = datetime(2026, 10, 11, 20, 0, tzinfo=UTC)

    assert list(by_day([measured(1, requested_at=evening_utc)])) == [date(2026, 10, 11)]
