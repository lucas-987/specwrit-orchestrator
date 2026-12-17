"""The lines of a `claude-stream-json` output that the parser reads, as Pydantic models. A field
the parser does not read is not modelled, so that a new version of the CLI adding fields, or a
line type, changes nothing."""

from datetime import UTC, datetime
from typing import Annotated

from pydantic import BeforeValidator, Field

from orchestrator.adapters.validation import Wire


def _from_unix(value: object) -> datetime:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"not a Unix timestamp: {value!r}")
    try:
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError(f"not a Unix timestamp: {value!r}") from error


UnixTime = Annotated[datetime, BeforeValidator(_from_unix)]


class Block(Wire):
    type: str
    id: str | None = None
    name: str | None = None
    input: dict[str, object] | None = None
    tool_use_id: str | None = None
    is_error: bool | None = None


class Message(Wire):
    content: list[Block] | str = ""


class MessageLine(Wire):
    """An `assistant` line (with the `tool_use` blocks) or a `user` line (with the `tool_result`
    blocks)."""

    message: Message | None = None


class Window(Wire):
    utilization: float | None = None
    resets_at: UnixTime | None = Field(None, alias="resetsAt")


class RateLimitInfo(Wire):
    status: str | None = None
    rate_limit_type: str | None = Field(None, alias="rateLimitType")
    resets_at: UnixTime | None = Field(None, alias="resetsAt")
    unified_windows: dict[str, Window] | None = Field(None, alias="unifiedWindows")


class RateLimitLine(Wire):
    rate_limit_info: RateLimitInfo | None = None


class TokenUsage(Wire):
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None


class ResultLine(Wire):
    result: str | None = None
    # Not typed further: a result that fails to validate would lose the figures of the session.
    api_error: object = None
    num_turns: int | None = None
    duration_api_ms: float | None = None
    total_cost_usd: float | None = None
    usage: TokenUsage | None = None


LINE_MODELS: dict[str, type[Wire]] = {
    "assistant": MessageLine,
    "user": MessageLine,
    "rate_limit_event": RateLimitLine,
    "result": ResultLine,
}
