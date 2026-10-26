"""The files kept for each attempt under `<state_dir>/sessions/<session>-a<n>/`."""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from orchestrator.core.model.attempts import AttemptRecord, TicketAttempt
from orchestrator.core.model.values import Attempt, SessionId
from orchestrator.redaction import Redactor

OUTPUT = "output.log"
EXIT = "exit"
META = "meta.json"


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


def _time(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()
