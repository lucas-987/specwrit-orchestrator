"""The output of the Claude Code CLI run with `--output-format stream-json --verbose`, turned
into the core's `ParsedOutput`."""

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from pydantic import ValidationError

from orchestrator.core.model.output import (
    ParsedBuild,
    ParsedOutput,
    Usage,
    UsageLimitNotice,
    UsageWindow,
)
from orchestrator.parsers.claude_lines import (
    LINE_MODELS,
    Block,
    Message,
    MessageLine,
    RateLimitInfo,
    RateLimitLine,
    ResultLine,
    TokenUsage,
)
from orchestrator.parsers.timestamps import split_timestamp

USAGE_LIMIT_ERROR = "usage_limit_reached"
BUILD_TOOL = "Bash"
MS = 1000


class _Unreadable(Exception):
    """A line that is not a line of the output: it is counted, not read."""


def parse_claude_stream_json(
    lines: Iterable[str], build_patterns: Sequence[re.Pattern[str]]
) -> ParsedOutput:
    """`lines` carry their container timestamp. Never raises on what a session printed: a line
    that is not JSON or does not validate is counted in `skipped_lines`."""
    session = _Session(build_patterns)
    skipped = 0
    for line in lines:
        try:
            read = _read(line)
        except _Unreadable:
            skipped += 1
            continue
        if read is not None:
            session.take(*read)
    return replace(session.output(), skipped_lines=skipped)


def _read(line: str) -> tuple[datetime, object] | None:
    """The time and model of a line of a known type, None for a line of another type. Raises
    `_Unreadable` for a line that is not JSON, not an object, or does not validate."""
    split = split_timestamp(line)
    if split is None:
        raise _Unreadable from None
    at, content = split
    try:
        body = json.loads(content)
    except (ValueError, RecursionError):
        raise _Unreadable from None
    if not isinstance(body, dict):
        raise _Unreadable from None
    kind = body.get("type")
    model = LINE_MODELS.get(kind) if isinstance(kind, str) else None
    if model is None:
        return None
    try:
        return at, model.model_validate(body)
    except ValidationError:
        raise _Unreadable from None


@dataclass
class _Session:
    patterns: Sequence[re.Pattern[str]]
    tool_calls: dict[str, int] = field(default_factory=dict)
    builds: list[ParsedBuild] = field(default_factory=list)
    running_builds: dict[str, int] = field(default_factory=dict)
    windows: dict[str, UsageWindow] = field(default_factory=dict)
    rejected: RateLimitInfo | None = None
    last_result: ResultLine | None = None

    def take(self, at: datetime, line: object) -> None:
        match line:
            case MessageLine(message=Message(content=list() as blocks)):
                for block in blocks:
                    self._block(at, block)
            case RateLimitLine(rate_limit_info=info) if info is not None:
                self._rate_limit(info)
            case ResultLine():
                self.last_result = line

    def _block(self, at: datetime, block: Block) -> None:
        if block.type == "tool_use" and block.name is not None:
            self.tool_calls[block.name] = self.tool_calls.get(block.name, 0) + 1
            command = (block.input or {}).get("command")
            if (
                block.name == BUILD_TOOL
                and block.id is not None
                and isinstance(command, str)
                and any(pattern.search(command) for pattern in self.patterns)
            ):
                self.running_builds[block.id] = len(self.builds)
                self.builds.append(ParsedBuild(command=command, started_at=at))
        elif block.type == "tool_result" and block.tool_use_id in self.running_builds:
            index = self.running_builds.pop(block.tool_use_id)
            started = self.builds[index]
            self.builds[index] = replace(
                started,
                duration_s=(at - started.started_at).total_seconds(),
                succeeded=block.is_error is not True,
            )

    def _rate_limit(self, info: RateLimitInfo) -> None:
        if info.status == "rejected":
            self.rejected = info
        for name, window in (info.unified_windows or {}).items():
            if window.utilization is not None and window.resets_at is not None:
                self.windows[name] = UsageWindow(
                    utilization=window.utilization, resets_at=window.resets_at
                )

    def output(self) -> ParsedOutput:
        common = ParsedOutput(
            tool_calls=self.tool_calls,
            builds=tuple(self.builds),
            usage_windows=self.windows,
            usage_limit=_rejected_limit(self.rejected),
        )
        if self.last_result is None:
            return replace(common, partial=True)
        last = self.last_result
        tokens = last.usage or TokenUsage()
        return replace(
            common,
            final_message=last.result,
            usage=Usage(
                input_tokens=tokens.input_tokens,
                output_tokens=tokens.output_tokens,
                cache_read_tokens=tokens.cache_read_input_tokens,
                cache_creation_tokens=tokens.cache_creation_input_tokens,
                turns=last.num_turns,
                cost=last.total_cost_usd,
            ),
            api_time_s=None if last.duration_api_ms is None else last.duration_api_ms / MS,
            usage_limit=common.usage_limit or _result_limit(last),
        )


def _rejected_limit(rejected: RateLimitInfo | None) -> UsageLimitNotice | None:
    if rejected is None:
        return None
    message = "rate limit rejected"
    if rejected.rate_limit_type is not None:
        message = f"{message}: {rejected.rate_limit_type}"
    return UsageLimitNotice(message=message, reset_at=rejected.resets_at)


def _result_limit(last: ResultLine) -> UsageLimitNotice | None:
    if last.api_error != USAGE_LIMIT_ERROR:
        return None
    return UsageLimitNotice(message=last.result or USAGE_LIMIT_ERROR)
