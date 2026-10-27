import re
from datetime import UTC, datetime
from typing import Any

import pytest

from orchestrator.core.model.output import ParsedBuild, ParsedOutput
from orchestrator.parsers.claude_stream_json import parse_claude_stream_json
from support.stream_lines import line, tool_call, tool_result

MAVEN = re.compile(r"\./mvnw\b.*\bverify\b")
STARTED = datetime(2026, 10, 27, 10, 0, 0, tzinfo=UTC)


@pytest.mark.scenario("M3-S27")
def test_a_build_duration_and_result_are_measured_from_the_agents_tool_calls() -> None:
    """A build's duration and result are measured from the agent's tool calls"""
    lines = [
        tool_call("t1", "Bash", "./mvnw -B verify", at="10:00:00"),
        tool_result("t1", is_error=False, at="10:12:30"),
    ]

    parsed = parse_claude_stream_json(lines, [MAVEN])

    assert parsed.builds == (
        ParsedBuild(
            command="./mvnw -B verify", started_at=STARTED, duration_s=750.0, succeeded=True
        ),
    )


def test_a_build_whose_result_is_an_error_failed() -> None:
    lines = [
        tool_call("t1", "Bash", "./mvnw -B verify", at="10:00:00"),
        tool_result("t1", is_error=True, at="10:01:30"),
    ]

    parsed = parse_claude_stream_json(lines, [MAVEN])

    assert parsed.builds == (
        ParsedBuild(
            command="./mvnw -B verify", started_at=STARTED, duration_s=90.0, succeeded=False
        ),
    )


def test_a_result_without_an_error_flag_is_a_success() -> None:
    lines = [tool_call("t1", "Bash", "./mvnw verify"), tool_result("t1", at="10:00:05")]

    parsed = parse_claude_stream_json(lines, [MAVEN])

    assert parsed.builds == (
        ParsedBuild(command="./mvnw verify", started_at=STARTED, duration_s=5.0, succeeded=True),
    )


def test_a_build_without_result_has_no_duration_and_no_result() -> None:
    parsed = parse_claude_stream_json([tool_call("t1", "Bash", "./mvnw -B verify")], [MAVEN])

    assert parsed.builds == (ParsedBuild(command="./mvnw -B verify", started_at=STARTED),)


def test_a_command_matching_in_its_middle_is_a_build() -> None:
    parsed = parse_claude_stream_json(
        [tool_call("t1", "Bash", "cd app && ./mvnw verify -q")], [MAVEN]
    )

    assert parsed.builds == (ParsedBuild(command="cd app && ./mvnw verify -q", started_at=STARTED),)


def test_a_bash_call_matching_no_pattern_is_not_a_build() -> None:
    parsed = parse_claude_stream_json([tool_call("t1", "Bash", "ls -la")], [MAVEN])

    assert parsed == ParsedOutput(tool_calls={"Bash": 1}, partial=True)


def test_a_matching_command_in_another_tool_is_not_a_build() -> None:
    parsed = parse_claude_stream_json([tool_call("t1", "Task", "./mvnw -B verify")], [MAVEN])

    assert parsed == ParsedOutput(tool_calls={"Task": 1}, partial=True)


def test_a_bash_call_without_a_command_is_not_a_build() -> None:
    parsed = parse_claude_stream_json([tool_call("t1", "Bash")], [MAVEN])

    assert parsed.builds == ()


def test_a_command_that_is_not_text_is_not_a_build() -> None:
    call = line(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": 12}}
                ]
            },
        }
    )

    parsed = parse_claude_stream_json([call], [MAVEN])

    assert (parsed.builds, parsed.skipped_lines) == ((), 0)


def test_no_pattern_means_no_build() -> None:
    parsed = parse_claude_stream_json([tool_call("t1", "Bash", "./mvnw -B verify")], [])

    assert parsed.builds == ()


def test_with_two_patterns_the_command_needs_to_match_one() -> None:
    lines = [
        tool_call("t1", "Bash", "npm run build", at="10:00:00"),
        tool_call("t2", "Bash", "./mvnw -B verify", at="10:00:10"),
    ]

    parsed = parse_claude_stream_json(lines, [re.compile(r"^make\b"), MAVEN])

    assert parsed.builds == (
        ParsedBuild(
            command="./mvnw -B verify", started_at=datetime(2026, 10, 27, 10, 0, 10, tzinfo=UTC)
        ),
    )


