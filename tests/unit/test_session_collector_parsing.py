"""What the collector makes of the captured output: the parsed attempt, `parsed.json`, the metrics
stored with the orchestrator's own durations, and the `session.parsed` log line."""

import dataclasses
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from orchestrator.core.model.attempts import AttemptState, StopCause
from orchestrator.core.model.metrics import AttemptMetrics, AttemptWithMetrics, BuildRun
from orchestrator.core.model.output import ParsedOutput, Usage, UsageLimitNotice, UsageWindow
from orchestrator.core.model.values import Attempt
from orchestrator.core.ports.engine import ContainerRole, NoSuchContainer
from orchestrator.parsers import ParserSettings
from orchestrator.redaction import Redactor
from support.collecting import DIRECTORY, PLAIN, STREAM_JSON, Setup, a_session
from support.fakes import FakeEngine
from support.records import ALPHA, ALPHA_10, NOW, SESSION
from support.stream_lines import line, rate_limit, result, stamped, tool_call, tool_result

SECRET = "s3cret-token"
BUILDS = ParserSettings(build_patterns=(r"mvnw .*verify",))
EMPTY_PARSED: dict[str, Any] = {
    "final_message": None,
    "usage_limit": None,
    "usage": {
        "input_tokens": None,
        "output_tokens": None,
        "cache_read_tokens": None,
        "cache_creation_tokens": None,
        "turns": None,
        "cost": None,
    },
    "api_time_s": None,
    "tool_calls": {},
    "builds": None,
    "usage_windows": {},
    "partial": False,
    "skipped_lines": 0,
}
DAY = datetime(2026, 10, 27, tzinfo=UTC)


def at(time: str) -> datetime:
    return datetime.fromisoformat(f"2026-10-27T{time}+00:00")


def with_start_transitions(session: Setup) -> None:
    """Prepared for 12.5 s, then `running` since NOW (the helper recorded it)."""
    session.store.record_transition(
        SESSION, Attempt(1), AttemptState.PREPARING, NOW - timedelta(seconds=20), None
    )
    session.store.record_transition(
        SESSION, Attempt(1), AttemptState.STARTING, NOW - timedelta(seconds=7.5), None
    )


def metrics_of(session: Setup) -> AttemptMetrics:
    [found] = session.store.metrics_of_ticket(ALPHA_10)
    return found.metrics


def parsed_log(caplog: pytest.LogCaptureFixture) -> tuple[int, dict[str, Any]]:
    """The level and the fields of the one `session.parsed` line."""
    [found] = [r for r in caplog.records if r.getMessage() == "session.parsed"]
    keys = ("event", "project", "session", "attempt", "format", "partial", "skipped_lines")
    return found.levelno, {key: found.__dict__[key] for key in keys}


def parsed_line(
    level: int, output_format: str, *, partial: bool = False, skipped_lines: int = 0
) -> tuple[int, dict[str, Any]]:
    return level, {
        "event": "session.parsed",
        "project": "alpha",
        "session": "ALPHA-10",
        "attempt": "1",
        "format": output_format,
        "partial": partial,
        "skipped_lines": skipped_lines,
    }


async def test_the_final_message_and_figures_of_a_stream_json_output_are_on_the_attempt(
    tmp_path: Path,
) -> None:
    lines = [
        tool_call("t1", "Read"),
        result(
            result="DONE: ALPHA-10 In Review",
            total_cost_usd=5.39,
            num_turns=10,
            duration_api_ms=2500,
            usage={
                "input_tokens": 120,
                "output_tokens": 8,
                "cache_read_input_tokens": 5,
                "cache_creation_input_tokens": 6,
            },
        ),
    ]
    session = await a_session(tmp_path, FakeEngine(output=lines), profiles=STREAM_JSON)

    collected = await session.collect()

    expected = ParsedOutput(
        final_message="DONE: ALPHA-10 In Review",
        usage=Usage(
            input_tokens=120,
            output_tokens=8,
            cache_read_tokens=5,
            cache_creation_tokens=6,
            turns=10,
            cost=5.39,
        ),
        api_time_s=2.5,
        tool_calls={"Read": 1},
    )
    assert collected.output == expected
    assert session.store.attempts(ALPHA) == (collected,)


async def test_an_extra_pattern_recognises_a_usage_limit_in_a_plain_output(
    tmp_path: Path,
) -> None:
    lines = [stamped("working"), stamped("quota exhausted, try again later")]
    session = await a_session(
        tmp_path,
        FakeEngine(output=lines),
        parser_settings=ParserSettings(usage_limit_patterns=("quota exhausted",)),
    )

    collected = await session.collect()

    assert collected.output == ParsedOutput(
        usage_limit=UsageLimitNotice(message="quota exhausted, try again later"), builds=None
    )


