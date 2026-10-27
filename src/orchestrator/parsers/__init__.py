"""One parser per `output_format`: the captured lines of a session, each with its container
timestamp, to the core's `ParsedOutput`."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from orchestrator.core.model.output import ParsedOutput
from orchestrator.parsers.claude_stream_json import parse_claude_stream_json
from orchestrator.parsers.plain import parse_plain

type Parser = Callable[[Sequence[str]], ParsedOutput]


class UnknownOutputFormat(ValueError):
    pass


@dataclass(frozen=True, kw_only=True)
class ParserSettings:
    """What the configuration gives the parsers: `metrics.build_patterns` and
    `usage_limit.extra_patterns`, regular expressions."""

    build_patterns: Sequence[str] = ()
    usage_limit_patterns: Sequence[str] = ()


def parser_for(output_format: str, settings: ParserSettings) -> Parser:
    match output_format:
        case "claude-stream-json":
            return lambda lines: parse_claude_stream_json(lines, settings.build_patterns)
        case "plain":
            return lambda lines: parse_plain(lines, settings.usage_limit_patterns)
        case _:
            raise UnknownOutputFormat(
                f'unknown output_format "{output_format}": expected "claude-stream-json" or "plain"'
            )
