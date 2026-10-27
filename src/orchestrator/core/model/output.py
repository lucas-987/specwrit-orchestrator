"""What the parsers read from the agent's output; filled by hand until they exist."""

from dataclasses import dataclass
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
class ParsedOutput:
    """`final_message` is None when the output has none."""

    final_message: str | None = None
    usage_limit: UsageLimitNotice | None = None
    usage: Usage = Usage()
