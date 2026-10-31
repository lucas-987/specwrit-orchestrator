import sqlite3
from collections.abc import Callable, Iterator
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
    # Test helper: the keys come from the tests, never from outside.
    columns = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", list(row.values()))


def refused(conn: sqlite3.Connection, table: str, row: dict[str, Any], message: str) -> None:
    with pytest.raises(sqlite3.IntegrityError) as raised:
        insert(conn, table, row)
    assert str(raised.value) == message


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


def metrics(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"attempt_id": "ABC-1-a1", "partial": 0}
    return {**row, **overrides}


def build(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "attempt_id": "ABC-1-a1",
        "seq": 1,
        "command": "make build",
        "started_at": "2026-01-01T00:00:02Z",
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
    insert(conn, "attempt_metrics", metrics())
    insert(conn, "build_run", build())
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
    ("overrides", "message"),
    [
        ({"state": "paused"}, "CHECK constraint failed: attempt_state_known"),
        ({"situation": "review_ticket"}, "CHECK constraint failed: attempt_situation_known"),
        ({"attempt": 0}, "CHECK constraint failed: attempt_number_from_one"),
        ({"argv_json": "not json"}, "CHECK constraint failed: attempt_argv_is_array"),
        ({"argv_json": '{"a": "b"}'}, "CHECK constraint failed: attempt_argv_is_array"),
        (
            {"pending_tracker_actions_json": "{"},
            "CHECK constraint failed: attempt_pending_actions_is_array",
        ),
        (
            {"pending_tracker_actions_json": '{"a": 1}'},
            "CHECK constraint failed: attempt_pending_actions_is_array",
        ),
        ({"counts_against_budget": 2}, "CHECK constraint failed: attempt_counts_is_boolean"),
        ({"counts_against_budget": -1}, "CHECK constraint failed: attempt_counts_is_boolean"),
        ({"stop_cause": "crash"}, "CHECK constraint failed: attempt_stop_cause_known"),
        ({"project": None}, "NOT NULL constraint failed: attempt.project"),
        (
            {"state": "delivered", "ended_at": None},
            "CHECK constraint failed: attempt_terminal_has_end",
        ),
    ],
    ids=[
        "state",
        "situation",
        "attempt-below-1",
        "argv-not-json",
        "argv-not-array",
        "pending-actions-not-json",
        "pending-actions-not-array",
        "counts-2",
        "counts-minus-1",
        "stop-cause",
        "project-null",
        "terminal-without-end",
    ],
)
def test_attempt_refuses(conn: sqlite3.Connection, overrides: dict[str, Any], message: str) -> None:
    refused(conn, "attempt", attempt(**overrides), message)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"ticket": None}, "CHECK constraint failed: attempt_ticket_set"),
        (
            {"request_state_entered_at": None},
            "CHECK constraint failed: attempt_request_time_set",
        ),
    ],
    ids=["ticket-null", "request-time-null"],
)
@pytest.mark.parametrize("situation", ["start_ticket", "resume_ticket", "address_review"])
def test_a_ticket_session_needs_its_ticket_and_request_time(
    conn: sqlite3.Connection, situation: str, overrides: dict[str, Any], message: str
) -> None:
    refused(conn, "attempt", attempt(situation=situation, **overrides), message)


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


@pytest.mark.parametrize(
    "situation", ["start_ticket", "resume_ticket", "address_review", "publish_milestone"]
)
def test_attempt_accepts_every_situation(conn: sqlite3.Connection, situation: str) -> None:
    insert(conn, "attempt", attempt(situation=situation))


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

    refused(
        conn,
        "attempt",
        attempt(id="other-id"),
        "UNIQUE constraint failed: attempt.session, attempt.attempt",
    )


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
    ("overrides", "message"),
    [
        ({"attempt_id": "missing-a1"}, "FOREIGN KEY constraint failed"),
        ({"seq": 0}, "CHECK constraint failed: transition_seq_from_one"),
        ({"to_state": "paused"}, "CHECK constraint failed: transition_to_state_known"),
        ({"to_state": None}, "NOT NULL constraint failed: attempt_transition.to_state"),
        (
            {"from_state": None, "seq": 2},
            "CHECK constraint failed: transition_only_first_has_no_from",
        ),
        (
            {"from_state": "bogus", "seq": 2},
            "CHECK constraint failed: transition_from_state_known",
        ),
    ],
    ids=[
        "missing-attempt",
        "seq-below-1",
        "unknown-state",
        "no-state",
        "only-first-has-no-from",
        "unknown-from-state",
    ],
)
def test_attempt_transition_refuses(
    conn: sqlite3.Connection, overrides: dict[str, Any], message: str
) -> None:
    insert(conn, "attempt", attempt())

    refused(conn, "attempt_transition", transition(**overrides), message)


