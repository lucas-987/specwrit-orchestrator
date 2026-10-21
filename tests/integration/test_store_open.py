import sqlite3
from pathlib import Path

import pytest

from orchestrator.adapters.store_sqlite import (
    Migration,
    StoreError,
    load_migrations,
    open_store,
)

TABLES = [
    "attempt",
    "attempt_transition",
    "audit",
    "decision",
    "flag",
    "notification_outbox",
    "project_pause",
    "schema_version",
    "ticket_hold",
]


def schema(conn: sqlite3.Connection) -> list[tuple[str, str, str | None]]:
    rows = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
    return [(str(t), str(n), s) for t, n, s in rows]


def version(conn: sqlite3.Connection) -> list[tuple[int]]:
    return [(int(v),) for (v,) in conn.execute("SELECT version FROM schema_version")]


def tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()
    return [str(name) for (name,) in rows]


def test_the_migrations_are_numbered_from_one_without_gap() -> None:
    assert [m.number for m in load_migrations()] == [1, 2, 3]


def test_opening_a_missing_file_creates_it_with_every_table_at_the_last_migration(
    tmp_path: Path,
) -> None:
    state_dir = tmp_path / "state" / "orchestrator"

    conn = open_store(state_dir)

    assert (state_dir / "orchestrator.db").is_file()
    assert tables(conn) == TABLES
    assert version(conn) == [(3,)]


def test_the_file_is_in_wal_mode_after_open(tmp_path: Path) -> None:
    conn = open_store(tmp_path)

    assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)


def test_foreign_keys_are_on_after_open(tmp_path: Path) -> None:
    conn = open_store(tmp_path)

    assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)


@pytest.mark.parametrize("applied", [0, 1, 2], ids=["empty", "after-1", "after-2"])
def test_opening_a_file_left_at_an_earlier_migration_gives_the_schema_of_a_new_file(
    tmp_path: Path, applied: int
) -> None:
    expected = open_store(tmp_path / "new")
    known = load_migrations()
    open_store(tmp_path / "old", known[:applied]).close()

    conn = open_store(tmp_path / "old")

    assert schema(conn) == schema(expected)
    assert version(conn) == [(3,)]


def test_opening_an_up_to_date_file_changes_nothing(tmp_path: Path) -> None:
    first = open_store(tmp_path)
    first.execute("INSERT INTO flag VALUES ('kill_switch', 'true', '2026-01-01T00:00:00Z')")
    first.commit()
    before = schema(first)
    first.close()

    conn = open_store(tmp_path)

    assert schema(conn) == before
    assert version(conn) == [(3,)]
    assert conn.execute("SELECT * FROM flag").fetchall() == [
        ("kill_switch", "true", "2026-01-01T00:00:00Z")
    ]


def test_a_failing_migration_leaves_the_file_untouched_and_is_named_in_the_error(
    tmp_path: Path,
) -> None:
    known = load_migrations()
    first = open_store(tmp_path, known[:1])
    before = schema(first)
    first.close()
    broken = Migration(2, "broken", "CREATE TABLE extra (id integer);\nCREATE TABLE (")

    with pytest.raises(StoreError) as raised:
        open_store(tmp_path, (known[0], broken))

    assert str(raised.value) == ('migration 0002_broken failed: near "(": syntax error')
    conn = sqlite3.connect(tmp_path / "orchestrator.db")
    assert schema(conn) == before
    assert version(conn) == [(1,)]


def test_a_file_above_the_last_known_migration_is_refused(tmp_path: Path) -> None:
    known = load_migrations()
    open_store(tmp_path).close()

    with pytest.raises(StoreError) as raised:
        open_store(tmp_path, known[:2])

    assert str(raised.value) == (
        "the store is at schema version 3, above the last known migration 2"
    )


def test_a_file_that_is_not_a_database_is_refused(tmp_path: Path) -> None:
    (tmp_path / "orchestrator.db").write_bytes(b"this is not a database" * 100)

    with pytest.raises(StoreError) as raised:
        open_store(tmp_path)

    assert str(raised.value) == (
        f"cannot open the store {tmp_path / 'orchestrator.db'}: file is not a database"
    )
