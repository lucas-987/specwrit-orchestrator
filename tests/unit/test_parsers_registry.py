import pytest

from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice
from orchestrator.parsers import ParserSettings, UnknownOutputFormat, parser_for
from support.stream_lines import result, stamped, tool_call

SETTINGS = ParserSettings(build_patterns=(r"make",), usage_limit_patterns=(r"limit",))


def test_claude_stream_json_selects_the_stream_parser_with_the_build_patterns() -> None:
    parse = parser_for("claude-stream-json", SETTINGS)

    parsed = parse([tool_call("t1", "Bash", "make all"), result(num_turns=2)])

    assert (parsed.usage.turns, [build.command for build in parsed.builds]) == (2, ["make all"])


def test_plain_selects_the_plain_parser_with_the_usage_limit_patterns() -> None:
    parse = parser_for("plain", SETTINGS)

    assert parse([stamped("the limit is here")]) == ParsedOutput(
        usage_limit=UsageLimitNotice(message="the limit is here")
    )


@pytest.mark.parametrize("name", ["xml", "", "Plain", "codex-json"])
def test_an_unknown_output_format_is_refused(name: str) -> None:
    with pytest.raises(UnknownOutputFormat) as refused:
        parser_for(name, SETTINGS)

    assert str(refused.value) == (
        f'unknown output_format "{name}": expected "claude-stream-json" or "plain"'
    )
