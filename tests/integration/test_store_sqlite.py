"""What only the SQLite store promises: durability, one transaction, redaction, stored forms."""

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from orchestrator.adapters.store_sqlite import DATABASE_FILE, open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.decision import Action, Decision, EndPause, Severity
from orchestrator.core.model.output import ParsedOutput
from orchestrator.core.model.snapshot import Hold, HoldReason, Pause, PauseCause
from orchestrator.core.model.tracker_actions import PostComment
from orchestrator.core.model.values import Attempt
from orchestrator.core.ports.store import DecisionEntry, NotificationPayload
from orchestrator.redaction import Redactor
from support.fakes import FakeClock
from support.records import (
    ALPHA,
    ALPHA_10,
    BLOCK,
    COMMENT,
    NOW,
    SESSION,
    SUBMIT,
    record,
)

SECRET = "hunter2-token"
NO_REDACTION = Redactor(frozenset(), ())


class InterruptedConnection(sqlite3.Connection):
    """Fails the statement starting with `fail_on`, after the ones before it ran."""

    fail_on = ""

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        if self.fail_on and sql.lstrip().startswith(self.fail_on):
            raise RuntimeError("injected failure")
        return super().execute(sql, parameters)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = open_store(tmp_path)
    yield connection
    connection.close()


@pytest.fixture
def secret_store(conn: sqlite3.Connection, clock: FakeClock) -> SqliteStore:
    return SqliteStore(conn, Redactor(frozenset({SECRET}), ()), clock)


def column(conn: sqlite3.Connection, table: str, name: str) -> Any:
    # Test helper: table and column come from the tests, never from outside.
    [(value,)] = conn.execute(f"SELECT {name} FROM {table}").fetchall()
    return value


def test_an_attempt_with_its_outcome_and_actions_is_there_after_reopening_the_file(
    tmp_path: Path,
) -> None:
    first = open_store(tmp_path)
    delivered = record(state=AttemptState.DELIVERED, pending=(SUBMIT, COMMENT))
    SqliteStore(first, NO_REDACTION, FakeClock()).save_attempt(ALPHA, delivered)
    first.close()

    second = open_store(tmp_path)
    try:
        assert SqliteStore(second, NO_REDACTION, FakeClock()).attempts(ALPHA) == (delivered,)
    finally:
        second.close()


@pytest.mark.parametrize("fail_on", ["INSERT INTO attempt", "COMMIT"])
def test_an_interrupted_write_of_an_outcome_leaves_the_earlier_record_untouched(
    tmp_path: Path, fail_on: str
) -> None:
    setup = open_store(tmp_path)
    earlier = record(state=AttemptState.COLLECTING)
    SqliteStore(setup, NO_REDACTION, FakeClock()).save_attempt(ALPHA, earlier)
    setup.close()
    failing = sqlite3.connect(
        tmp_path / DATABASE_FILE, isolation_level=None, factory=InterruptedConnection
    )
    failing.fail_on = fail_on
    store = SqliteStore(failing, NO_REDACTION, FakeClock())

    with pytest.raises(RuntimeError, match="injected failure"):
        store.save_attempt(ALPHA, record(state=AttemptState.DELIVERED, pending=(SUBMIT, COMMENT)))

    assert not failing.in_transaction
    assert store.attempts(ALPHA) == (earlier,)
    failing.close()


def test_an_interrupted_removal_of_a_pending_action_keeps_it(tmp_path: Path) -> None:
    setup = open_store(tmp_path)
    pending = record(pending=(SUBMIT, COMMENT))
    SqliteStore(setup, NO_REDACTION, FakeClock()).save_attempt(ALPHA, pending)
    setup.close()
    failing = sqlite3.connect(
        tmp_path / DATABASE_FILE, isolation_level=None, factory=InterruptedConnection
    )
    failing.fail_on = "COMMIT"
    store = SqliteStore(failing, NO_REDACTION, FakeClock())

    with pytest.raises(RuntimeError, match="injected failure"):
        store.remove_pending(SESSION, Attempt(1), SUBMIT)

    assert store.attempts(ALPHA) == (pending,)
    failing.close()


