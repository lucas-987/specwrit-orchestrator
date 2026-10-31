import json
import re
from datetime import UTC, datetime

import pytest

from orchestrator.core.model.output import UsageLimitNotice
from orchestrator.parsers.claude_stream_json import parse_claude_stream_json
from support.fixture_scan import CLEAN, findings
from support.recordings import BUILD_PATTERNS, NAMES, as_golden, golden, recording

RECORDED_VERSION = "2.1.292"
SITE_PLACEHOLDER = {"example.atlassian.net"}
PRIVATE_PATH = re.compile(r"/media/|/Users/|/Volumes/|/root/|/home/(?!user\b)")
# The shape of the private configuration of the workspace the sessions ran in, and of the
# attribution rules: a recording holds none, whatever the text around it.
PRIVATE_SHAPE = re.compile(
    r"workspace\.yml|private_terms|private term|\bpattern:|boundary\.|personal[:@]|"
    r"Co-Authored|Generated with",
    re.IGNORECASE,
)


@pytest.mark.parametrize("name", NAMES)
def test_the_parser_reads_every_field_of_a_recorded_session_as_the_golden_file_holds_it(
    name: str,
) -> None:
    parsed = parse_claude_stream_json(recording(name), BUILD_PATTERNS)

    assert as_golden(parsed) == golden(name)


def test_the_last_result_line_of_a_session_with_background_agents_is_the_one_read() -> None:
    lines = recording("background-agents")
    first = next(index for index, line in enumerate(lines) if '"type":"result"' in line)

    first_read = parse_claude_stream_json(lines[: first + 1], BUILD_PATTERNS)
    parsed = parse_claude_stream_json(lines, BUILD_PATTERNS)

    assert sum('"type":"result"' in line for line in lines) == 2
    assert first_read.final_message == "You've hit your session limit \u00b7 resets 5:40pm (UTC)"
    assert first_read.usage.turns == 1
    assert parsed.final_message == (
        "DONE: EXAMPLE-60 In Review\n\n`GET /v1/projects` est livr\u00e9, pouss\u00e9 sur "
        "`milestone-m3` et comment\u00e9 sur EXAMPLE-60 (commentaire 10113). Le ticket n'a pas "
        "\u00e9t\u00e9 d\u00e9plac\u00e9: c'est \u00e0 l'appelant de le passer `In Review`.\n\n"
        "**Commits** (trailers `Milestone: M3` et `Ticket: EXAMPLE-60` sur chacun)\n"
        "- `specwrit-orchestrator`: `228c27a..53c718c`, 2 commits (`01d711f` l'endpoint et ses "
        "tests, `53c718c` le refactor de la revue et [truncated]"
    )
    assert parsed.usage.turns == 49
    assert parsed.usage_limit is None


def test_a_killed_session_is_partial_with_its_builds_and_tool_calls() -> None:
    parsed = parse_claude_stream_json(recording("killed"), BUILD_PATTERNS)

    assert parsed.partial is True
    assert parsed.final_message is None
    assert parsed.usage.turns is None
    assert parsed.api_time_s is None
    assert parsed.builds is not None
    assert [(build.duration_s, build.succeeded) for build in parsed.builds] == [
        (0.015, True),
        (0.025, True),
        (0.021, True),
        (86.735, True),
        (0.034, True),
        (0.049, False),
        (0.145, True),
        (0.016, True),
        (0.132, True),
        (0.038, True),
        (0.297, True),
        # The last build was still running when the session was killed.
        (None, None),
    ]
    assert parsed.tool_calls == {
        "Skill": 4,
        "ToolSearch": 1,
        "Bash": 35,
        "mcp__atlassian__getJiraIssue": 1,
        "mcp__atlassian__listJiraIssueComments": 1,
        "Agent": 3,
        "Read": 3,
    }


def test_a_usage_limit_session_gives_the_reset_time_it_holds() -> None:
    parsed = parse_claude_stream_json(recording("usage-limit"), BUILD_PATTERNS)

    # The event and the `result` line come from two sessions on purpose (see the fixtures'
    # README): the reset time is the event's, not the one in the `result` text.
    # 1792099200 is the `resetsAt` of the rejected rate-limit event.
    assert parsed.usage_limit == UsageLimitNotice(
        message="rate limit rejected: five_hour",
        reset_at=datetime(2026, 10, 15, 21, 20, tzinfo=UTC),
    )
    assert parsed.partial is False


@pytest.mark.parametrize("name", NAMES)
def test_a_recording_holds_no_secret_and_no_private_value(name: str) -> None:
    text = "\n".join(recording(name))

    assert findings(text, None, SITE_PLACEHOLDER) == CLEAN
    assert PRIVATE_PATH.findall(text) == []
    assert PRIVATE_SHAPE.findall(text) == []


@pytest.mark.parametrize("name", NAMES)
def test_a_recording_is_a_stamped_json_line_per_line(name: str) -> None:
    lines = recording(name)

    parsed = parse_claude_stream_json(lines, BUILD_PATTERNS)

    assert parsed.skipped_lines == 0
    assert all(isinstance(json.loads(line.partition(" ")[2]), dict) for line in lines)


def test_the_recordings_with_a_session_start_come_from_the_recorded_agent_version() -> None:
    versions = {
        name: {
            json.loads(line.partition(" ")[2]).get("claude_code_version")
            for line in recording(name)
            if '"subtype":"init"' in line
        }
        for name in NAMES
    }

    assert versions == {
        "delivered": {RECORDED_VERSION},
        "resumed": set(),
        "killed": {RECORDED_VERSION},
        "usage-limit": {RECORDED_VERSION},
        "background-agents": {RECORDED_VERSION},
    }
