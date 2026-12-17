"""The audit log over the `audit` table."""

import json
import sqlite3

from orchestrator.adapters.store_sqlite.codec import time_text
from orchestrator.config.reload import AuditLog, AuditRecord
from orchestrator.core.ports.runtime import Clock
from orchestrator.redaction import Redactor


class SqliteAuditLog(AuditLog):
    """A reload is a row with no peer, path or status; its body and result are redacted."""

    def __init__(self, conn: sqlite3.Connection, redactor: Redactor, clock: Clock) -> None:
        self._conn = conn
        self._redactor = redactor
        self._clock = clock

    def record(self, entry: AuditRecord) -> None:
        self._conn.execute(
            "INSERT INTO audit (at, method, body_json, result) VALUES (?, ?, ?, ?)",
            (
                time_text(self._clock.now()),
                entry.method,
                json.dumps(self._redactor.redact_value(entry.body), separators=(",", ":")),
                str(self._redactor.redact(entry.result)),
            ),
        )

    def request(
        self, uid: int, method: str, path: str, body: object, status: int, result: str
    ) -> None:
        self._conn.execute(
            "INSERT INTO audit (at, peer_uid, method, path, body_json, status, result) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                time_text(self._clock.now()),
                uid,
                method,
                self._redactor.redact(path),
                json.dumps(self._redactor.redact_value(body), separators=(",", ":"))
                if body is not None
                else None,
                status,
                self._redactor.redact(result),
            ),
        )