def test_the_kill_switch_and_a_pause_survive_a_reopen(tmp_path: Path) -> None:
    pause = Pause(
        cause=PauseCause.USAGE_LIMIT, since=NOW, until=NOW + timedelta(hours=5), reason="limit"
    )
    first = open_store(tmp_path)
    store = SqliteStore(first, NO_REDACTION, FakeClock())
    store.set_kill_switch(True)
    store.set_pause(ALPHA, pause)
    first.close()

    second = open_store(tmp_path)
    try:
        reopened = SqliteStore(second, NO_REDACTION, FakeClock())
        assert reopened.kill_switch() is True
        assert reopened.pause(ALPHA) == pause
    finally:
        second.close()


def test_a_cleared_pause_has_no_row(conn: sqlite3.Connection) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    store.set_pause(ALPHA, Pause(cause=PauseCause.MANUAL, since=NOW))

    store.clear_pause(ALPHA)

    assert conn.execute("SELECT count(*) FROM project_pause").fetchone() == (0,)


def test_the_kill_switch_is_one_flag_row_with_the_time_of_the_change(
    conn: sqlite3.Connection, clock: FakeClock
) -> None:
    store = SqliteStore(conn, NO_REDACTION, clock)
    store.set_kill_switch(True)
    clock.advance(timedelta(minutes=3))

    store.set_kill_switch(False)

    assert conn.execute("SELECT name, value_json, updated_at FROM flag").fetchall() == [
        ("kill_switch", "false", "2026-10-15T12:03:00Z")
    ]


def test_a_time_is_stored_as_rfc_3339_in_utc(conn: sqlite3.Connection) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    paris = timezone(timedelta(hours=2))

    store.set_pause(
        ALPHA,
        Pause(
            cause=PauseCause.MANUAL, since=datetime(2026, 10, 15, 14, 0, 0, 250_000, tzinfo=paris)
        ),
    )

    assert column(conn, "project_pause", "since") == "2026-10-15T12:00:00.250000Z"


def test_the_pending_actions_of_an_attempt_are_stored_in_order_with_their_kind(
    conn: sqlite3.Connection,
) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())

    store.save_attempt(ALPHA, record(pending=(SUBMIT, COMMENT)))

    assert json.loads(column(conn, "attempt", "pending_tracker_actions_json")) == [
        {"kind": "transition", "ticket": "ALPHA-10", "transition": "submit"},
        {"kind": "comment", "issue": "ALPHA-10", "text": "Changes addressed"},
    ]


def test_a_secret_in_an_attempt_is_stored_redacted(
    conn: sqlite3.Connection, secret_store: SqliteStore
) -> None:
    leaky = replace(
        record(
            state=AttemptState.FAILED,
            outcome_reason=f"crashed with {SECRET}",
            pending=(PostComment(issue=ALPHA_10, text=f"see {SECRET}"),),
        ),
        argv=("claude", f"--token={SECRET}"),
        output=ParsedOutput(final_message=f"STOPPED: {SECRET} expired"),
    )

    secret_store.save_attempt(ALPHA, leaky)

    assert conn.execute(
        "SELECT outcome_reason, argv_json, final_message, pending_tracker_actions_json FROM attempt"
    ).fetchall() == [
        (
            "crashed with [redacted]",
            '["claude","--token=[redacted]"]',
            "STOPPED: [redacted] expired",
            '[{"kind":"comment","issue":"ALPHA-10","text":"see [redacted]"}]',
        )
    ]


def test_a_redacted_pending_action_is_removed_by_the_action_as_given(
    secret_store: SqliteStore,
) -> None:
    leaky = PostComment(issue=ALPHA_10, text=f"see {SECRET}")
    secret_store.save_attempt(ALPHA, record(pending=(leaky, SUBMIT)))

    secret_store.remove_pending(SESSION, Attempt(1), leaky)

    [stored] = secret_store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT,)


