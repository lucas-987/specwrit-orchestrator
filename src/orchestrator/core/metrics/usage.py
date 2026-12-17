"""What a set of attempts consumed, summed."""

from collections.abc import Iterable
from dataclasses import dataclass

from orchestrator.core.metrics.totals import Total, sum_known
from orchestrator.core.model.metrics import AttemptWithMetrics


@dataclass(frozen=True, kw_only=True)
class Usage:
    """The figures of `attempts` attempts, each summed over the attempts that reported it.

    `builds` counts every build; `build_time_s` sums those that have a duration and counts
    the others as unreported."""

    attempts: int
    input_tokens: Total[int]
    output_tokens: Total[int]
    cache_read_tokens: Total[int]
    cache_creation_tokens: Total[int]
    cost: Total[float]
    wall_time_s: Total[float]
    builds: int
    build_time_s: Total[float]


def usage_of(attempts: Iterable[AttemptWithMetrics]) -> Usage:
    measures = [attempt.metrics for attempt in attempts]
    builds = [build for metrics in measures for build in (metrics.builds or ())]
    return Usage(
        attempts=len(measures),
        input_tokens=sum_known(metrics.input_tokens for metrics in measures),
        output_tokens=sum_known(metrics.output_tokens for metrics in measures),
        cache_read_tokens=sum_known(metrics.cache_read_tokens for metrics in measures),
        cache_creation_tokens=sum_known(metrics.cache_creation_tokens for metrics in measures),
        cost=sum_known(metrics.cost for metrics in measures),
        wall_time_s=sum_known(metrics.wall_time_s for metrics in measures),
        builds=len(builds),
        build_time_s=sum_known(build.duration_s for build in builds),
    )
