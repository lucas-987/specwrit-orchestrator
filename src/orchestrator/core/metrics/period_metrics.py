"""The aggregates of the attempts of a period, whole or cut into days and weeks in UTC."""

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, timedelta

from orchestrator.core.metrics.usage import Usage, usage_of
from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.metrics import AttemptWithMetrics


@dataclass(frozen=True, kw_only=True)
class PeriodMetrics:
    """`usage_limit_pauses` counts the attempts that ended `usage_limited`, `timeouts` those
    that ended `timed_out`; `peak_utilization` is the highest utilization seen per usage
    window."""

    usage: Usage
    usage_limit_pauses: int
    timeouts: int
    peak_utilization: Mapping[str, float]


def period_metrics(attempts: Sequence[AttemptWithMetrics]) -> PeriodMetrics:
    peaks: dict[str, float] = {}
    for item in attempts:
        for name, window in item.metrics.usage_windows.items():
            peaks[name] = max(peaks.get(name, window.utilization), window.utilization)
    return PeriodMetrics(
        usage=usage_of(attempts),
        usage_limit_pauses=sum(
            1 for item in attempts if item.attempt.state is AttemptState.USAGE_LIMITED
        ),
        timeouts=sum(1 for item in attempts if item.attempt.state is AttemptState.TIMED_OUT),
        peak_utilization=peaks,
    )


def _bucketed(
    attempts: Sequence[AttemptWithMetrics], bucket: Callable[[date], date]
) -> dict[date, PeriodMetrics]:
    buckets: defaultdict[date, list[AttemptWithMetrics]] = defaultdict(list)
    for item in attempts:
        buckets[bucket(item.attempt.requested_at.astimezone(UTC).date())].append(item)
    return {start: period_metrics(buckets[start]) for start in sorted(buckets)}


def by_day(attempts: Sequence[AttemptWithMetrics]) -> dict[date, PeriodMetrics]:
    """The metrics of the attempts requested on each UTC day, oldest day first."""
    return _bucketed(attempts, lambda day: day)


def by_week(attempts: Sequence[AttemptWithMetrics]) -> dict[date, PeriodMetrics]:
    """The metrics of the attempts requested in each ISO week, keyed by its Monday."""
    return _bucketed(attempts, lambda day: day - timedelta(days=day.weekday()))
