"""One parser per `output_format`: the captured lines of a session, each with its container
timestamp, to the core's `ParsedOutput`."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from orchestrator.core.model.output import ParsedOutput
from orchestrator.parsers.claude_stream_json import parse_claude_stream_json
from orchestrator.parsers.plain import parse_plain

type Parser = Callable[[Sequence[str]], ParsedOutput]


class UnknownOutputFormat(ValueError):
    pass


class InvalidPattern(ValueError):
    pass


@dataclass(frozen=True, kw_only=True)
class ParserSettings:
    """What the configuration gives the parsers: `metrics.build_patterns` and
    `usage_limit.extra_patterns`, regular expressions."""

    build_patterns: Sequence[str] = ()
    usage_limit_patterns: Sequence[str] = ()


def _compile(setting: str, patterns: Sequence[str]) -> list[re.Pattern[str]]:
    compiled = []
    for pattern in patterns:
        try:
            compiled.append(re.compile(pattern))
        except re.error as error:
            raise InvalidPattern(
                f'{setting}: invalid regular expression "{pattern}": {error.msg}'
            ) from error
    return compiled


def parser_for(output_format: str, settings: ParserSettings) -> Parser:
    """The patterns are compiled here, once: an invalid one fails at setup, so the parsers,
    which run on what a session printed, never raise."""
    build_patterns = _compile("metrics.build_patterns", settings.build_patterns)
    usage_limit_patterns = _compile("usage_limit.extra_patterns", settings.usage_limit_patterns)
    match output_format:
        case "claude-stream-json":
            return lambda lines: parse_claude_stream_json(lines, build_patterns)
        case "plain":
            return lambda lines: parse_plain(lines, usage_limit_patterns)
        case _:
            raise UnknownOutputFormat(
                f'unknown output_format "{output_format}": expected "claude-stream-json" or "plain"'
            )
