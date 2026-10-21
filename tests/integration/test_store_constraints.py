import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from orchestrator.adapters.store_sqlite import open_store

ATTEMPT_STATES = [
    "requested",
    "preparing",
    "starting",
    "running",
    "collecting",
    "delivered",
    "handed_to_human",
    "agent_stopped",
    "failed",
    "timed_out",
    "usage_limited",
    "cancelled",
]
TERMINAL_STATES = ATTEMPT_STATES[5:]


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    connection = open_store(tmp_path)
    yield connection
    connection.close()


def insert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", list(row.values()))


def refused(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        insert(conn, table, row)


def attempt(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "ABC-1-a1",
        "session": "ABC-1",
        "attempt": 1,
        "project": "alpha",
        "milestone": "M1",
        "ticket": "ABC-1",
        "situation": "start_ticket",
        "profile": "implement",
        "image": "runner:1",
        "argv_json": '["run"]',
        "state": "requested",
        "request_state_entered_at": "2026-01-01T00:00:00Z",
        "requested_at": "2026-01-01T00:00:01Z",
    }
    return {**row, **overrides}


def transition(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "attempt_id": "ABC-1-a1",
        "seq": 1,
        "from_state": None,
        "to_state": "requested",
        "at": "2026-01-01T00:00:01Z",
    }
    return {**row, **overrides}


def hold(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "ticket": "ABC-1",
        "project": "alpha",
        "reason": "budget_exhausted",
        "held_at": "2026-01-01T00:00:00Z",
        "held_state_entered_at": "2026-01-01T00:00:00Z",
    }
    return {**row, **overrides}


def pause(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "project": "alpha",
        "cause": "manual",
        "since": "2026-01-01T00:00:00Z",
        "until": None,
    }
    return {**row, **overrides}


def decision(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": "d1",
        "project": "alpha",
        "at": "2026-01-01T00:00:00Z",
        "dry_run": 0,
        "snapshot_digest": "abc",
        "phases_json": "{}",
        "actions_json": "[]",
    }
    return {**row, **overrides}


def outbox(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "event": "ticket.held",
        "subject": "ABC-1",
        "severity": "info",
        "payload_json": "{}",
        "created_at": "2026-01-01T00:00:00Z",
    }
    return {**row, **overrides}


def test_a_valid_row_of_each_table_is_accepted(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())
    insert(conn, "attempt_transition", transition())
    insert(conn, "ticket_hold", hold())
    insert(conn, "project_pause", pause())
    insert(conn, "flag", {"name": "kill_switch", "value_json": "true", "updated_at": "t"})
    insert(conn, "decision", decision())
    insert(conn, "notification_outbox", outbox())
    insert(conn, "audit", {"at": "t", "method": "POST", "body_json": '{"a": 1}'})

    stored = conn.execute(
        "SELECT pending_tracker_actions_json, counts_against_budget FROM attempt"
    ).fetchall()
    assert stored == [("[]", 1)]
    assert conn.execute("SELECT attempts, sent_at FROM notification_outbox").fetchall() == [
        (0, None)
    ]


@pytest.mark.parametrize(
    "overrides",
    [
        {"state": "paused"},
        {"situation": "review_ticket"},
        {"attempt": 0},
        {"ticket": None},
        {"argv_json": "not json"},
        {"argv_json": '{"a": "b"}'},
        {"pending_tracker_actions_json": "{"},
        {"pending_tracker_actions_json": '{"a": 1}'},
        {"counts_against_budget": 2},
        {"counts_against_budget": -1},
        {"stop_cause": "crash"},
        {"request_state_entered_at": None},
        {"project": None},
        {"state": "delivered", "ended_at": None},
    ],
    ids=[
        "state",
        "situation",
        "attempt-below-1",
        "ticket-null-for-ticket-situation",
        "argv-not-json",
        "argv-not-array",
        "pending-actions-not-json",
        "pending-actions-not-array",
        "counts-2",
        "counts-minus-1",
        "stop-cause",
        "request-time-null-for-ticket-situation",
        "project-null",
        "terminal-without-end",
    ],
)
def test_attempt_refuses(conn: sqlite3.Connection, overrides: dict[str, Any]) -> None:
    refused(conn, "attempt", attempt(**overrides))


@pytest.mark.parametrize("state", ATTEMPT_STATES)
def test_attempt_accepts_every_attempt_state(conn: sqlite3.Connection, state: str) -> None:
    ended = "2026-01-02T00:00:00Z" if state in TERMINAL_STATES else None

    insert(conn, "attempt", attempt(state=state, ended_at=ended))


@pytest.mark.parametrize("cause", ["timeout", "operator", None])
def test_attempt_accepts_a_stop_cause_or_none(conn: sqlite3.Connection, cause: str | None) -> None:
    insert(conn, "attempt", attempt(stop_cause=cause))


@pytest.mark.parametrize("counts", [0, 1])
def test_attempt_accepts_counting_or_not_against_the_budget(
    conn: sqlite3.Connection, counts: int
) -> None:
    insert(conn, "attempt", attempt(counts_against_budget=counts))


def test_a_publish_session_has_neither_ticket_nor_request_time(conn: sqlite3.Connection) -> None:
    insert(
        conn,
        "attempt",
        attempt(
            id="alpha-m1-publish-a1",
            session="alpha-m1-publish",
            situation="publish_milestone",
            ticket=None,
            request_state_entered_at=None,
        ),
    )


def test_a_second_attempt_with_the_same_number_in_a_session_is_refused(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "attempt", attempt())

    refused(conn, "attempt", attempt(id="other-id"))


def test_the_same_number_in_another_session_is_accepted(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())

    insert(conn, "attempt", attempt(id="ABC-2-a1", session="ABC-2", ticket="ABC-2"))


def test_attempt_has_the_indexes_of_the_active_attempts_and_of_the_retry_budget(
    conn: sqlite3.Connection,
) -> None:
    indexes = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'attempt' "
        "AND sql IS NOT NULL ORDER BY name"
    ).fetchall()

    assert indexes == [
        (
            "attempt_project_state",
            "CREATE INDEX attempt_project_state ON attempt (project, state)",
        ),
        (
            "attempt_ticket_request_state_entered_at",
            "CREATE INDEX attempt_ticket_request_state_entered_at "
            "ON attempt (ticket, request_state_entered_at)",
        ),
    ]


