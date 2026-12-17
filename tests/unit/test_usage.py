from datetime import UTC, datetime

from orchestrator.core.metrics.totals import Total
from orchestrator.core.metrics.usage import Usage, usage_of
from orchestrator.core.model.metrics import AttemptMetrics, BuildRun
from support.measured import measured

STARTED = datetime(2026, 10, 12, 9, 0, tzinfo=UTC)


def build(seq: int, duration_s: float | None) -> BuildRun:
    return BuildRun(seq=seq, command="make", started_at=STARTED, duration_s=duration_s)


def test_usage_sums_tokens_cost_and_wall_time_over_every_attempt() -> None:
    first = AttemptMetrics(
        partial=False,
        input_tokens=120000,
        output_tokens=8000,
        cache_read_tokens=700,
        cache_creation_tokens=30,
        cost=1.20,
        wall_time_s=600.5,
    )
    second = AttemptMetrics(
        partial=False,
        input_tokens=50000,
        output_tokens=3000,
        cache_read_tokens=200,
        cache_creation_tokens=5,
        cost=0.50,
        wall_time_s=300.0,
    )

    usage = usage_of([measured(1, metrics=first), measured(2, metrics=second)])

    assert usage == Usage(
        attempts=2,
        input_tokens=Total(170000, 0),
        output_tokens=Total(11000, 0),
        cache_read_tokens=Total(900, 0),
        cache_creation_tokens=Total(35, 0),
        cost=Total(1.70, 0),
        wall_time_s=Total(900.5, 0),
        builds=0,
        build_time_s=Total(None, 0),
    )


def test_usage_sums_over_the_attempts_that_reported_and_counts_the_others() -> None:
    reported = AttemptMetrics(partial=False, input_tokens=120000, cost=1.20, wall_time_s=60.0)
    killed = AttemptMetrics(partial=True, wall_time_s=30.0)

    usage = usage_of([measured(1, metrics=reported), measured(2, metrics=killed)])

    assert usage.input_tokens == Total(120000, 1)
    assert usage.cost == Total(1.20, 1)
    assert usage.wall_time_s == Total(90.0, 0)


def test_usage_of_a_figure_no_attempt_reported_stays_unknown() -> None:
    killed = AttemptMetrics(partial=True)

    usage = usage_of([measured(1, metrics=killed), measured(2, metrics=killed)])

    assert usage == Usage(
        attempts=2,
        input_tokens=Total(None, 2),
        output_tokens=Total(None, 2),
        cache_read_tokens=Total(None, 2),
        cache_creation_tokens=Total(None, 2),
        cost=Total(None, 2),
        wall_time_s=Total(None, 2),
        builds=0,
        build_time_s=Total(None, 0),
    )


def test_usage_of_no_attempt_has_every_sum_unknown() -> None:
    assert usage_of([]) == Usage(
        attempts=0,
        input_tokens=Total(None, 0),
        output_tokens=Total(None, 0),
        cache_read_tokens=Total(None, 0),
        cache_creation_tokens=Total(None, 0),
        cost=Total(None, 0),
        wall_time_s=Total(None, 0),
        builds=0,
        build_time_s=Total(None, 0),
    )


def test_build_time_sums_the_builds_with_a_duration_and_leaves_out_those_without_result() -> None:
    first = AttemptMetrics(partial=False, builds=(build(1, 12.5), build(2, None)))
    second = AttemptMetrics(partial=False, builds=(build(1, 7.5),))

    usage = usage_of([measured(1, metrics=first), measured(2, metrics=second)])

    assert (usage.builds, usage.build_time_s) == (3, Total(20.0, 1))