def test_a_secret_in_a_transition_reason_is_stored_redacted(
    conn: sqlite3.Connection, secret_store: SqliteStore
) -> None:
    secret_store.save_attempt(ALPHA, record())

    secret_store.record_transition(
        SESSION, Attempt(1), AttemptState.REQUESTED, NOW, f"asked with {SECRET}"
    )

    assert column(conn, "attempt_transition", "reason") == "asked with [redacted]"


def test_a_secret_in_a_pause_reason_is_stored_redacted(
    conn: sqlite3.Connection, secret_store: SqliteStore
) -> None:
    secret_store.set_pause(
        ALPHA, Pause(cause=PauseCause.MANUAL, since=NOW, reason=f"key {SECRET} leaked")
    )

    assert column(conn, "project_pause", "reason") == "key [redacted] leaked"


def test_a_secret_in_the_reason_of_a_decision_is_stored_redacted(
    conn: sqlite3.Connection, secret_store: SqliteStore
) -> None:
    decision = Decision(actions=(EndPause(rule="x", reason=f"token {SECRET} expired"),), phases={})

    secret_store.record_decision(
        DecisionEntry(
            id="d1", project=ALPHA, at=NOW, dry_run=False, snapshot_digest="abc", decision=decision
        )
    )

    assert json.loads(column(conn, "decision", "actions_json")) == [
        {"type": "EndPause", "rule": "x", "reason": "token [redacted] expired"}
    ]


def test_a_secret_in_a_notification_is_stored_redacted(
    conn: sqlite3.Connection, secret_store: SqliteStore
) -> None:
    queued = secret_store.enqueue(
        f"event-{SECRET}",
        f"subject-{SECRET}",
        Severity.INFO,
        NotificationPayload(f"say {SECRET}"),
        NOW,
    )
    secret_store.mark_failed(queued.id, f"refused {SECRET}")

    assert conn.execute(
        "SELECT event, subject, payload_json, last_error FROM notification_outbox"
    ).fetchall() == [
        (
            "event-[redacted]",
            "subject-[redacted]",
            '{"message":"say [redacted]"}',
            "refused [redacted]",
        )
    ]
    assert queued.payload == NotificationPayload("say [redacted]")


def test_a_hold_is_stored_with_its_project_and_times(conn: sqlite3.Connection) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())

    store.put_hold(
        ALPHA,
        Hold(ticket=ALPHA_10, reason=HoldReason.ORPHAN, held_at=NOW, held_state_entered_at=NOW),
    )

    assert conn.execute("SELECT * FROM ticket_hold").fetchall() == [
        ("ALPHA-10", "alpha", "orphan", "2026-10-15T12:00:00Z", "2026-10-15T12:00:00Z")
    ]


def test_a_stored_decision_of_an_unknown_kind_is_refused_on_read(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO decision"
        " (id, project, at, dry_run, snapshot_digest, phases_json, actions_json)"
        " VALUES ('d1', 'alpha', '2026-10-15T12:00:00Z', 0, 'abc', '{}', ?)",
        (json.dumps([{"type": "Teleport", "rule": "x", "reason": "y"}]),),
    )

    with pytest.raises(ValueError, match="unknown stored action 'Teleport'"):
        SqliteStore(conn, NO_REDACTION, FakeClock()).decisions(ALPHA)


def test_a_decision_of_a_kind_the_core_does_not_know_is_refused_on_write(
    conn: sqlite3.Connection,
) -> None:
    class Foreign(Action):
        pass

    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    entry = DecisionEntry(
        id="d1",
        project=ALPHA,
        at=NOW,
        dry_run=False,
        snapshot_digest="abc",
        decision=Decision(actions=(Foreign(rule="x", reason="y"),), phases={}),
    )

    with pytest.raises(ValueError, match="no stored form for the action Foreign"):
        store.record_decision(entry)


def test_a_tracker_action_of_each_kind_is_read_back(conn: sqlite3.Connection) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())

    store.save_attempt(ALPHA, record(pending=(BLOCK, COMMENT)))

    [stored] = store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (BLOCK, COMMENT)
