from datetime import UTC, datetime

import pytest

from orchestrator.core.model.output import ParsedBuild, ParsedOutput, Usage, UsageLimitNotice
from orchestrator.parsers import InvalidPattern, ParserSettings, UnknownOutputFormat, parser_for
from support.stream_lines import result, stamped, tool_call

SETTINGS = ParserSettings(build_patterns=(r"make",), usage_limit_patterns=(r"limit",))


def test_claude_stream_json_selects_the_stream_parser_with_the_build_patterns() -> None:
    parse = parser_for("claude-stream-json", SETTINGS)

    parsed = parse([tool_call("t1", "Bash", "make all"), result(num_turns=2)])

    assert parsed == ParsedOutput(
        final_message="DONE: ALPHA-10 In Review",
        usage=Usage(turns=2),
        tool_calls={"Bash": 1},
        builds=(
            ParsedBuild(
                command="make all",
                started_at=datetime(2026, 10, 27, 10, 0, 0, tzinfo=UTC),
            ),
        ),
    )


def test_plain_selects_the_plain_parser_with_the_usage_limit_patterns() -> None:
    parse = parser_for("plain", SETTINGS)

    assert parse([stamped("the limit is here")]) == ParsedOutput(
        usage_limit=UsageLimitNotice(message="the limit is here"), builds=None
    )


@pytest.mark.parametrize("name", ["xml", "", "Plain", "codex-json"])
def test_an_unknown_output_format_is_refused(name: str) -> None:
    with pytest.raises(UnknownOutputFormat) as refused:
        parser_for(name, SETTINGS)

    assert str(refused.value) == (
        f'unknown output_format "{name}": expected "claude-stream-json" or "plain"'
    )


@pytest.mark.parametrize("output_format", ["claude-stream-json", "plain"])
@pytest.mark.parametrize(
    ("settings", "message"),
    [
        pytest.param(
            ParserSettings(build_patterns=("make", "(open")),
            'metrics.build_patterns: invalid regular expression "(open": '
            "missing ), unterminated subpattern",
            id="build-pattern",
        ),
        pytest.param(
            ParserSettings(usage_limit_patterns=("limit", "[a")),
            'usage_limit.extra_patterns: invalid regular expression "[a": '
            "unterminated character set",
            id="usage-limit-pattern",
        ),
    ],
)
def test_an_invalid_pattern_is_refused_when_the_parser_is_built(
    output_format: str, settings: ParserSettings, message: str
) -> None:
    with pytest.raises(InvalidPattern) as refused:
        parser_for(output_format, settings)

    assert str(refused.value) == message
