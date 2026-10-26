import contextlib
import sqlite3
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

DATABASE_FILE = "orchestrator.db"


class StoreError(Exception):
    pass


@dataclass(frozen=True)
class Migration:
    number: int
    name: str
    sql: str

    @property
    def label(self) -> str:
        return f"{self.number:04d}_{self.name}"


def load_migrations(directory: Traversable | None = None) -> tuple[Migration, ...]:
    folder = resources.files(__package__).joinpath("migrations") if directory is None else directory
    found = [
        Migration(int(entry.name[:4]), entry.name[5:-4], entry.read_text(encoding="utf-8"))
        for entry in folder.iterdir()
        if entry.name.endswith(".sql")
    ]
    return tuple(sorted(found, key=lambda migration: migration.number))


def open_store(
    state_dir: Path, migrations: tuple[Migration, ...] | None = None
) -> sqlite3.Connection:
    known = load_migrations() if migrations is None else migrations
    path = state_dir / DATABASE_FILE
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, isolation_level=None)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            _migrate(conn, known)
        except BaseException:
            conn.close()
            raise
    except (sqlite3.Error, OSError) as error:
        raise StoreError(f"cannot open the store {path}: {error}") from error
    return conn


def _migrate(conn: sqlite3.Connection, known: tuple[Migration, ...]) -> None:
    last = known[-1].number if known else 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        current = _current_version(conn)
        if current > last:
            raise StoreError(
                f"the store is at schema version {current}, above the last known migration {last}"
            )
        for migration in known:
            if migration.number > current:
                _apply(conn, migration)
    except BaseException:
        # The failure may already have ended the transaction; keep the original error.
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _current_version(conn: sqlite3.Connection) -> int:
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if has_table is None:
        return 0
    row = conn.execute("SELECT version FROM schema_version").fetchone()
    if row is None:
        raise StoreError("schema_version has no row")
    return int(row[0])


def _apply(conn: sqlite3.Connection, migration: Migration) -> None:
    try:
        pending = ""
        for line in migration.sql.splitlines(keepends=True):
            pending += line
            if sqlite3.complete_statement(pending):
                conn.execute(pending)
                pending = ""
        if pending.strip():
            conn.execute(pending)
        conn.execute("UPDATE schema_version SET version = ?", (migration.number,))
    except sqlite3.Error as error:
        raise StoreError(f"migration {migration.label} failed: {error}") from error
