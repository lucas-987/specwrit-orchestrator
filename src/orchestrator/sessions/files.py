"""The files kept for each attempt under `<state_dir>/sessions/<session>-a<n>/`."""

import dataclasses
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from orchestrator.core.model.attempts import AttemptRecord, TicketAttempt
from orchestrator.core.model.output import ParsedOutput
from orchestrator.core.model.values import Attempt, SessionId
from orchestrator.parsers.timestamps import split_timestamp
from orchestrator.redaction import Redactor

OUTPUT = "output.log"
EXIT = "exit"
META = "meta.json"
PARSED = "parsed.json"


class SessionFiles:
    """Everything written here goes through the redactor first, and into a directory created
    when missing. Local writes are small and are made from the event loop."""

    def __init__(self, state_dir: Path, redactor: Redactor) -> None:
        self._state_dir = state_dir
        self._redactor = redactor

    def directory(self, session: SessionId, attempt: Attempt) -> Path:
        return self._state_dir / "sessions" / f"{session}-a{attempt}"

    @contextmanager
    def open_output_writer(
        self, session: SessionId, attempt: Attempt
    ) -> Iterator[Callable[[str], None]]:
        """Appends each line written to `output.log`, flushed at once so that the file can be
        read while the session runs."""
        with self._open(session, attempt, OUTPUT, buffering=1) as file:

            def write(line: str) -> None:
                file.write(self._redactor.redact(line) + "\n")

            yield write

    def read_output(self, session: SessionId, attempt: Attempt) -> list[str]:
        """The lines of `output.log`, as written: redacted, each with its container timestamp."""
        path = self.directory(session, attempt) / OUTPUT
        # The writer ends every line with "\n", so the last piece of the split is empty. A file cut
        # in the middle of a line by a crash would lose that partial line here.
        with path.open(encoding="utf-8", newline="") as file:
            return file.read().split("\n")[:-1]

    def last_timestamp(self, session: SessionId, attempt: Attempt) -> datetime | None:
        """The instant stamped on the last line kept, where a follow resumes; None when no line
        was kept or the last one carries no timestamp (the follow then restarts from the beginning).

        A line cut short by a crash stays in the file and the follow appends the whole line after
        it; a line stamped within the same microsecond as the last kept one, but not yet written
        when the daemon stopped, is missed. A resumed follow is therefore exact for whole lines
        stamped at distinct instants, which is what the container engine produces in practice."""
        if not (self.directory(session, attempt) / OUTPUT).exists():
            return None
        lines = self.read_output(session, attempt)
        stamped = split_timestamp(lines[-1]) if lines else None
        return None if stamped is None else stamped[0]

    def write_exit(self, session: SessionId, attempt: Attempt, code: int) -> None:
        (self._created(session, attempt) / EXIT).write_text(f"{code}\n", encoding="utf-8")

    def write_maintenance_log(
        self, session: SessionId, attempt: Attempt, file_name: str, output: str
    ) -> None:
        with self._open(session, attempt, file_name) as file:
            file.write(self._redactor.redact(output))

    def write_meta(self, record: AttemptRecord) -> None:
        text = json.dumps(self._redactor.redact_value(_meta_of(record)), indent=2)
        (self._created(record.session, record.attempt) / META).write_text(
            text + "\n", encoding="utf-8"
        )

    def write_parsed(self, session: SessionId, attempt: Attempt, parsed: ParsedOutput) -> None:
        text = json.dumps(self._redactor.redact_value(_parsed_of(parsed)), indent=2)
        (self._created(session, attempt) / PARSED).write_text(text + "\n", encoding="utf-8")

    def _created(self, session: SessionId, attempt: Attempt) -> Path:
        directory = self.directory(session, attempt)
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _open(self, session: SessionId, attempt: Attempt, name: str, buffering: int = -1) -> TextIO:
        return (self._created(session, attempt) / name).open(
            "a", encoding="utf-8", buffering=buffering
        )


def _meta_of(record: AttemptRecord) -> dict[str, Any]:
    return {
        "session": str(record.session),
        "attempt": record.attempt.number,
        "ticket": str(record.ticket) if isinstance(record, TicketAttempt) else None,
        "milestone": str(record.milestone),
        "situation": record.situation.value,
        "state": record.state.value,
        "profile": record.profile,
        "image": record.image,
        "argv": list(record.argv),
        "requested_at": record.requested_at.isoformat(),
        "started_at": _time(record.started_at),
        "ended_at": _time(record.ended_at),
        "exit_code": record.exit_code,
        "outcome_reason": record.outcome_reason,
        "container_id": record.container_id,
        "sidecar_id": record.sidecar_id,
    }


def _parsed_of(parsed: ParsedOutput) -> dict[str, Any]:
    notice = parsed.usage_limit
    return {
        "final_message": parsed.final_message,
        "usage_limit": None
        if notice is None
        else {"message": notice.message, "reset_at": _time(notice.reset_at)},
        "usage": dataclasses.asdict(parsed.usage),
        "api_time_s": parsed.api_time_s,
        "tool_calls": dict(parsed.tool_calls),
        "builds": None
        if parsed.builds is None
        else [
            {
                "command": build.command,
                "started_at": build.started_at.isoformat(),
                "duration_s": build.duration_s,
                "succeeded": build.succeeded,
            }
            for build in parsed.builds
        ],
        "usage_windows": {
            name: {"utilization": window.utilization, "resets_at": window.resets_at.isoformat()}
            for name, window in parsed.usage_windows.items()
        },
        "partial": parsed.partial,
        "skipped_lines": parsed.skipped_lines,
    }


def _time(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()
