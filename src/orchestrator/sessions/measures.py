"""The figures of an attempt: what its output reported and what the orchestrator measured."""

from collections.abc import Sequence
from datetime import datetime, timedelta

from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.metrics import AttemptMetrics, BuildRun
from orchestrator.core.model.output import ParsedOutput
from orchestrator.core.ports.store import AttemptTransition


def measure(
    parsed: ParsedOutput,
    transitions: Sequence[AttemptTransition],
    collected_at: datetime,
    sidecar_ready: timedelta | None,
    queue_wait: timedelta | None,
) -> AttemptMetrics:
    """The preparation lasts from `preparing` to `starting`, the wall time from `running` to the
    collection; a duration whose start was not recorded is unknown. A clock that stepped back
    gives 0, never a negative figure the store would refuse."""
    # Transitions come oldest first; walking them backwards lets the earliest entry into a state
    # overwrite the later ones, so a state entered twice counts from its first entry.
    entered = {transition.to_state: transition.at for transition in reversed(transitions)}
    preparing = entered.get(AttemptState.PREPARING)
    starting = entered.get(AttemptState.STARTING)
    running = entered.get(AttemptState.RUNNING)
    return AttemptMetrics(
        partial=parsed.partial,
        prepare_duration_s=None
        if preparing is None or starting is None
        else _seconds(starting - preparing),
        queue_wait_s=None if queue_wait is None else _seconds(queue_wait),
        sidecar_ready_duration_s=None if sidecar_ready is None else _seconds(sidecar_ready),
        wall_time_s=None if running is None else _seconds(collected_at - running),
        api_time_s=parsed.api_time_s,
        input_tokens=parsed.usage.input_tokens,
        output_tokens=parsed.usage.output_tokens,
        cache_read_tokens=parsed.usage.cache_read_tokens,
        cache_creation_tokens=parsed.usage.cache_creation_tokens,
        turns=parsed.usage.turns,
        cost=parsed.usage.cost,
        tool_calls=parsed.tool_calls,
        usage_windows=parsed.usage_windows,
        skipped_lines=parsed.skipped_lines,
        builds=None
        if parsed.builds is None
        else tuple(
            BuildRun(
                seq=seq,
                command=build.command,
                started_at=build.started_at,
                duration_s=build.duration_s,
                succeeded=build.succeeded,
            )
            for seq, build in enumerate(parsed.builds, start=1)
        ),
    )


def _seconds(duration: timedelta) -> float:
    return max(0.0, duration.total_seconds())
