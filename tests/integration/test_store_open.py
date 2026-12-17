import sqlite3
import threading
from collections.abc import Callable, Iterator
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
    "attempt_metrics",
    "attempt_transition",
    "audit",
    "build_run",
    "decision",
    "flag",
    "notification_outbox",
    "project_pause",
    "schema_version",
    "ticket_hold",
    "ticket_release",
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


@pytest.fixture
def opened() -> Iterator[Callable[..., sqlite3.Connection]]:
    connections: list[sqlite3.Connection] = []

    def open_and_track(
        state_dir: Path, migrations: tuple[Migration, ...] | None = None
    ) -> sqlite3.Connection:
        connection = open_store(state_dir, migrations)
        connections.append(connection)
        return connection

    yield open_and_track
    for connection in connections:
        connection.close()


def test_the_shipped_migrations_are_numbered_1_to_8() -> None:
    assert [m.number for m in load_migrations()] == [1, 2, 3, 4, 5, 6, 7, 8]


def test_only_sql_files_of_the_migrations_folder_are_loaded(tmp_path: Path) -> None:
    (tmp_path / "0001_first.sql").write_text("CREATE TABLE a (x integer);", encoding="utf-8")
    (tmp_path / "0002_second.sql").write_text("CREATE TABLE b (x integer);", encoding="utf-8")
    (tmp_path / "README.md").write_text("notes", encoding="utf-8")
    (tmp_path / "0003_draft.sql.bak").write_text("CREATE TABLE c (x integer);", encoding="utf-8")

    assert load_migrations(tmp_path) == (
        Migration(1, "first", "CREATE TABLE a (x integer);"),
        Migration(2, "second", "CREATE TABLE b (x integer);"),
    )


