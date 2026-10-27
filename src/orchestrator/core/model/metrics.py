"""What an attempt cost: its durations, usage, tool calls and builds, as the store keeps them."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from orchestrator.core.model.attempts import AttemptRecord


@dataclass(frozen=True, kw_only=True)
class UsageWindow:
    """The last utilization (0 to 1) seen for a usage window, and when the window resets."""

    utilization: float
    resets_at: datetime


@dataclass(frozen=True, kw_only=True)
class BuildRun:
    """One build the agent ran; `seq` starts at 1. `duration_s` and `succeeded` are None when
    the result of the build never came."""

    seq: int
    command: str
    started_at: datetime
    duration_s: float | None = None
    succeeded: bool | None = None


@dataclass(frozen=True, kw_only=True)
class AttemptMetrics:
    """The figures of one attempt that reached `collecting`; a figure that was not measured or
    reported is None, never zero. `partial` is set when the output has no final result."""

    partial: bool
    queue_wait_s: float | None = None
    prepare_duration_s: float | None = None
    sidecar_ready_duration_s: float | None = None
    wall_time_s: float | None = None
    api_time_s: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None
    turns: int | None = None
    cost: float | None = None
    tool_calls: Mapping[str, int] = field(default_factory=dict)
    usage_windows: Mapping[str, UsageWindow] = field(default_factory=dict)
    skipped_lines: int = 0
    builds: tuple[BuildRun, ...] = ()


@dataclass(frozen=True, kw_only=True)
class AttemptWithMetrics:
    """An attempt record with the metrics stored for it."""

    attempt: AttemptRecord
    metrics: AttemptMetrics