def test_a_transition_number_is_unique_within_its_attempt(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())
    insert(conn, "attempt_transition", transition())

    refused(
        conn,
        "attempt_transition",
        transition(from_state="requested", to_state="preparing"),
        "UNIQUE constraint failed: attempt_transition.attempt_id, attempt_transition.seq",
    )


def test_a_later_transition_with_a_from_state_is_accepted(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())

    insert(conn, "attempt_transition", transition(seq=2, from_state="requested", to_state="failed"))


def test_an_attempt_with_transitions_cannot_be_deleted(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())
    insert(conn, "attempt_transition", transition())

    with pytest.raises(sqlite3.IntegrityError) as raised:
        conn.execute("DELETE FROM attempt")

    assert str(raised.value) == "FOREIGN KEY constraint failed"


@pytest.mark.parametrize(
    "reason",
    ["budget_exhausted", "timed_out", "cancelled", "orphan", "publish_failed", "action_refused"],
)
def test_ticket_hold_accepts_each_reason(conn: sqlite3.Connection, reason: str) -> None:
    insert(conn, "ticket_hold", hold(reason=reason))


def test_ticket_hold_refuses_an_unknown_reason(conn: sqlite3.Connection) -> None:
    refused(conn, "ticket_hold", hold(reason="bored"), "CHECK constraint failed: hold_reason_known")


def test_ticket_hold_refuses_a_second_hold_on_a_ticket(conn: sqlite3.Connection) -> None:
    insert(conn, "ticket_hold", hold())

    refused(
        conn,
        "ticket_hold",
        hold(reason="orphan"),
        "UNIQUE constraint failed: ticket_hold.ticket",
    )


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {"cause": "usage_limit", "until": None},
            "CHECK constraint failed: pause_until_matches_cause",
        ),
        (
            {"cause": "manual", "until": "2026-01-02T00:00:00Z"},
            "CHECK constraint failed: pause_until_matches_cause",
        ),
        ({"cause": "other"}, "CHECK constraint failed: pause_cause_known"),
    ],
    ids=["usage-limit-without-until", "manual-with-until", "unknown-cause"],
)
def test_project_pause_refuses(
    conn: sqlite3.Connection, overrides: dict[str, Any], message: str
) -> None:
    refused(conn, "project_pause", pause(**overrides), message)


def test_project_pause_accepts_a_usage_limit_with_its_reset_time(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "project_pause", pause(cause="usage_limit", until="2026-01-02T00:00:00Z"))


def test_flag_refuses_a_value_that_is_not_json(conn: sqlite3.Connection) -> None:
    refused(
        conn,
        "flag",
        {"name": "kill_switch", "value_json": "tru", "updated_at": "t"},
        "CHECK constraint failed: flag_value_is_json",
    )


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"dry_run": 2}, "CHECK constraint failed: decision_dry_run_is_boolean"),
        ({"phases_json": "["}, "CHECK constraint failed: decision_phases_is_object"),
        ({"phases_json": "[]"}, "CHECK constraint failed: decision_phases_is_object"),
        ({"actions_json": "{}"}, "CHECK constraint failed: decision_actions_is_array"),
        ({"actions_json": "["}, "CHECK constraint failed: decision_actions_is_array"),
    ],
    ids=[
        "dry-run-2",
        "phases-not-json",
        "phases-not-object",
        "actions-not-array",
        "actions-not-json",
    ],
)
def test_decision_refuses(
    conn: sqlite3.Connection, overrides: dict[str, Any], message: str
) -> None:
    refused(conn, "decision", decision(**overrides), message)


@pytest.mark.parametrize("dry_run", [0, 1])
def test_decision_accepts_a_dry_run_flag_of_0_or_1(conn: sqlite3.Connection, dry_run: int) -> None:
    insert(conn, "decision", decision(dry_run=dry_run))


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"severity": "fatal"}, "CHECK constraint failed: outbox_severity_known"),
        ({"payload_json": "["}, "CHECK constraint failed: outbox_payload_is_object"),
        ({"payload_json": "[]"}, "CHECK constraint failed: outbox_payload_is_object"),
        ({"attempts": -1}, "CHECK constraint failed: outbox_attempts_not_negative"),
    ],
    ids=["severity", "payload-not-json", "payload-not-object", "attempts-below-0"],
)
def test_notification_outbox_refuses(
    conn: sqlite3.Connection, overrides: dict[str, Any], message: str
) -> None:
    refused(conn, "notification_outbox", outbox(**overrides), message)


