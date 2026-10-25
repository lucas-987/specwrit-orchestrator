import dataclasses
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from orchestrator.core.model.attempts import AttemptState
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
