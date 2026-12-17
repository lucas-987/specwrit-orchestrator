import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from orchestrator.core.model.output import ParsedOutput, Usage
from orchestrator.parsers.claude_stream_json import parse_claude_stream_json
from support.stream_lines import line, result, stamped

DEEP = "[" * 100_000


@pytest.mark.parametrize(
    "unreadable",
    [
        pytest.param(stamped("starting the agent"), id="not-json"),
        pytest.param(stamped('{"type": "result", "num_turns": 4'), id="truncated-json"),
        pytest.param(stamped("[1, 2]"), id="json-array"),
        pytest.param(stamped('"result"'), id="json-string"),
        pytest.param(stamped("null"), id="json-null"),
        pytest.param(stamped(""), id="empty-content"),
        pytest.param(stamped(DEEP), id="nested-too-deeply"),
        pytest.param(line({"type": "result", "num_turns": "ten"}), id="result-turns-not-a-number"),
        pytest.param(line({"type": "result", "result": 5}), id="result-message-not-text"),
        pytest.param(line({"type": "result", "usage": [1]}), id="result-usage-not-an-object"),
        pytest.param(line({"type": "assistant", "message": 3}), id="assistant-message-not-object"),
        pytest.param(
            line({"type": "user", "message": {"content": [{"tool_use_id": "t1"}]}}),
            id="block-without-type",
        ),
        pytest.param(
            line({"type": "rate_limit_event", "rate_limit_info": 1}), id="rate-limit-info"
        ),
        pytest.param('{"type": "result"}', id="no-timestamp"),
        pytest.param("not-a-time {}", id="unreadable-timestamp"),
        pytest.param("2026-10-27T10:00:00 {}", id="timestamp-without-zone"),
        pytest.param("0001-01-01T00:00:00+23:00 {}", id="timestamp-out-of-range"),
    ],
)
def test_a_line_that_cannot_be_read_is_skipped_and_counted(unreadable: str) -> None:
    parsed = parse_claude_stream_json([unreadable, result(num_turns=3)], ())

    assert parsed == ParsedOutput(
        final_message="DONE: ALPHA-10 In Review", usage=Usage(turns=3), skipped_lines=1
    )


def test_every_unreadable_line_is_counted_once() -> None:
    lines = [stamped("noise"), stamped("[]"), result(), stamped("{")]

    assert parse_claude_stream_json(lines, ()).skipped_lines == 3


@pytest.mark.parametrize(
    "ignored",
    [
        pytest.param(line({"type": "system", "subtype": "init", "cwd": "/w"}), id="unknown-type"),
        pytest.param(line({"no_type": True}), id="no-type"),
        pytest.param(line({"type": 7}), id="type-not-text"),
        pytest.param(line({}), id="empty-object"),
    ],
)
def test_a_line_of_another_type_is_ignored_without_counting(ignored: str) -> None:
    parsed = parse_claude_stream_json([ignored, result(num_turns=3)], ())

    assert parsed == ParsedOutput(
        final_message="DONE: ALPHA-10 In Review", usage=Usage(turns=3), skipped_lines=0
    )


def test_unknown_fields_of_a_known_line_are_ignored_without_counting() -> None:
    lines = [
        result(
            num_turns=3,
            modelUsage={"claude": {"costUSD": 1}},
            a_new_field=[1, 2],
            usage={"output_tokens": 5, "service_tier": "standard"},
        )
    ]

    assert parse_claude_stream_json(lines, ()) == ParsedOutput(
        final_message="DONE: ALPHA-10 In Review", usage=Usage(output_tokens=5, turns=3)
    )


NOISE = st.text() | st.binary().map(lambda raw: raw.decode("latin-1"))
KEYS = st.sampled_from(
    [
        "type", "message", "content", "usage", "result", "rate_limit_info", "tool_use_id",
        "unifiedWindows", "resetsAt", "utilization", "status", "rateLimitType", "name", "id",
        "input", "command", "is_error", "api_error", "num_turns", "total_cost_usd",
    ]
)  # fmt: skip
LEAVES = (
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats()
    | st.text()
    | st.sampled_from(["tool_use", "tool_result", "rejected", "Bash", "usage_limit_reached"])
)
JSON_VALUES = st.recursive(
    LEAVES,
    lambda children: st.lists(children, max_size=3) | st.dictionaries(KEYS, children, max_size=4),
    max_leaves=12,
)
# Objects of a known line type, with the nested keys the parser reads.
KNOWN_LINES = st.builds(
    lambda kind, body: {**body, "type": kind},
    st.sampled_from(["assistant", "user", "rate_limit_event", "result"]),
    st.dictionaries(KEYS, JSON_VALUES, max_size=5),
)


@given(st.lists(NOISE, max_size=20))
def test_noise_without_a_result_gives_a_partial_parse_and_never_raises(
    contents: list[str],
) -> None:
    lines = [stamped(content) for content in contents] + contents

    parsed = parse_claude_stream_json(lines, ())

    assert parsed.partial is True
    assert 0 <= parsed.skipped_lines <= len(lines)


@given(st.lists(JSON_VALUES | KNOWN_LINES, max_size=10), st.integers(min_value=0, max_value=100))
def test_any_json_lines_and_truncations_never_raise(values: list[object], cut: int) -> None:
    complete = [stamped(json.dumps(value, allow_nan=True)) for value in values]
    lines = [*complete, *(text[:cut] for text in complete)]

    parsed = parse_claude_stream_json(lines, ())

    assert 0 <= parsed.skipped_lines <= len(lines)
