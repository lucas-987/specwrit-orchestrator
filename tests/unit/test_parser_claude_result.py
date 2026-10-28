import pytest

from orchestrator.core.model.output import ParsedOutput, Usage, UsageLimitNotice
from orchestrator.parsers.claude_stream_json import parse_claude_stream_json
from support.stream_lines import result, stamped


def test_a_single_result_gives_the_final_message_the_usage_and_the_api_time() -> None:
    lines = [
        result(
            result="DONE: ALPHA-10 In Review\nthe details",
            num_turns=7,
            duration_api_ms=12500,
            total_cost_usd=1.25,
            usage={
                "input_tokens": 100,
                "output_tokens": 200,
                "cache_read_input_tokens": 300,
                "cache_creation_input_tokens": 400,
            },
        )
    ]

    assert parse_claude_stream_json(lines, ()) == ParsedOutput(
        final_message="DONE: ALPHA-10 In Review\nthe details",
        usage=Usage(
            input_tokens=100,
            output_tokens=200,
            cache_read_tokens=300,
            cache_creation_tokens=400,
            turns=7,
            cost=1.25,
        ),
        api_time_s=12.5,
        partial=False,
    )


def test_a_result_without_figures_leaves_them_unknown_and_is_not_partial() -> None:
    parsed = parse_claude_stream_json([stamped('{"type": "result"}')], ())

    assert parsed == ParsedOutput(final_message=None, partial=False)


def test_a_result_with_some_usage_counts_leaves_the_others_unknown() -> None:
    parsed = parse_claude_stream_json([result(usage={"output_tokens": 5})], ())

    assert parsed == ParsedOutput(
        final_message="DONE: ALPHA-10 In Review", usage=Usage(output_tokens=5)
    )


@pytest.mark.scenario("M3-S26")
def test_a_session_with_background_agents_is_measured_from_its_last_result() -> None:
    """A session with background agents is measured from its last result"""
    lines = [
        result(at="10:00:10", result="DONE: first", num_turns=2, total_cost_usd=1.0),
        result(at="10:05:00", result="DONE: second", num_turns=6, total_cost_usd=3.1),
        result(at="10:09:00", result="DONE: ALPHA-10 In Review", num_turns=10, total_cost_usd=5.39),
    ]

    parsed = parse_claude_stream_json(lines, ())

    assert parsed == ParsedOutput(
        final_message="DONE: ALPHA-10 In Review", usage=Usage(turns=10, cost=5.39)
    )


def test_figures_missing_from_the_last_result_are_not_taken_from_an_earlier_one() -> None:
    lines = [result(num_turns=2, total_cost_usd=1.0, duration_api_ms=1000), result()]

    parsed = parse_claude_stream_json(lines, ())

    assert parsed == ParsedOutput(final_message="DONE: ALPHA-10 In Review")


def test_no_result_line_makes_the_output_partial_with_unknown_figures() -> None:
    parsed = parse_claude_stream_json([], ())

    assert parsed == ParsedOutput(partial=True)


def test_a_last_result_reporting_the_usage_limit_is_a_limit_without_reset_time() -> None:
    lines = [
        result(
            result="You've hit your session limit",
            is_error=True,
            api_error_status=429,
            api_error="usage_limit_reached",
        )
    ]

    parsed = parse_claude_stream_json(lines, ())

    assert parsed == ParsedOutput(
        final_message="You've hit your session limit",
        usage_limit=UsageLimitNotice(message="You've hit your session limit"),
    )


def test_the_usage_limit_notice_falls_back_on_the_error_name_without_a_final_message() -> None:
    lines = [stamped('{"type": "result", "api_error": "usage_limit_reached"}')]

    parsed = parse_claude_stream_json(lines, ())

    assert parsed == ParsedOutput(usage_limit=UsageLimitNotice(message="usage_limit_reached"))


def test_the_usage_limit_of_an_earlier_result_only_is_not_a_limit() -> None:
    lines = [result(api_error="usage_limit_reached"), result()]

    assert parse_claude_stream_json(lines, ()) == ParsedOutput(
        final_message="DONE: ALPHA-10 In Review"
    )


@pytest.mark.parametrize(
    "api_error",
    [
        pytest.param("overloaded_error", id="another-error"),
        pytest.param(None, id="no-error"),
        pytest.param({"type": "usage_limit_reached"}, id="structured-error"),
    ],
)
def test_a_last_result_with_another_api_error_is_not_a_usage_limit(api_error: object) -> None:
    parsed = parse_claude_stream_json([result(api_error=api_error)], ())

    assert parsed == ParsedOutput(final_message="DONE: ALPHA-10 In Review")