def test_opening_a_missing_file_creates_it_with_every_table_at_the_last_migration(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    state_dir = tmp_path / "state" / "orchestrator"

    conn = opened(state_dir)

    assert (state_dir / "orchestrator.db").is_file()
    assert tables(conn) == TABLES
    assert version(conn) == [(8,)]


def test_a_hold_stored_before_the_reason_action_refused_exists_is_kept_by_the_migration(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    before = opened(tmp_path, load_migrations()[:3])
    before.execute(
        "INSERT INTO ticket_hold VALUES"
        " ('ALPHA-10', 'alpha', 'orphan', '2026-10-15T12:00:00Z', '2026-10-15T11:00:00Z')"
    )
    before.close()

    conn = opened(tmp_path)

    assert conn.execute("SELECT * FROM ticket_hold").fetchall() == [
        ("ALPHA-10", "alpha", "orphan", "2026-10-15T12:00:00Z", "2026-10-15T11:00:00Z")
    ]


ATTEMPT_ROW = (
    "ABC-1-a1", "ABC-1", 1, "alpha", "M1", "ABC-1", "start_ticket", "implement", "runner:1",
    '["run"]', "requested", None, "2026-01-01T00:00:00Z", None, None, "[]", 1,
    "2026-01-01T00:00:01Z", None, None, None, None, None, None,
)  # fmt: skip


def test_a_file_at_version_4_gets_the_metrics_tables_and_keeps_every_row(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    before = opened(tmp_path, load_migrations()[:4])
    before.execute(
        f"INSERT INTO attempt VALUES ({', '.join('?' for _ in ATTEMPT_ROW)})", ATTEMPT_ROW
    )
    before.execute(
        "INSERT INTO attempt_transition VALUES ('ABC-1-a1', 1, NULL, 'requested', 't', NULL)"
    )
    before.close()

    conn = opened(tmp_path)

    assert version(conn) == [(8,)]
    assert tables(conn) == TABLES
    assert conn.execute("SELECT * FROM attempt").fetchall() == [(*ATTEMPT_ROW, None, None)]
    assert conn.execute("SELECT * FROM attempt_transition").fetchall() == [
        ("ABC-1-a1", 1, None, "requested", "t", None)
    ]
    assert conn.execute("SELECT count(*) FROM attempt_metrics").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM build_run").fetchone() == (0,)


def test_a_failing_migration_5_leaves_the_file_at_version_4_untouched(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    known = load_migrations()
    before = opened(tmp_path, known[:4])
    before.execute(
        f"INSERT INTO attempt VALUES ({', '.join('?' for _ in ATTEMPT_ROW)})", ATTEMPT_ROW
    )
    dump = list(before.iterdump())
    before.close()
    broken = Migration(5, "broken", "CREATE TABLE attempt_metrics (x integer);\nCREATE TABLE (")

    with pytest.raises(StoreError) as raised:
        opened(tmp_path, (*known[:4], broken))

    assert str(raised.value) == 'migration 0005_broken failed: near "(": syntax error'
    conn = sqlite3.connect(tmp_path / "orchestrator.db")
    assert list(conn.iterdump()) == dump
    assert version(conn) == [(4,)]
    conn.close()


def test_the_file_is_in_wal_mode_after_open(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    conn = opened(tmp_path)

    assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)


def test_foreign_keys_are_on_after_open(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    conn = opened(tmp_path)

    assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)


def test_a_file_at_version_5_gets_the_usage_limit_columns_and_keeps_its_attempt(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    before = opened(tmp_path, load_migrations()[:5])
    before.execute(
        f"INSERT INTO attempt VALUES ({', '.join('?' for _ in ATTEMPT_ROW)})", ATTEMPT_ROW
    )
    before.close()

    conn = opened(tmp_path)

    assert conn.execute(
        "SELECT final_message, usage_limit_message, usage_limit_reset_at FROM attempt"
    ).fetchall() == [(None, None, None)]


@pytest.mark.parametrize(
    "applied",
    [0, 1, 2, 3, 4, 5],
    ids=["empty", "after-1", "after-2", "after-3", "after-4", "after-5"],
)
def test_opening_a_file_left_at_an_earlier_migration_gives_the_schema_of_a_new_file(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection], applied: int
) -> None:
    expected = opened(tmp_path / "new")
    known = load_migrations()
    opened(tmp_path / "old", known[:applied]).close()

    conn = opened(tmp_path / "old")

    assert schema(conn) == schema(expected)
    assert version(conn) == [(8,)]


def test_opening_an_up_to_date_file_changes_nothing(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    first = opened(tmp_path)
    first.execute("INSERT INTO flag VALUES ('kill_switch', 'true', '2026-01-01T00:00:00Z')")
    before = list(first.iterdump())
    first.close()

    conn = opened(tmp_path)

    assert list(conn.iterdump()) == before
    assert version(conn) == [(8,)]
    assert conn.execute("SELECT * FROM flag").fetchall() == [
        ("kill_switch", "true", "2026-01-01T00:00:00Z")
    ]


def test_a_failing_migration_leaves_the_file_untouched_and_is_named_in_the_error(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    known = load_migrations()
    first = opened(tmp_path, known[:1])
    before = schema(first)
    first.close()
    broken = Migration(2, "broken", "CREATE TABLE extra (id integer);\nCREATE TABLE (")

    with pytest.raises(StoreError) as raised:
        opened(tmp_path, (known[0], broken))

    assert str(raised.value) == ('migration 0002_broken failed: near "(": syntax error')
    conn = sqlite3.connect(tmp_path / "orchestrator.db")
    assert schema(conn) == before
    assert version(conn) == [(1,)]
    conn.close()


def test_a_failing_migration_on_a_new_file_leaves_no_table_and_the_next_open_succeeds(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    broken = Migration(1, "broken", "CREATE TABLE extra (id integer);\nCREATE TABLE (")

    with pytest.raises(StoreError) as raised:
        opened(tmp_path, (broken,))

    assert str(raised.value) == 'migration 0001_broken failed: near "(": syntax error'
    raw = sqlite3.connect(tmp_path / "orchestrator.db")
    assert tables(raw) == []
    raw.close()
    conn = opened(tmp_path)
    assert tables(conn) == TABLES
    assert version(conn) == [(8,)]


def test_a_failing_migration_that_ended_the_transaction_is_still_named_in_the_error(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    ends_its_transaction = Migration(1, "ends_its_transaction", "ROLLBACK;\nCREATE TABLE (")

    with pytest.raises(StoreError) as raised:
        opened(tmp_path, (ends_its_transaction,))

    assert str(raised.value) == 'migration 0001_ends_its_transaction failed: near "(": syntax error'


def test_a_file_above_the_last_known_migration_is_refused_and_left_as_it_was(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    known = load_migrations()
    first = opened(tmp_path)
    before = schema(first)
    first.close()

    with pytest.raises(StoreError) as raised:
        opened(tmp_path, known[:3])

    assert str(raised.value) == (
        "the store is at schema version 8, above the last known migration 3"
    )
    conn = sqlite3.connect(tmp_path / "orchestrator.db")
    assert schema(conn) == before
    assert version(conn) == [(8,)]
    conn.close()


def test_a_refused_open_closes_its_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_store(tmp_path).close()
    connections: list[sqlite3.Connection] = []
    real_connect = sqlite3.connect

    def spy(path: Path, isolation_level: None) -> sqlite3.Connection:
        connection = real_connect(path, isolation_level=isolation_level)
        connections.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", spy)

    with pytest.raises(StoreError):
        open_store(tmp_path, load_migrations()[:2])

    assert len(connections) == 1
    with pytest.raises(sqlite3.ProgrammingError) as raised:
        connections[0].execute("SELECT 1")
    assert str(raised.value) == "Cannot operate on a closed database."


def test_a_file_that_is_not_a_database_is_refused(tmp_path: Path) -> None:
    (tmp_path / "orchestrator.db").write_bytes(b"this is not a database" * 100)

    with pytest.raises(StoreError) as raised:
        open_store(tmp_path)

    assert str(raised.value) == (
        f"cannot open the store {tmp_path / 'orchestrator.db'}: file is not a database"
    )


def test_a_state_directory_that_cannot_be_created_is_refused(tmp_path: Path) -> None:
    (tmp_path / "occupied").write_text("a file, not a directory", encoding="utf-8")
    state_dir = tmp_path / "occupied" / "state"

    with pytest.raises(StoreError) as raised:
        open_store(state_dir)

    assert str(raised.value) == (
        f"cannot open the store {state_dir / 'orchestrator.db'}: "
        f"[Errno 20] Not a directory: '{state_dir}'"
    )


def test_a_file_whose_schema_version_has_no_row_is_refused(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    first = opened(tmp_path)
    first.execute("DELETE FROM schema_version")
    first.close()

    with pytest.raises(StoreError) as raised:
        opened(tmp_path)

    assert str(raised.value) == "schema_version has no row"


def test_two_opens_racing_on_an_old_file_both_succeed_with_the_schema_of_a_new_file(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    expected = schema(opened(tmp_path / "new"))
    opened(tmp_path / "old", load_migrations()[:1]).close()
    barrier = threading.Barrier(2)
    outcomes: list[tuple[list[tuple[str, str, str | None]], list[tuple[int]]] | str] = []

    def race() -> None:
        try:
            barrier.wait()
            conn = open_store(tmp_path / "old")
            outcomes.append((schema(conn), version(conn)))
            conn.close()
        except Exception as error:  # reported by the assertion below
            outcomes.append(f"{type(error).__name__}: {error}")

    threads = [threading.Thread(target=race) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert outcomes == [(expected, [(8,)]), (expected, [(8,)])]


def test_migration_preserves_uncertainty_of_existing_build_lists(
    tmp_path: Path, opened: Callable[..., sqlite3.Connection]
) -> None:
    before = opened(tmp_path, load_migrations()[:7])
    for key in ("ABC-1", "ABC-2"):
        row = (f"{key}-a1", key, *ATTEMPT_ROW[2:5], key, *ATTEMPT_ROW[6:], None, None)
        before.execute(f"INSERT INTO attempt VALUES ({', '.join('?' for _ in row)})", row)
        before.execute(
            "INSERT INTO attempt_metrics (attempt_id, partial) VALUES (?, 0)", (f"{key}-a1",)
        )
    before.execute(
        "INSERT INTO build_run (attempt_id, seq, command, started_at) "
        "VALUES ('ABC-2-a1', 1, 'make', '2026-01-01T00:00:00Z')"
    )
    before.close()
    conn = opened(tmp_path)
    assert conn.execute(
        "SELECT attempt_id, builds_known FROM attempt_metrics ORDER BY attempt_id"
    ).fetchall() == [("ABC-1-a1", 0), ("ABC-2-a1", 1)]