@pytest.mark.parametrize(
    "overrides",
    [
        {"attempt_id": "missing-a1"},
        {"seq": 0},
        {"to_state": "paused"},
        {"to_state": None},
        {"from_state": None, "seq": 2},
    ],
    ids=["missing-attempt", "seq-below-1", "unknown-state", "no-state", "only-first-has-no-from"],
)
def test_attempt_transition_refuses(conn: sqlite3.Connection, overrides: dict[str, Any]) -> None:
    insert(conn, "attempt", attempt())

    refused(conn, "attempt_transition", transition(**overrides))


def test_a_transition_number_is_unique_within_its_attempt(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())
    insert(conn, "attempt_transition", transition())

    refused(conn, "attempt_transition", transition(from_state="requested", to_state="preparing"))


def test_a_later_transition_with_a_from_state_is_accepted(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())

    insert(conn, "attempt_transition", transition(seq=2, from_state="requested", to_state="failed"))


def test_an_attempt_with_transitions_cannot_be_deleted(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())
    insert(conn, "attempt_transition", transition())

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM attempt")


@pytest.mark.parametrize(
    "reason", ["budget_exhausted", "timed_out", "cancelled", "orphan", "publish_failed"]
)
def test_ticket_hold_accepts_each_reason(conn: sqlite3.Connection, reason: str) -> None:
    insert(conn, "ticket_hold", hold(reason=reason))


def test_ticket_hold_refuses_an_unknown_reason(conn: sqlite3.Connection) -> None:
    refused(conn, "ticket_hold", hold(reason="bored"))


def test_ticket_hold_refuses_a_second_hold_on_a_ticket(conn: sqlite3.Connection) -> None:
    insert(conn, "ticket_hold", hold())

    refused(conn, "ticket_hold", hold(reason="orphan"))


@pytest.mark.parametrize(
    "overrides",
    [
        {"cause": "usage_limit", "until": None},
        {"cause": "manual", "until": "2026-01-02T00:00:00Z"},
        {"cause": "other"},
    ],
    ids=["usage-limit-without-until", "manual-with-until", "unknown-cause"],
)
def test_project_pause_refuses(conn: sqlite3.Connection, overrides: dict[str, Any]) -> None:
    refused(conn, "project_pause", pause(**overrides))


def test_project_pause_accepts_a_usage_limit_with_its_reset_time(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "project_pause", pause(cause="usage_limit", until="2026-01-02T00:00:00Z"))


def test_flag_refuses_a_value_that_is_not_json(conn: sqlite3.Connection) -> None:
    refused(conn, "flag", {"name": "kill_switch", "value_json": "tru", "updated_at": "t"})


@pytest.mark.parametrize(
    "overrides",
    [
        {"dry_run": 2},
        {"phases_json": "["},
        {"phases_json": "[]"},
        {"actions_json": "{}"},
        {"actions_json": "["},
    ],
    ids=[
        "dry-run-2",
        "phases-not-json",
        "phases-not-object",
        "actions-not-array",
        "actions-not-json",
    ],
)
def test_decision_refuses(conn: sqlite3.Connection, overrides: dict[str, Any]) -> None:
    refused(conn, "decision", decision(**overrides))


@pytest.mark.parametrize("dry_run", [0, 1])
def test_decision_accepts_a_dry_run_flag_of_0_or_1(conn: sqlite3.Connection, dry_run: int) -> None:
    insert(conn, "decision", decision(dry_run=dry_run))


@pytest.mark.parametrize(
    "overrides",
    [
        {"severity": "fatal"},
        {"payload_json": "["},
        {"payload_json": "[]"},
        {"attempts": -1},
    ],
    ids=["severity", "payload-not-json", "payload-not-object", "attempts-below-0"],
)
def test_notification_outbox_refuses(conn: sqlite3.Connection, overrides: dict[str, Any]) -> None:
    refused(conn, "notification_outbox", outbox(**overrides))


@pytest.mark.parametrize("severity", ["info", "warning", "critical"])
def test_notification_outbox_accepts_each_severity(conn: sqlite3.Connection, severity: str) -> None:
    insert(conn, "notification_outbox", outbox(severity=severity))


def test_notification_outbox_refuses_a_second_event_for_the_same_subject_and_time(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "notification_outbox", outbox())

    refused(conn, "notification_outbox", outbox(severity="critical"))


def test_notification_outbox_accepts_the_same_event_and_subject_at_another_time(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "notification_outbox", outbox())

    insert(conn, "notification_outbox", outbox(created_at="2026-01-01T00:00:01Z"))


def test_audit_refuses_a_body_that_is_not_json(conn: sqlite3.Connection) -> None:
    refused(conn, "audit", {"at": "t", "method": "POST", "body_json": "{"})


def test_audit_accepts_a_reload_without_peer_path_body_or_status(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "audit", {"at": "t", "method": "RELOAD"})


def test_schema_version_refuses_a_negative_version(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE schema_version SET version = -1")