@pytest.mark.parametrize("severity", ["info", "warning", "critical"])
def test_notification_outbox_accepts_each_severity(conn: sqlite3.Connection, severity: str) -> None:
    insert(conn, "notification_outbox", outbox(severity=severity))


def test_notification_outbox_refuses_a_second_event_for_the_same_subject_and_time(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "notification_outbox", outbox())

    refused(
        conn,
        "notification_outbox",
        outbox(severity="critical"),
        "UNIQUE constraint failed: "
        "notification_outbox.event, notification_outbox.subject, notification_outbox.created_at",
    )


def test_notification_outbox_accepts_the_same_event_and_subject_at_another_time(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "notification_outbox", outbox())

    insert(conn, "notification_outbox", outbox(created_at="2026-01-01T00:00:01Z"))


def test_audit_refuses_a_body_that_is_not_json(conn: sqlite3.Connection) -> None:
    refused(
        conn,
        "audit",
        {"at": "t", "method": "POST", "body_json": "{"},
        "CHECK constraint failed: audit_body_is_json",
    )


def test_audit_accepts_a_reload_without_peer_path_body_or_status(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "audit", {"at": "t", "method": "RELOAD"})


def test_schema_version_refuses_a_negative_version(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError) as raised:
        conn.execute("UPDATE schema_version SET version = -1")

    assert str(raised.value) == "CHECK constraint failed: schema_version_not_negative"


def test_a_metrics_row_with_nothing_measured_keeps_unknown_figures_null_and_takes_defaults(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "attempt", attempt())

    insert(conn, "attempt_metrics", metrics())

    assert conn.execute("SELECT * FROM attempt_metrics").fetchall() == [
        ("ABC-1-a1", 0, None, None, None, None, None, None, None, None, None, None, None,
         "{}", "{}", 0, 1)
    ]  # fmt: skip


def test_a_build_without_result_keeps_its_duration_and_success_null(
    conn: sqlite3.Connection,
) -> None:
    insert(conn, "attempt", attempt())

    insert(conn, "build_run", build())

    assert conn.execute("SELECT * FROM build_run").fetchall() == [
        ("ABC-1-a1", 1, "make build", "2026-01-01T00:00:02Z", None, None)
    ]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"partial": 2}, "CHECK constraint failed: metrics_partial_is_boolean"),
        ({"partial": None}, "NOT NULL constraint failed: attempt_metrics.partial"),
        ({"queue_wait_s": -0.5}, "CHECK constraint failed: metrics_queue_wait_not_negative"),
        (
            {"prepare_duration_s": -0.5},
            "CHECK constraint failed: metrics_prepare_duration_not_negative",
        ),
        (
            {"sidecar_ready_duration_s": -0.5},
            "CHECK constraint failed: metrics_sidecar_ready_duration_not_negative",
        ),
        ({"wall_time_s": -0.5}, "CHECK constraint failed: metrics_wall_time_not_negative"),
        ({"api_time_s": -0.5}, "CHECK constraint failed: metrics_api_time_not_negative"),
        ({"input_tokens": -1}, "CHECK constraint failed: metrics_input_tokens_not_negative"),
        ({"output_tokens": -1}, "CHECK constraint failed: metrics_output_tokens_not_negative"),
        (
            {"cache_read_tokens": -1},
            "CHECK constraint failed: metrics_cache_read_tokens_not_negative",
        ),
        (
            {"cache_creation_tokens": -1},
            "CHECK constraint failed: metrics_cache_creation_tokens_not_negative",
        ),
        ({"turns": -1}, "CHECK constraint failed: metrics_turns_not_negative"),
        ({"cost": -0.01}, "CHECK constraint failed: metrics_cost_not_negative"),
        ({"skipped_lines": -1}, "CHECK constraint failed: metrics_skipped_lines_not_negative"),
        ({"skipped_lines": None}, "NOT NULL constraint failed: attempt_metrics.skipped_lines"),
        ({"tool_calls_json": "[]"}, "CHECK constraint failed: metrics_tool_calls_is_object"),
        ({"tool_calls_json": "{"}, "CHECK constraint failed: metrics_tool_calls_is_object"),
        (
            {"usage_windows_json": "not json"},
            "CHECK constraint failed: metrics_usage_windows_is_object",
        ),
        (
            {"usage_windows_json": "[1]"},
            "CHECK constraint failed: metrics_usage_windows_is_object",
        ),
    ],
    ids=[
        "partial-2",
        "partial-null",
        "queue-wait-negative",
        "prepare-negative",
        "sidecar-ready-negative",
        "wall-time-negative",
        "api-time-negative",
        "input-tokens-negative",
        "output-tokens-negative",
        "cache-read-negative",
        "cache-creation-negative",
        "turns-negative",
        "cost-negative",
        "skipped-lines-negative",
        "skipped-lines-null",
        "tool-calls-array",
        "tool-calls-not-json",
        "usage-windows-not-json",
        "usage-windows-array",
    ],
)
def test_attempt_metrics_refuses(
    conn: sqlite3.Connection, overrides: dict[str, Any], message: str
) -> None:
    insert(conn, "attempt", attempt())

    refused(conn, "attempt_metrics", metrics(**overrides), message)


