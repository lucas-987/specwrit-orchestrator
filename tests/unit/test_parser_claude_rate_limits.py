from datetime import UTC, datetime

import pytest

from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice, UsageWindow
from orchestrator.parsers.claude_stream_json import parse_claude_stream_json
from support.stream_lines import rate_limit, result

RESET = 1792000000
RESET_AT = datetime(2026, 10, 14, 17, 46, 40, tzinfo=UTC)
LATER = 1792500000
LATER_AT = datetime(2026, 10, 20, 12, 40, 0, tzinfo=UTC)


def test_a_rejected_event_is_a_usage_limit_until_its_reset_time() -> None:
    parsed = parse_claude_stream_json([rate_limit("rejected", RESET, limit_type="five_hour")], ())

    assert parsed == ParsedOutput(
        usage_limit=UsageLimitNotice(message="rate limit rejected: five_hour", reset_at=RESET_AT),
        partial=True,
    )


def test_a_rejected_event_without_a_type_has_a_plain_message() -> None:
    parsed = parse_claude_stream_json([rate_limit("rejected", RESET)], ())

    assert parsed == ParsedOutput(
        usage_limit=UsageLimitNotice(message="rate limit rejected", reset_at=RESET_AT),
        partial=True,
    )


def test_a_rejected_event_without_reset_time_is_a_limit_without_reset_time() -> None:
    parsed = parse_claude_stream_json([rate_limit("rejected")], ())

    assert parsed == ParsedOutput(
        usage_limit=UsageLimitNotice(message="rate limit rejected"), partial=True
    )


def test_a_later_allowed_event_does_not_cancel_a_rejected_one() -> None:
    lines = [rate_limit("rejected", RESET), rate_limit("allowed", LATER)]

    parsed = parse_claude_stream_json(lines, ())

    assert parsed == ParsedOutput(
        usage_limit=UsageLimitNotice(message="rate limit rejected", reset_at=RESET_AT),
        partial=True,
    )


def test_the_last_rejected_event_gives_the_reset_time() -> None:
    lines = [rate_limit("rejected", RESET), rate_limit("rejected", LATER)]

    parsed = parse_claude_stream_json(lines, ())

    assert parsed == ParsedOutput(
        usage_limit=UsageLimitNotice(message="rate limit rejected", reset_at=LATER_AT),
        partial=True,
    )


def test_a_rejected_event_gives_the_reset_time_of_a_last_result_reporting_the_limit() -> None:
    lines = [
        rate_limit("rejected", RESET, limit_type="five_hour"),
        result(result="You've hit your session limit", api_error="usage_limit_reached"),
    ]

    parsed = parse_claude_stream_json(lines, ())

    assert parsed == ParsedOutput(
        final_message="You've hit your session limit",
        usage_limit=UsageLimitNotice(message="rate limit rejected: five_hour", reset_at=RESET_AT),
    )


@pytest.mark.parametrize("status", ["allowed", "allowed_warning", "something_new"])
def test_an_event_that_is_not_rejected_is_no_usage_limit(status: str) -> None:
    parsed = parse_claude_stream_json([rate_limit(status, RESET)], ())

    assert parsed == ParsedOutput(partial=True)


def test_an_allowed_warning_records_the_utilization_of_its_window_and_no_limit() -> None:
    windows = {"seven_day": {"utilization": 0.8, "resetsAt": RESET}}

    parsed = parse_claude_stream_json([rate_limit("allowed_warning", windows=windows)], ())

    assert parsed == ParsedOutput(
        usage_windows={"seven_day": UsageWindow(utilization=0.8, resets_at=RESET_AT)},
        partial=True,
    )


def test_two_events_for_one_window_keep_the_last() -> None:
    lines = [
        rate_limit("allowed", windows={"five_hour": {"utilization": 0.2, "resetsAt": RESET}}),
        rate_limit("allowed", windows={"five_hour": {"utilization": 0.5, "resetsAt": LATER}}),
    ]

    parsed = parse_claude_stream_json(lines, ())

    assert parsed == ParsedOutput(
        usage_windows={"five_hour": UsageWindow(utilization=0.5, resets_at=LATER_AT)},
        partial=True,
    )


def test_an_event_keeps_the_windows_it_does_not_mention() -> None:
    lines = [
        rate_limit("allowed", windows={"five_hour": {"utilization": 0.2, "resetsAt": RESET}}),
        rate_limit("allowed", windows={"seven_day": {"utilization": 0.9, "resetsAt": LATER}}),
    ]

    parsed = parse_claude_stream_json(lines, ())

    assert parsed == ParsedOutput(
        usage_windows={
            "five_hour": UsageWindow(utilization=0.2, resets_at=RESET_AT),
            "seven_day": UsageWindow(utilization=0.9, resets_at=LATER_AT),
        },
        partial=True,
    )


@pytest.mark.parametrize(
    "window",
    [
        pytest.param({"resetsAt": RESET}, id="no-utilization"),
        pytest.param({"utilization": 0.4}, id="no-reset-time"),
        pytest.param({}, id="empty"),
    ],
)
def test_a_window_with_a_missing_figure_is_not_recorded(window: dict[str, float]) -> None:
    parsed = parse_claude_stream_json([rate_limit("allowed", windows={"five_hour": window})], ())

    assert parsed == ParsedOutput(partial=True)


@pytest.mark.parametrize(
    "bad_reset",
    [1e30, -1e30, float("nan"), float("inf"), "soon", True],
    ids=["too-large", "too-small", "nan", "infinite", "text", "boolean"],
)
def test_a_reset_time_that_is_not_a_timestamp_skips_the_line(bad_reset: object) -> None:
    line = rate_limit("rejected", bad_reset)

    parsed = parse_claude_stream_json([line], ())

    assert parsed == ParsedOutput(partial=True, skipped_lines=1)
