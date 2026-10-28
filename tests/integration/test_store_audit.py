"""The audit log over the real `audit` table: a reload is one row."""

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.audit import SqliteAuditLog
from orchestrator.config.reload import RELOAD, AuditRecord
from orchestrator.redaction import Redactor
from support.fakes import FakeClock

SECRET = "hunter2-token"


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = open_store(tmp_path)
    yield connection
    connection.close()


def rows(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return conn.execute(
        "SELECT at, peer_uid, method, path, body_json, status, result FROM audit ORDER BY id"
    ).fetchall()


def test_an_accepted_reload_is_one_row_without_peer_path_or_status(
    conn: sqlite3.Connection,
) -> None:
    clock = FakeClock()
    log = SqliteAuditLog(conn, Redactor(frozenset(), ()), clock)

    log.record(
        AuditRecord(
            RELOAD,
            "accepted",
            {"changes": [{"key": "reconcile.jitter", "old": 10, "new": 20, "mode": "hot"}]},
        )
    )

    assert rows(conn) == [
        (
            "2026-10-15T12:00:00Z",
            None,
            "RELOAD",
            None,
            '{"changes":[{"key":"reconcile.jitter","old":10,"new":20,"mode":"hot"}]}',
            None,
            "accepted",
        )
    ]


def test_rows_are_kept_in_the_order_they_were_written(conn: sqlite3.Connection) -> None:
    clock = FakeClock()
    log = SqliteAuditLog(conn, Redactor(frozenset(), ()), clock)

    log.record(AuditRecord(RELOAD, "refused", {"problems": []}))
    clock.advance(timedelta(minutes=1))
    log.record(AuditRecord(RELOAD, "accepted", {"changes": [], "pending": []}))

    assert [(at, result) for at, _, _, _, _, _, result in rows(conn)] == [
        ("2026-10-15T12:00:00Z", "refused"),
        ("2026-10-15T12:01:00Z", "accepted"),
    ]


def test_a_secret_in_the_body_is_not_stored(conn: sqlite3.Connection) -> None:
    log = SqliteAuditLog(conn, Redactor(frozenset({SECRET}), ()), FakeClock())

    log.record(AuditRecord(RELOAD, "refused", {"problems": [{"message": f"token {SECRET}"}]}))

    [(_, _, _, _, body, _, _)] = rows(conn)
    assert body == '{"problems":[{"message":"token [redacted]"}]}'
