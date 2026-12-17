import dataclasses
import io
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.output import (
    ParsedBuild,
    ParsedOutput,
    Usage,
    UsageLimitNotice,
    UsageWindow,
)
from orchestrator.core.model.values import Attempt, SessionId
from orchestrator.redaction import Redactor
from orchestrator.sessions.files import SessionFiles
from support.records import NOW, SESSION, publishing, record

SECRET = "s3cret-token"
NO_REDACTION = Redactor(frozenset(), ())
DIRECTORY = Path("sessions") / "ALPHA-10-a1"


def files_in(state_dir: Path, redactor: Redactor = NO_REDACTION) -> SessionFiles:
    return SessionFiles(state_dir, redactor)


def test_the_output_is_written_under_the_attempt_directory_which_is_created(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "missing" / "state"

    with files_in(state_dir).open_output_writer(SESSION, Attempt(1)) as write:
        write("2026-10-22T10:00:00.1Z one")
        write("2026-10-22T10:00:01.2Z two")

    assert (state_dir / DIRECTORY / "output.log").read_text() == (
        "2026-10-22T10:00:00.1Z one\n2026-10-22T10:00:01.2Z two\n"
    )


def test_each_line_is_in_the_file_as_soon_as_it_is_written(tmp_path: Path) -> None:
    with files_in(tmp_path).open_output_writer(SESSION, Attempt(1)) as write:
        write("first")

        assert (tmp_path / DIRECTORY / "output.log").read_text() == "first\n"


def test_an_output_with_no_line_leaves_an_empty_file(tmp_path: Path) -> None:
    with files_in(tmp_path).open_output_writer(SESSION, Attempt(1)):
        pass

    assert (tmp_path / DIRECTORY / "output.log").read_bytes() == b""


def test_an_existing_output_is_appended_to_not_truncated(tmp_path: Path) -> None:
    (tmp_path / DIRECTORY).mkdir(parents=True)
    (tmp_path / DIRECTORY / "output.log").write_text("before\n")

    with files_in(tmp_path).open_output_writer(SESSION, Attempt(1)) as write:
        write("after")

    assert (tmp_path / DIRECTORY / "output.log").read_text() == "before\nafter\n"


def test_the_output_of_another_attempt_goes_to_its_own_directory(tmp_path: Path) -> None:
    with files_in(tmp_path).open_output_writer(SESSION, Attempt(2)) as write:
        write("second try")

    assert (tmp_path / "sessions" / "ALPHA-10-a2" / "output.log").read_text() == "second try\n"
    assert not (tmp_path / DIRECTORY).exists()


def test_a_secret_in_a_line_of_output_is_written_redacted(tmp_path: Path) -> None:
    redactor = Redactor(frozenset({SECRET}), (re.compile(r"ghp_\w+"),))

    with files_in(tmp_path, redactor).open_output_writer(SESSION, Attempt(1)) as write:
        write(f"2026-10-22T10:00:00Z token={SECRET} and ghp_abc123")

    assert (tmp_path / DIRECTORY / "output.log").read_text() == (
        "2026-10-22T10:00:00Z token=[redacted] and [redacted]\n"
    )


def test_the_exit_code_is_written_to_the_exit_file(tmp_path: Path) -> None:
    files_in(tmp_path).write_exit(SESSION, Attempt(1), 3)

    assert (tmp_path / DIRECTORY / "exit").read_text() == "3\n"


def test_a_maintenance_log_is_written_under_the_attempt_directory(tmp_path: Path) -> None:
    files_in(tmp_path).write_maintenance_log(
        SESSION, Attempt(1), "save-partial-state.log", "saved 2 files\n"
    )

    assert (tmp_path / DIRECTORY / "save-partial-state.log").read_text() == "saved 2 files\n"


def test_a_maintenance_log_is_appended_to_and_redacted(tmp_path: Path) -> None:
    files = files_in(tmp_path, Redactor(frozenset({SECRET}), ()))

    files.write_maintenance_log(SESSION, Attempt(1), "reset.log", "first\n")
    files.write_maintenance_log(SESSION, Attempt(1), "reset.log", f"token {SECRET}\n")

    assert (tmp_path / DIRECTORY / "reset.log").read_text() == "first\ntoken [redacted]\n"


def meta_of(tmp_path: Path) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((tmp_path / DIRECTORY / "meta.json").read_text())
    return found


def test_the_meta_describes_a_ticket_attempt(tmp_path: Path) -> None:
    attempt = dataclasses.replace(
        record(state=AttemptState.COLLECTING),
        started_at=datetime(2026, 10, 15, 12, 1, tzinfo=UTC),
        ended_at=datetime(2026, 10, 15, 13, 0, tzinfo=UTC),
        exit_code=3,
        container_id="c0ffee",
        sidecar_id="5ide",
        outcome_reason="collecting",
    )

    files_in(tmp_path).write_meta(attempt)

    assert meta_of(tmp_path) == {
        "session": "ALPHA-10",
        "attempt": 1,
        "ticket": "ALPHA-10",
        "milestone": "M1",
        "situation": "start_ticket",
        "state": "collecting",
        "profile": "work",
        "image": "agent-runner",
        "argv": ["claude", "-p"],
        "requested_at": NOW.isoformat(),
        "started_at": "2026-10-15T12:01:00+00:00",
        "ended_at": "2026-10-15T13:00:00+00:00",
        "exit_code": 3,
        "outcome_reason": "collecting",
        "container_id": "c0ffee",
        "sidecar_id": "5ide",
    }


def test_the_meta_of_an_attempt_not_yet_timed_nor_run_holds_nulls(tmp_path: Path) -> None:
    files_in(tmp_path).write_meta(record(state=AttemptState.COLLECTING))

    found = meta_of(tmp_path)

    assert {key: found[key] for key in ("started_at", "ended_at", "exit_code", "container_id")} == {
        "started_at": None,
        "ended_at": None,
        "exit_code": None,
        "container_id": None,
    }


def test_the_meta_of_a_publishing_attempt_has_no_ticket(tmp_path: Path) -> None:
    files_in(tmp_path).write_meta(publishing())

    found = json.loads((tmp_path / "sessions" / "alpha-m1-publish-a1" / "meta.json").read_text())
    assert (found["ticket"], found["situation"], found["session"]) == (
        None,
        "publish_milestone",
        "alpha-m1-publish",
    )


def test_a_secret_in_the_meta_is_written_redacted(tmp_path: Path) -> None:
    attempt = dataclasses.replace(record(), argv=("run", f"--token={SECRET}", 'a"b'))
    redactor = Redactor(frozenset({SECRET, 'a"b'}), ())

    files_in(tmp_path, redactor).write_meta(attempt)

    assert meta_of(tmp_path)["argv"] == ["run", "--token=[redacted]", "[redacted]"]


def test_the_meta_replaces_the_previous_one(tmp_path: Path) -> None:
    files = files_in(tmp_path)
    files.write_meta(record(state=AttemptState.RUNNING))

    files.write_meta(record(state=AttemptState.COLLECTING))

    assert meta_of(tmp_path)["state"] == "collecting"


@pytest.mark.parametrize("session", ["ALPHA-10", "alpha-m1-publish"])
def test_the_directory_is_named_after_the_session_and_the_attempt(
    tmp_path: Path, session: str
) -> None:
    assert files_in(tmp_path).directory(SessionId(session), Attempt(3)) == (
        tmp_path / "sessions" / f"{session}-a3"
    )


def test_the_meta_is_written_indented_by_two_spaces_with_a_final_newline(tmp_path: Path) -> None:
    files_in(tmp_path).write_meta(record(state=AttemptState.COLLECTING))

    assert (tmp_path / DIRECTORY / "meta.json").read_text() == (
        "{\n"
        '  "session": "ALPHA-10",\n'
        '  "attempt": 1,\n'
        '  "ticket": "ALPHA-10",\n'
        '  "milestone": "M1",\n'
        '  "situation": "start_ticket",\n'
        '  "state": "collecting",\n'
        '  "profile": "work",\n'
        '  "image": "agent-runner",\n'
        '  "argv": [\n'
        '    "claude",\n'
        '    "-p"\n'
        "  ],\n"
        '  "requested_at": "2026-10-15T12:00:00+00:00",\n'
        '  "started_at": null,\n'
        '  "ended_at": null,\n'
        '  "exit_code": null,\n'
        '  "outcome_reason": null,\n'
        '  "container_id": null,\n'
        '  "sidecar_id": null\n'
        "}\n"
    )


def test_the_lines_of_the_output_are_read_back_in_order(tmp_path: Path) -> None:
    files = files_in(tmp_path)
    with files.open_output_writer(SESSION, Attempt(1)) as write:
        write("one")
        write("")
        write("three")

    assert files.read_output(SESSION, Attempt(1)) == ["one", "", "three"]


def test_an_output_with_no_line_is_read_back_as_no_line(tmp_path: Path) -> None:
    files = files_in(tmp_path)
    with files.open_output_writer(SESSION, Attempt(1)):
        pass

    assert files.read_output(SESSION, Attempt(1)) == []


def test_the_parsed_output_is_written_with_every_figure_it_holds(tmp_path: Path) -> None:
    parsed = ParsedOutput(
        final_message="DONE: ALPHA-10 In Review",
        usage_limit=UsageLimitNotice(
            message="limit reached", reset_at=datetime(2026, 10, 15, 17, 10, tzinfo=UTC)
        ),
        usage=Usage(input_tokens=120, output_tokens=8, turns=3, cost=1.5),
        api_time_s=12.5,
        tool_calls={"Bash": 2},
        builds=(
            ParsedBuild(
                command="./mvnw verify",
                started_at=datetime(2026, 10, 15, 10, 0, tzinfo=UTC),
                duration_s=750.0,
                succeeded=True,
            ),
            ParsedBuild(command="make", started_at=datetime(2026, 10, 15, 11, 0, tzinfo=UTC)),
        ),
        usage_windows={
            "seven_day": UsageWindow(
                utilization=0.8, resets_at=datetime(2026, 10, 20, 0, 0, tzinfo=UTC)
            )
        },
        partial=False,
        skipped_lines=1,
    )

    files_in(tmp_path).write_parsed(SESSION, Attempt(1), parsed)

    assert json.loads((tmp_path / DIRECTORY / "parsed.json").read_text()) == {
        "final_message": "DONE: ALPHA-10 In Review",
        "usage_limit": {"message": "limit reached", "reset_at": "2026-10-15T17:10:00+00:00"},
        "usage": {
            "input_tokens": 120,
            "output_tokens": 8,
            "cache_read_tokens": None,
            "cache_creation_tokens": None,
            "turns": 3,
            "cost": 1.5,
        },
        "api_time_s": 12.5,
        "tool_calls": {"Bash": 2},
        "builds": [
            {
                "command": "./mvnw verify",
                "started_at": "2026-10-15T10:00:00+00:00",
                "duration_s": 750.0,
                "succeeded": True,
            },
            {
                "command": "make",
                "started_at": "2026-10-15T11:00:00+00:00",
                "duration_s": None,
                "succeeded": None,
            },
        ],
        "usage_windows": {
            "seven_day": {"utilization": 0.8, "resets_at": "2026-10-20T00:00:00+00:00"}
        },
        "partial": False,
        "skipped_lines": 1,
    }


def test_an_empty_parsed_output_is_written_with_unknown_figures_not_zeros(tmp_path: Path) -> None:
    files_in(tmp_path).write_parsed(SESSION, Attempt(1), ParsedOutput(partial=True))

    assert json.loads((tmp_path / DIRECTORY / "parsed.json").read_text()) == {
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
        "builds": [],
        "usage_windows": {},
        "partial": True,
        "skipped_lines": 0,
    }


def test_a_secret_in_the_parsed_output_is_written_redacted(tmp_path: Path) -> None:
    parsed = ParsedOutput(
        final_message=f"STOPPED: {SECRET} expired",
        usage_limit=UsageLimitNotice(message=f"limit for {SECRET}"),
        tool_calls={f"tool-{SECRET}": 1},
        builds=(
            ParsedBuild(
                command=f"make TOKEN={SECRET}", started_at=datetime(2026, 10, 15, tzinfo=UTC)
            ),
        ),
        usage_windows={
            f"window-{SECRET}": UsageWindow(
                utilization=0.5, resets_at=datetime(2026, 10, 20, tzinfo=UTC)
            )
        },
    )

    files_in(tmp_path, Redactor(frozenset({SECRET}), ())).write_parsed(SESSION, Attempt(1), parsed)

    text = (tmp_path / DIRECTORY / "parsed.json").read_text()
    found = json.loads(text)
    assert SECRET not in text
    assert (
        found["final_message"],
        found["usage_limit"]["message"],
        found["tool_calls"],
        found["builds"][0]["command"],
        list(found["usage_windows"]),
    ) == (
        "STOPPED: [redacted] expired",
        "limit for [redacted]",
        {"tool-[redacted]": 1},
        "make TOKEN=[redacted]",
        ["window-[redacted]"],
    )


def test_a_carriage_return_inside_a_line_does_not_split_it(tmp_path: Path) -> None:
    files = files_in(tmp_path)
    with files.open_output_writer(SESSION, Attempt(1)) as write:
        write("2026-10-15T10:00:00Z progress 50%\rprogress 100%")
        write("next")

    assert files.read_output(SESSION, Attempt(1)) == [
        "2026-10-15T10:00:00Z progress 50%\rprogress 100%",
        "next",
    ]


def test_the_parsed_output_is_written_indented_by_two_spaces_with_a_final_newline(
    tmp_path: Path,
) -> None:
    files_in(tmp_path).write_parsed(SESSION, Attempt(1), ParsedOutput(final_message="done"))

    assert (tmp_path / DIRECTORY / "parsed.json").read_text() == (
        "{\n"
        '  "final_message": "done",\n'
        '  "usage_limit": null,\n'
        '  "usage": {\n'
        '    "input_tokens": null,\n'
        '    "output_tokens": null,\n'
        '    "cache_read_tokens": null,\n'
        '    "cache_creation_tokens": null,\n'
        '    "turns": null,\n'
        '    "cost": null\n'
        "  },\n"
        '  "api_time_s": null,\n'
        '  "tool_calls": {},\n'
        '  "builds": [],\n'
        '  "usage_windows": {},\n'
        '  "partial": false,\n'
        '  "skipped_lines": 0\n'
        "}\n"
    )


def test_a_session_that_wrote_nothing_has_no_last_timestamp(tmp_path: Path) -> None:
    assert files_in(tmp_path).last_timestamp(SESSION, Attempt(1)) is None


def test_an_empty_output_has_no_last_timestamp(tmp_path: Path) -> None:
    with files_in(tmp_path).open_output_writer(SESSION, Attempt(1)):
        pass

    assert files_in(tmp_path).last_timestamp(SESSION, Attempt(1)) is None


def test_the_last_timestamp_is_the_instant_of_the_last_line_to_the_microsecond(
    tmp_path: Path,
) -> None:
    with files_in(tmp_path).open_output_writer(SESSION, Attempt(1)) as write:
        write("2026-10-22T10:00:00.000000001Z one")
        write("2026-10-22T11:00:01.123456789+01:00 two")

    assert files_in(tmp_path).last_timestamp(SESSION, Attempt(1)) == datetime(
        2026, 10, 22, 10, 0, 1, 123456, tzinfo=UTC
    )


def test_a_last_line_that_starts_with_no_timestamp_gives_none(tmp_path: Path) -> None:
    with files_in(tmp_path).open_output_writer(SESSION, Attempt(1)) as write:
        write("2026-10-22T10:00:00.5Z one")
        write("two")

    assert files_in(tmp_path).last_timestamp(SESSION, Attempt(1)) is None


def test_a_line_cut_short_by_a_crash_is_not_the_last_line(tmp_path: Path) -> None:
    (tmp_path / DIRECTORY).mkdir(parents=True)
    (tmp_path / DIRECTORY / "output.log").write_text(
        "2026-10-22T10:00:00.5Z one\n2026-10-22T10:00:01.5Z tw"
    )

    assert files_in(tmp_path).last_timestamp(SESSION, Attempt(1)) == datetime(
        2026, 10, 22, 10, 0, 0, 500000, tzinfo=UTC
    )


def test_output_is_written_as_utf8_when_the_default_encoding_is_ascii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Path.open

    def ascii_default(
        path: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> Any:
        return original(
            path, mode, buffering, encoding if "b" in mode else encoding or "ascii", errors, newline
        )

    monkeypatch.setattr(Path, "open", ascii_default)
    with files_in(tmp_path).open_output_writer(SESSION, Attempt(1)) as write:
        write("café")

    assert (tmp_path / DIRECTORY / "output.log").read_bytes() == b"caf\xc3\xa9\n"


def test_output_is_read_as_utf8_when_the_default_encoding_is_ascii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / DIRECTORY / "output.log"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"caf\xc3\xa9\n")
    original = Path.open

    def ascii_default(
        path: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> Any:
        return original(
            path, mode, buffering, encoding if "b" in mode else encoding or "ascii", errors, newline
        )

    monkeypatch.setattr(Path, "open", ascii_default)
    assert files_in(tmp_path).read_output(SESSION, Attempt(1)) == ["café"]


def test_exit_code_is_utf8_when_the_default_encoding_is_utf16(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Path.open

    def utf16_default(
        path: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> Any:
        return original(
            path,
            mode,
            buffering,
            encoding if "b" in mode else encoding or "utf-16",
            errors,
            newline,
        )

    original_text_encoding = io.text_encoding
    monkeypatch.setattr(
        io,
        "text_encoding",
        lambda encoding, *args: (
            "utf-16" if encoding is None else original_text_encoding(encoding, *args)
        ),
    )
    monkeypatch.setattr(Path, "open", utf16_default)
    files_in(tmp_path).write_exit(SESSION, Attempt(1), 3)
    assert (tmp_path / DIRECTORY / "exit").read_bytes() == b"3\n"


@pytest.mark.parametrize("kind", ["meta", "parsed"], ids=["metadata", "parsed output"])
def test_json_is_utf8_when_the_default_encoding_is_utf16(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    original = Path.open

    def utf16_default(
        path: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> Any:
        return original(
            path,
            mode,
            buffering,
            encoding if "b" in mode else encoding or "utf-16",
            errors,
            newline,
        )

    original_text_encoding = io.text_encoding
    monkeypatch.setattr(
        io,
        "text_encoding",
        lambda encoding, *args: (
            "utf-16" if encoding is None else original_text_encoding(encoding, *args)
        ),
    )
    monkeypatch.setattr(Path, "open", utf16_default)
    files = files_in(tmp_path)
    if kind == "meta":
        files.write_meta(record())
    else:
        files.write_parsed(SESSION, Attempt(1), ParsedOutput(final_message="café"))
    raw = (tmp_path / DIRECTORY / f"{kind}.json").read_bytes()
    assert raw.isascii()
    assert isinstance(json.loads(raw.decode("utf-8")), dict)
