import re

from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice
from orchestrator.parsers.plain import parse_plain
from support.stream_lines import stamped

LIMIT = re.compile(r"usage limit .* reached")


def test_a_line_matching_an_extra_pattern_is_a_usage_limit_without_reset_time() -> None:
    lines = [stamped("working"), stamped("Claude usage limit of the plan reached, retry later")]

    assert parse_plain(lines, [LIMIT]) == ParsedOutput(
        usage_limit=UsageLimitNotice(message="Claude usage limit of the plan reached, retry later"),
        builds=None,
    )


def test_the_first_matching_line_gives_the_notice() -> None:
    lines = [stamped("usage limit one reached"), stamped("usage limit two reached")]

    assert parse_plain(lines, [LIMIT]).usage_limit == UsageLimitNotice(
        message="usage limit one reached"
    )


def test_with_two_patterns_a_line_needs_to_match_one() -> None:
    lines = [stamped("quota exhausted")]

    parsed = parse_plain(lines, [LIMIT, re.compile(r"quota \w+")])

    assert parsed.usage_limit == UsageLimitNotice(message="quota exhausted")


def test_a_pattern_is_matched_against_the_content_without_the_timestamp() -> None:
    parsed = parse_plain([stamped("usage limit reached")], [re.compile(r"^usage limit")])

    assert parsed.usage_limit == UsageLimitNotice(message="usage limit reached")


def test_a_line_without_a_timestamp_is_matched_whole() -> None:
    parsed = parse_plain(["usage limit reached"], [re.compile(r"^usage limit")])

    assert parsed.usage_limit == UsageLimitNotice(message="usage limit reached")


def test_no_matching_line_gives_no_usage_limit() -> None:
    assert parse_plain([stamped("all good")], [LIMIT]) == ParsedOutput(builds=None)


def test_no_pattern_configured_gives_no_usage_limit() -> None:
    assert parse_plain([stamped("usage limit reached")], []) == ParsedOutput(builds=None)


def test_a_plain_output_reports_no_usage_tools_or_builds_and_is_never_partial() -> None:
    lines = [stamped('{"type": "result", "total_cost_usd": 3, "num_turns": 4}'), stamped("x")]

    assert parse_plain(lines, [LIMIT]) == ParsedOutput(
        final_message=None, partial=False, skipped_lines=0, builds=None
    )