def test_builds_are_listed_in_the_order_of_their_calls_whatever_the_order_of_results() -> None:
    lines = [
        tool_call("t1", "Bash", "./mvnw verify -pl a", at="10:00:00"),
        tool_call("t2", "Bash", "./mvnw verify -pl b", at="10:00:10"),
        tool_result("t2", at="10:00:40"),
        tool_result("t1", is_error=True, at="10:01:00"),
    ]

    parsed = parse_claude_stream_json(lines, [MAVEN])

    assert parsed.builds == (
        ParsedBuild(
            command="./mvnw verify -pl a", started_at=STARTED, duration_s=60.0, succeeded=False
        ),
        ParsedBuild(
            command="./mvnw verify -pl b",
            started_at=datetime(2026, 10, 27, 10, 0, 10, tzinfo=UTC),
            duration_s=30.0,
            succeeded=True,
        ),
    )


def test_only_the_first_result_of_a_call_ends_it() -> None:
    lines = [
        tool_call("t1", "Bash", "./mvnw verify", at="10:00:00"),
        tool_result("t1", at="10:00:20"),
        tool_result("t1", is_error=True, at="10:05:00"),
    ]

    parsed = parse_claude_stream_json(lines, [MAVEN])

    assert parsed.builds == (
        ParsedBuild(command="./mvnw verify", started_at=STARTED, duration_s=20.0, succeeded=True),
    )


def test_a_result_matching_no_call_is_ignored() -> None:
    lines = [tool_call("t1", "Bash", "./mvnw verify"), tool_result("t9", is_error=True)]

    parsed = parse_claude_stream_json(lines, [MAVEN])

    assert parsed == ParsedOutput(
        tool_calls={"Bash": 1},
        builds=(ParsedBuild(command="./mvnw verify", started_at=STARTED),),
        partial=True,
    )


def test_a_result_arriving_before_its_call_is_ignored_and_does_not_end_the_call() -> None:
    lines = [
        tool_result("t1", is_error=True, at="10:00:00"),
        tool_call("t1", "Bash", "./mvnw verify", at="10:00:10"),
    ]

    parsed = parse_claude_stream_json(lines, [MAVEN])

    assert parsed == ParsedOutput(
        tool_calls={"Bash": 1},
        builds=(
            ParsedBuild(
                command="./mvnw verify", started_at=datetime(2026, 10, 27, 10, 0, 10, tzinfo=UTC)
            ),
        ),
        partial=True,
    )


def test_the_tool_calls_are_counted_per_tool_name() -> None:
    lines = [
        tool_call("t1", "Bash", "ls"),
        tool_call("t2", "Read"),
        tool_call("t3", "Bash", "pwd"),
        tool_call("t4", "Bash", "date"),
        tool_call("t5", "Edit"),
    ]

    assert parse_claude_stream_json(lines, []).tool_calls == {"Bash": 3, "Read": 1, "Edit": 1}


def test_every_tool_call_of_one_message_is_counted_and_other_blocks_are_not() -> None:
    blocks: list[dict[str, Any]] = [
        {"type": "text", "text": "Running the checks"},
        {"type": "tool_use", "id": "t1", "name": "Read", "input": {}},
        {"type": "tool_use", "id": "t2", "name": "Read", "input": {}},
        {"type": "thinking", "thinking": "..."},
    ]

    parsed = parse_claude_stream_json(
        [line({"type": "assistant", "message": {"content": blocks}})], []
    )

    assert parsed.tool_calls == {"Read": 2}


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"type": "assistant", "message": {"content": "plain text"}}, id="assistant"),
        pytest.param({"type": "user", "message": {"content": "a prompt"}}, id="user"),
        pytest.param({"type": "assistant"}, id="assistant-without-message"),
        pytest.param({"type": "user", "message": {}}, id="user-without-content"),
    ],
)
def test_a_message_without_blocks_has_no_tool_call(body: dict[str, Any]) -> None:
    parsed = parse_claude_stream_json([line(body)], [])

    assert parsed == ParsedOutput(partial=True)


def test_a_tool_call_without_a_name_is_not_counted() -> None:
    body = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1"}]}}

    assert parse_claude_stream_json([line(body)], []).tool_calls == {}