@pytest.mark.parametrize(
    "overrides",
    [
        {"queue_wait_s": 0, "prepare_duration_s": 0, "sidecar_ready_duration_s": 0},
        {"wall_time_s": 0, "api_time_s": 0, "cost": 0},
        {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "turns": 0},
        {"cache_creation_tokens": 0, "skipped_lines": 0, "partial": 1},
    ],
    ids=["queue-prepare-sidecar", "wall-api-cost", "tokens-turns", "cache-creation-skipped"],
)
def test_attempt_metrics_accepts_zero_figures(
    conn: sqlite3.Connection, overrides: dict[str, Any]
) -> None:
    insert(conn, "attempt", attempt())

    insert(conn, "attempt_metrics", metrics(**overrides))


def test_metrics_of_an_unknown_attempt_are_refused_by_the_foreign_key(
    conn: sqlite3.Connection,
) -> None:
    refused(conn, "attempt_metrics", metrics(), "FOREIGN KEY constraint failed")


def test_an_attempt_has_one_metrics_row(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())
    insert(conn, "attempt_metrics", metrics())

    refused(
        conn,
        "attempt_metrics",
        metrics(),
        "UNIQUE constraint failed: attempt_metrics.attempt_id",
    )


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"seq": 0}, "CHECK constraint failed: build_seq_from_one"),
        ({"succeeded": 2}, "CHECK constraint failed: build_succeeded_is_boolean"),
        ({"duration_s": -1.0}, "CHECK constraint failed: build_duration_not_negative"),
        ({"command": None}, "NOT NULL constraint failed: build_run.command"),
        ({"started_at": None}, "NOT NULL constraint failed: build_run.started_at"),
    ],
    ids=["seq-0", "succeeded-2", "duration-negative", "command-null", "started-at-null"],
)
def test_build_run_refuses(
    conn: sqlite3.Connection, overrides: dict[str, Any], message: str
) -> None:
    insert(conn, "attempt", attempt())

    refused(conn, "build_run", build(**overrides), message)


def test_a_build_number_is_unique_within_its_attempt(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())
    insert(conn, "build_run", build())

    refused(
        conn,
        "build_run",
        build(command="make test"),
        "UNIQUE constraint failed: build_run.attempt_id, build_run.seq",
    )


def test_a_build_of_an_unknown_attempt_is_refused_by_the_foreign_key(
    conn: sqlite3.Connection,
) -> None:
    refused(conn, "build_run", build(), "FOREIGN KEY constraint failed")


def test_a_build_with_a_result_is_accepted(conn: sqlite3.Connection) -> None:
    insert(conn, "attempt", attempt())

    insert(conn, "build_run", build(duration_s=0, succeeded=0))
    insert(conn, "build_run", build(seq=2, duration_s=12.5, succeeded=1))


@pytest.mark.parametrize(
    ("table", "row"), [("attempt_metrics", metrics), ("build_run", build)], ids=["metrics", "build"]
)
def test_an_attempt_with_metrics_or_builds_cannot_be_deleted(
    conn: sqlite3.Connection, table: str, row: Callable[[], dict[str, Any]]
) -> None:
    insert(conn, "attempt", attempt())
    insert(conn, table, row())

    with pytest.raises(sqlite3.IntegrityError) as raised:
        conn.execute("DELETE FROM attempt")

    assert str(raised.value) == "FOREIGN KEY constraint failed"
