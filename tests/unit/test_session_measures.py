from datetime import UTC, datetime, timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.metrics import AttemptMetrics, BuildRun
from orchestrator.core.model.output import ParsedBuild, ParsedOutput, Usage, UsageWindow
from orchestrator.core.ports.store import AttemptTransition
from orchestrator.sessions.measures import measure

T0 = datetime(2026, 10, 15, 10, 0, tzinfo=UTC)
COLLECTED = T0 + timedelta(minutes=30)


def transition(seq: int, to: AttemptState, at: datetime) -> AttemptTransition:
    return AttemptTransition(
        attempt_id="ALPHA-10-a1",
        seq=seq,
        from_state=None,
        to_state=to,
        at=at,
        reason=None,
    )


FULL_LIFE = (
    transition(1, AttemptState.REQUESTED, T0),
    transition(2, AttemptState.PREPARING, T0 + timedelta(seconds=1)),
    transition(3, AttemptState.STARTING, T0 + timedelta(seconds=13, milliseconds=500)),
    transition(4, AttemptState.RUNNING, T0 + timedelta(seconds=20)),
)


def test_the_orchestrators_own_durations_are_taken_from_the_transitions() -> None:
    metrics = measure(ParsedOutput(), FULL_LIFE, COLLECTED, None, None)

    assert metrics == AttemptMetrics(
        partial=False,
        prepare_duration_s=12.5,
        wall_time_s=1780.0,
    )


def test_the_sidecar_readiness_duration_is_stored_in_seconds() -> None:
    metrics = measure(
        ParsedOutput(), FULL_LIFE, COLLECTED, timedelta(seconds=7, milliseconds=250), None
    )

    assert metrics.sidecar_ready_duration_s == 7.25


def test_a_missing_transition_leaves_its_duration_unknown() -> None:
    kept = (transition(1, AttemptState.PREPARING, T0), transition(2, AttemptState.RUNNING, T0))

    metrics = measure(ParsedOutput(), kept, COLLECTED, None, None)

    assert (metrics.prepare_duration_s, metrics.wall_time_s) == (None, 1800.0)


def test_no_transition_at_all_leaves_every_duration_unknown() -> None:
    assert measure(ParsedOutput(), (), COLLECTED, None, None) == AttemptMetrics(partial=False)


def test_a_clock_that_stepped_back_never_gives_a_negative_duration() -> None:
    stepped_back = (
        transition(1, AttemptState.PREPARING, T0 + timedelta(seconds=5)),
        transition(2, AttemptState.STARTING, T0),
        transition(3, AttemptState.RUNNING, COLLECTED + timedelta(seconds=1)),
    )

    metrics = measure(ParsedOutput(), stepped_back, COLLECTED, None, None)

    assert (metrics.prepare_duration_s, metrics.wall_time_s) == (0.0, 0.0)


def test_a_state_entered_twice_counts_from_its_first_entry() -> None:
    entered_twice = (
        transition(1, AttemptState.PREPARING, T0),
        transition(2, AttemptState.STARTING, T0 + timedelta(seconds=10)),
        transition(3, AttemptState.RUNNING, T0 + timedelta(seconds=20)),
        transition(4, AttemptState.RUNNING, T0 + timedelta(seconds=50)),
    )

    metrics = measure(ParsedOutput(), entered_twice, COLLECTED, None, None)

    assert metrics.wall_time_s == 1780.0


def test_every_figure_of_the_parsed_output_is_carried_over() -> None:
    reset = datetime(2026, 10, 20, tzinfo=UTC)
    parsed = ParsedOutput(
        final_message="DONE: ALPHA-10 In Review",
        usage=Usage(
            input_tokens=120,
            output_tokens=8,
            cache_read_tokens=5,
            cache_creation_tokens=6,
            turns=10,
            cost=5.39,
        ),
        api_time_s=42.0,
        tool_calls={"Bash": 3},
        usage_windows={"seven_day": UsageWindow(utilization=0.8, resets_at=reset)},
        skipped_lines=2,
    )

    metrics = measure(parsed, (), COLLECTED, None, None)

    assert metrics == AttemptMetrics(
        partial=False,
        api_time_s=42.0,
        input_tokens=120,
        output_tokens=8,
        cache_read_tokens=5,
        cache_creation_tokens=6,
        turns=10,
        cost=5.39,
        tool_calls={"Bash": 3},
        usage_windows={"seven_day": UsageWindow(utilization=0.8, resets_at=reset)},
        skipped_lines=2,
    )


def test_a_partial_output_gives_partial_metrics_with_unknown_figures() -> None:
    metrics = measure(ParsedOutput(partial=True), (), COLLECTED, None, None)

    assert metrics == AttemptMetrics(partial=True)


def test_the_builds_are_numbered_from_one_in_the_order_they_ran() -> None:
    parsed = ParsedOutput(
        builds=(
            ParsedBuild(command="./mvnw verify", started_at=T0, duration_s=750.0, succeeded=True),
            ParsedBuild(command="make", started_at=T0 + timedelta(minutes=20)),
        )
    )

    metrics = measure(parsed, (), COLLECTED, None, None)

    assert metrics.builds == (
        BuildRun(seq=1, command="./mvnw verify", started_at=T0, duration_s=750.0, succeeded=True),
        BuildRun(seq=2, command="make", started_at=T0 + timedelta(minutes=20)),
    )


@pytest.mark.parametrize("sidecar", [None, timedelta(0)], ids=["no-sidecar", "instant-sidecar"])
def test_a_sidecar_that_was_ready_at_once_is_not_confused_with_no_sidecar(
    sidecar: timedelta | None,
) -> None:
    metrics = measure(ParsedOutput(), (), COLLECTED, sidecar, None)

    assert metrics.sidecar_ready_duration_s == (None if sidecar is None else 0.0)


def test_the_queue_wait_is_stored_in_seconds() -> None:
    metrics = measure(ParsedOutput(), (), COLLECTED, None, timedelta(minutes=2, milliseconds=500))

    assert metrics.queue_wait_s == 120.5


def test_a_queue_wait_that_was_not_seen_is_unknown() -> None:
    assert measure(ParsedOutput(), (), COLLECTED, None, None).queue_wait_s is None


def test_a_queue_wait_of_a_clock_that_stepped_back_is_zero() -> None:
    metrics = measure(ParsedOutput(), (), COLLECTED, None, timedelta(seconds=-3))

    assert metrics.queue_wait_s == 0.0


def test_a_ticket_started_by_the_reconcile_that_found_it_eligible_waited_zero_not_unknown() -> None:
    metrics = measure(ParsedOutput(), (), COLLECTED, None, timedelta(0))

    assert metrics.queue_wait_s == 0.0
