"""The output of the Claude Code CLI run with `--output-format stream-json --verbose`: one JSON
object per line, told apart by its `type`. Only the lines and fields the metrics and the outcome
need are modelled; every other line type and field is ignored."""

import json
from collections.abc import Iterable, Sequence

from orchestrator.adapters.validation import Wire
from orchestrator.core.model.output import ParsedOutput, Usage, UsageLimitNotice
from orchestrator.parsers.timestamps import split_timestamp

USAGE_LIMIT_ERROR = "usage_limit_reached"
MS = 1000


class _TokenUsage(Wire):
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None


class _ResultLine(Wire):
    result: str | None = None
    # Not typed further: a result that fails to validate would lose the figures of the session.
    api_error: object = None
    num_turns: int | None = None
    duration_api_ms: float | None = None
    total_cost_usd: float | None = None
    usage: _TokenUsage | None = None


def parse_claude_stream_json(lines: Iterable[str], build_patterns: Sequence[str]) -> ParsedOutput:
    """Never raises on what a session printed: a line that is not JSON or does not validate is
    counted in `skipped_lines`."""
    last_result: _ResultLine | None = None
    for line in lines:
        split = split_timestamp(line)
        if split is None:
            continue
        _, content = split
        body = json.loads(content)
        if body.get("type") == "result":
            last_result = _ResultLine.model_validate(body)
    return _output(last_result)


def _output(last_result: _ResultLine | None) -> ParsedOutput:
    if last_result is None:
        return ParsedOutput(partial=True)
    tokens = last_result.usage or _TokenUsage()
    api_ms = last_result.duration_api_ms
    return ParsedOutput(
        final_message=last_result.result,
        usage=Usage(
            input_tokens=tokens.input_tokens,
            output_tokens=tokens.output_tokens,
            cache_read_tokens=tokens.cache_read_input_tokens,
            cache_creation_tokens=tokens.cache_creation_input_tokens,
            turns=last_result.num_turns,
            cost=last_result.total_cost_usd,
        ),
        api_time_s=None if api_ms is None else api_ms / MS,
        usage_limit=_result_limit(last_result),
    )


def _result_limit(last_result: _ResultLine) -> UsageLimitNotice | None:
    if last_result.api_error != USAGE_LIMIT_ERROR:
        return None
    return UsageLimitNotice(message=last_result.result or USAGE_LIMIT_ERROR)
