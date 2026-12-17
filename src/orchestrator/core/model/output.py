"""What the parsers read from the agent's output."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True, kw_only=True)
class UsageLimitNotice:
    """A recognised usage-limit message; `reset_at` is None when its reset time is unreadable."""

    message: str
    reset_at: datetime | None = None


@dataclass(frozen=True, kw_only=True)
class Usage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None
    turns: int | None = None
    cost: float | None = None


@dataclass(frozen=True, kw_only=True)
class UsageWindow:
    """The last utilization (0 to 1) seen for a usage window, and when the window resets."""

    utilization: float
    resets_at: datetime


@dataclass(frozen=True, kw_only=True)
class ParsedBuild:
    """A build the agent ran; `duration_s` and `succeeded` are None when its result never came."""

    command: str
    started_at: datetime
    duration_s: float | None = None
    succeeded: bool | None = None


@dataclass(frozen=True, kw_only=True)
class ParsedOutput:
    """`final_message` is None when the output has none. `partial` is set when the output has no
    final result, so that every figure the result carries is unknown, never zero.
    `skipped_lines` counts the lines that could not be read."""

    final_message: str | None = None
    usage_limit: UsageLimitNotice | None = None
    usage: Usage = Usage()
    api_time_s: float | None = None
    tool_calls: Mapping[str, int] = field(default_factory=dict)
    builds: tuple[ParsedBuild, ...] | None = ()
    usage_windows: Mapping[str, UsageWindow] = field(default_factory=dict)
    partial: bool = False
    skipped_lines: int = 0