async def test_a_profile_no_longer_configured_is_parsed_as_plain(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    session = await a_session(
        tmp_path,
        FakeEngine(output=[result(result="DONE: ALPHA-10 In Review")]),
        profiles={},
    )

    collected = await session.collect()

    assert collected.output == ParsedOutput(builds=None)
    assert parsed_log(caplog) == parsed_line(logging.INFO, "plain")


async def test_the_profile_of_the_attempt_chooses_the_format_among_the_configured_ones(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    other = {"review": dataclasses.replace(PLAIN["work"], output_format="claude-stream-json")}
    session = await a_session(
        tmp_path,
        FakeEngine(output=[result(result="DONE: ALPHA-10 In Review")]),
        profiles=PLAIN | other,
    )

    collected = await session.collect()

    assert collected.output == ParsedOutput(builds=None)
    assert parsed_log(caplog) == parsed_line(logging.INFO, "plain")


async def test_the_parsed_output_is_written_to_parsed_json(tmp_path: Path) -> None:
    session = await a_session(
        tmp_path,
        FakeEngine(output=[stamped("quota exhausted")]),
        parser_settings=ParserSettings(usage_limit_patterns=("quota exhausted",)),
    )

    await session.collect()

    assert json.loads(session.read("parsed.json")) == EMPTY_PARSED | {
        "usage_limit": {"message": "quota exhausted", "reset_at": None}
    }


@pytest.mark.scenario("M3-S30")
async def test_a_plain_output_format_still_yields_the_orchestrators_own_measures(
    tmp_path: Path,
) -> None:
    """A plain output format still yields the orchestrator's own measures."""
    session = await a_session(tmp_path)
    with_start_transitions(session)

    collected = await session.collect()

    assert session.store.metrics_of_ticket(ALPHA_10) == (
        AttemptWithMetrics(
            attempt=collected,
            metrics=AttemptMetrics(
                partial=False, prepare_duration_s=12.5, wall_time_s=9000.0, builds=None
            ),
        ),
    )


async def test_the_sidecar_readiness_duration_is_stored_with_the_metrics(tmp_path: Path) -> None:
    session = await a_session(tmp_path)

    await session.collect(sidecar_ready=timedelta(seconds=4.5))

    assert metrics_of(session).sidecar_ready_duration_s == 4.5


async def test_the_queue_wait_is_stored_with_the_metrics(tmp_path: Path) -> None:
    session = await a_session(tmp_path)

    await session.collect(queue_wait=timedelta(seconds=90))

    assert metrics_of(session).queue_wait_s == 90.0


async def test_a_session_without_queue_wait_stores_none(tmp_path: Path) -> None:
    session = await a_session(tmp_path)

    await session.collect()

    assert metrics_of(session).queue_wait_s is None


@pytest.mark.scenario("M3-S28")
async def test_a_killed_session_keeps_partial_metrics_never_zeros(tmp_path: Path) -> None:
    """A killed session keeps partial metrics, never zeros."""
    lines = [
        tool_call("b1", "Bash", "./mvnw -B verify", at="10:00:00"),
        tool_result("b1", at="10:12:30"),
        tool_call("b2", "Bash", "./mvnw -B verify", at="10:20:00"),
        tool_result("b2", is_error=True, at="10:21:00"),
    ]
    session = await a_session(
        tmp_path, FakeEngine(output=lines), profiles=STREAM_JSON, parser_settings=BUILDS
    )
    session.store.save_attempt(
        ALPHA, dataclasses.replace(session.running, stop_cause=StopCause.TIMEOUT)
    )

    collected = await session.collect()

    assert collected.stop_cause is StopCause.TIMEOUT
    assert metrics_of(session) == AttemptMetrics(
        partial=True,
        wall_time_s=9000.0,
        tool_calls={"Bash": 2},
        builds=(
            BuildRun(
                seq=1,
                command="./mvnw -B verify",
                started_at=at("10:00:00"),
                duration_s=750.0,
                succeeded=True,
            ),
            BuildRun(
                seq=2,
                command="./mvnw -B verify",
                started_at=at("10:20:00"),
                duration_s=60.0,
                succeeded=False,
            ),
        ),
    )


async def test_an_approaching_limit_is_recorded_in_the_metrics_without_a_usage_limit(
    tmp_path: Path,
) -> None:
    reset = 1792000000
    lines = [
        rate_limit(
            "allowed_warning",
            windows={"seven_day": {"utilization": 0.8, "resetsAt": reset}},
        ),
        result(result="DONE: ALPHA-10 In Review"),
    ]
    session = await a_session(tmp_path, FakeEngine(output=lines), profiles=STREAM_JSON)

    collected = await session.collect()

    assert collected.output == ParsedOutput(
        final_message="DONE: ALPHA-10 In Review",
        usage_windows={
            "seven_day": UsageWindow(
                utilization=0.8, resets_at=datetime(2026, 10, 14, 17, 46, 40, tzinfo=UTC)
            )
        },
    )
    assert metrics_of(session).usage_windows == collected.output.usage_windows


async def test_an_empty_stream_json_output_is_partial_with_no_build(tmp_path: Path) -> None:
    session = await a_session(
        tmp_path, FakeEngine(output=[]), profiles=STREAM_JSON, parser_settings=BUILDS
    )

    collected = await session.collect()

    assert collected.output == ParsedOutput(partial=True)
    assert metrics_of(session) == AttemptMetrics(partial=True, wall_time_s=9000.0)


async def test_an_output_whose_every_line_fails_to_parse_counts_them_all_and_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    lines = [stamped("not json"), stamped("{truncated"), "no timestamp"]
    session = await a_session(tmp_path, FakeEngine(output=lines), profiles=STREAM_JSON)

    collected = await session.collect()

    assert collected.output == ParsedOutput(partial=True, skipped_lines=3)
    assert metrics_of(session) == AttemptMetrics(partial=True, wall_time_s=9000.0, skipped_lines=3)
    assert parsed_log(caplog) == parsed_line(
        logging.WARNING, "claude-stream-json", partial=True, skipped_lines=3
    )


async def test_a_parsed_output_is_logged_at_info_with_its_format_and_figures(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    session = await a_session(tmp_path, FakeEngine(output=[result()]), profiles=STREAM_JSON)

    await session.collect()

    assert parsed_log(caplog) == parsed_line(logging.INFO, "claude-stream-json")


async def test_a_line_of_an_unknown_type_is_neither_skipped_nor_warned(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    session = await a_session(
        tmp_path,
        FakeEngine(output=[line({"type": "system", "subtype": "init"}), result()]),
        profiles=STREAM_JSON,
    )

    await session.collect()

    assert parsed_log(caplog) == parsed_line(logging.INFO, "claude-stream-json")


async def test_the_metrics_are_stored_before_the_attempt_moves_to_collecting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = await a_session(tmp_path)

    def crash(*_: object) -> None:
        raise RuntimeError("the daemon died here")

    monkeypatch.setattr(session.store, "save_attempt", crash)

    with pytest.raises(RuntimeError, match="the daemon died here"):
        await session.collect()

    assert session.store.metrics_of_ticket(ALPHA_10) == (
        AttemptWithMetrics(
            attempt=session.running,
            metrics=AttemptMetrics(partial=False, wall_time_s=9000.0, builds=None),
        ),
    )
    assert session.store.attempts(ALPHA) == (session.running,)
    assert [step.to_state for step in session.store.transitions(SESSION, Attempt(1))] == [
        AttemptState.RUNNING
    ]


async def test_a_secret_in_the_output_is_redacted_in_the_parsed_output_and_parsed_json(
    tmp_path: Path,
) -> None:
    session = await a_session(
        tmp_path,
        FakeEngine(output=[stamped(f"quota exhausted for {SECRET}")]),
        redactor=Redactor(frozenset({SECRET}), ()),
        parser_settings=ParserSettings(usage_limit_patterns=("quota exhausted",)),
    )

    collected = await session.collect()

    redacted = UsageLimitNotice(message="quota exhausted for [redacted]")
    assert collected.output == ParsedOutput(usage_limit=redacted, builds=None)
    [stored] = session.store.attempts(ALPHA)
    assert stored.output == ParsedOutput(usage_limit=redacted, builds=None)
    assert json.loads(session.read("parsed.json")) == EMPTY_PARSED | {
        "usage_limit": {"message": "quota exhausted for [redacted]", "reset_at": None}
    }


async def test_nothing_is_parsed_nor_measured_when_the_follow_fails(tmp_path: Path) -> None:
    session = await a_session(tmp_path, FakeEngine(output=[]))
    await session.engine.remove(SESSION, ContainerRole.RUNNER)

    with pytest.raises(NoSuchContainer):
        await session.collect()

    assert session.store.metrics_of_ticket(ALPHA_10) == (
        AttemptWithMetrics(
            attempt=session.running,
            metrics=AttemptMetrics(partial=False, builds=None),
            reported=False,
        ),
    )
    assert not (session.state_dir / DIRECTORY / "parsed.json").exists()
