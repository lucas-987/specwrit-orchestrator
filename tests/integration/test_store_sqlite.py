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
from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import (
    Action,
    Decision,
    EndPause,
    Notify,
    Severity,
    StartSession,
)
from orchestrator.core.model.metrics import AttemptMetrics, AttemptWithMetrics, BuildRun
from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice, UsageWindow
from orchestrator.core.model.snapshot import Hold, HoldReason, Pause, PauseCause
from orchestrator.core.model.tracker_actions import CommentKind, PostComment
from orchestrator.core.model.values import Attempt, Milestone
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
COMMENT_LEGACY = {
    "kind": "comment",
    "issue": "ALPHA-10",
    "comment_kind": "review_replies",
    "text": "Changes addressed",
}
COMMENT_STORED = {
    "kind": "comment",
    "issue": "ALPHA-10",
    "comment_kind": "review_replies",
    "text": "Changes addressed",
    "refusals": 0,
    "last_refusal": None,
}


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


def test_the_usage_limit_of_an_attempt_is_there_after_reopening_the_file(tmp_path: Path) -> None:
    first = open_store(tmp_path)
    limited = replace(
        record(state=AttemptState.COLLECTING),
        output=ParsedOutput(
            usage_limit=UsageLimitNotice(
                message="5-hour limit reached", reset_at=NOW + timedelta(hours=5)
            )
        ),
    )
    SqliteStore(first, NO_REDACTION, FakeClock()).save_attempt(ALPHA, limited)
    first.close()

    second = open_store(tmp_path)
    try:
        assert SqliteStore(second, NO_REDACTION, FakeClock()).attempts(ALPHA) == (limited,)
    finally:
        second.close()


def test_a_secret_in_a_usage_limit_message_is_stored_redacted(
    conn: sqlite3.Connection, secret_store: SqliteStore
) -> None:
    leaky = replace(
        record(state=AttemptState.COLLECTING),
        output=ParsedOutput(usage_limit=UsageLimitNotice(message=f"limit for {SECRET}")),
    )

    secret_store.save_attempt(ALPHA, leaky)

    assert conn.execute(
        "SELECT usage_limit_message, usage_limit_reset_at FROM attempt"
    ).fetchall() == [("limit for [redacted]", None)]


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
        {"kind": "transition", "ticket": "ALPHA-10", "transition": "submit", "refusals": 0},
        COMMENT_STORED,
    ]


def test_the_refusals_of_a_pending_move_are_stored_with_it(conn: sqlite3.Connection) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    store.save_attempt(ALPHA, record(pending=(SUBMIT, COMMENT)))

    store.record_tracker_refusal(SESSION, Attempt(1), SUBMIT)

    assert json.loads(column(conn, "attempt", "pending_tracker_actions_json")) == [
        {"kind": "transition", "ticket": "ALPHA-10", "transition": "submit", "refusals": 1},
        COMMENT_STORED,
    ]


def test_the_refusals_of_a_pending_move_survive_a_reopen_of_the_store(tmp_path: Path) -> None:
    first = open_store(tmp_path)
    store = SqliteStore(first, NO_REDACTION, FakeClock())
    store.save_attempt(ALPHA, record(pending=(SUBMIT,)))
    store.record_tracker_refusal(SESSION, Attempt(1), SUBMIT)
    store.record_tracker_refusal(SESSION, Attempt(1), replace(SUBMIT, refusals=1))
    first.close()

    second = open_store(tmp_path)
    [stored] = SqliteStore(second, NO_REDACTION, FakeClock()).attempts(ALPHA)
    second.close()

    assert stored.pending_tracker_actions == (replace(SUBMIT, refusals=2),)


def test_a_move_stored_without_a_count_is_found_by_the_move_with_none_and_counted(
    conn: sqlite3.Connection,
) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    store.save_attempt(ALPHA, record(pending=(SUBMIT, COMMENT)))
    legacy = json.dumps(
        [
            {"kind": "transition", "ticket": "ALPHA-10", "transition": "submit"},
            {
                "kind": "comment",
                "issue": "ALPHA-10",
                "comment_kind": "review_replies",
                "text": "Changes addressed",
            },
        ]
    )
    conn.execute("UPDATE attempt SET pending_tracker_actions_json = ?", (legacy,))

    store.record_tracker_refusal(SESSION, Attempt(1), SUBMIT)

    assert json.loads(column(conn, "attempt", "pending_tracker_actions_json")) == [
        {"kind": "transition", "ticket": "ALPHA-10", "transition": "submit", "refusals": 1},
        {
            "kind": "comment",
            "issue": "ALPHA-10",
            "comment_kind": "review_replies",
            "text": "Changes addressed",
        },
    ]


def test_a_move_stored_without_a_count_is_removed_by_the_move_with_none(
    conn: sqlite3.Connection,
) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    store.save_attempt(ALPHA, record(pending=(SUBMIT, COMMENT)))
    legacy = json.dumps(
        [
            {"kind": "transition", "ticket": "ALPHA-10", "transition": "submit"},
            {
                "kind": "comment",
                "issue": "ALPHA-10",
                "comment_kind": "review_replies",
                "text": "Changes addressed",
            },
        ]
    )
    conn.execute("UPDATE attempt SET pending_tracker_actions_json = ?", (legacy,))

    store.remove_pending(SESSION, Attempt(1), SUBMIT)

    assert json.loads(column(conn, "attempt", "pending_tracker_actions_json")) == [
        {
            "kind": "comment",
            "issue": "ALPHA-10",
            "comment_kind": "review_replies",
            "text": "Changes addressed",
        },
    ]


def test_the_refusals_of_a_pending_comment_and_the_last_status_are_stored_with_it(
    conn: sqlite3.Connection,
) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    store.save_attempt(ALPHA, record(pending=(SUBMIT, COMMENT)))

    store.record_tracker_refusal(SESSION, Attempt(1), COMMENT, 403)
    store.record_tracker_refusal(
        SESSION, Attempt(1), replace(COMMENT, refusals=1, last_refusal=403), 404
    )

    assert json.loads(column(conn, "attempt", "pending_tracker_actions_json")) == [
        {"kind": "transition", "ticket": "ALPHA-10", "transition": "submit", "refusals": 0},
        COMMENT_STORED | {"refusals": 2, "last_refusal": 404},
    ]


def test_a_comment_stored_without_a_count_is_found_by_the_comment_with_none_and_counted(
    conn: sqlite3.Connection,
) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    store.save_attempt(ALPHA, record(pending=(COMMENT,)))
    legacy = json.dumps(
        [
            {
                "kind": "comment",
                "issue": "ALPHA-10",
                "comment_kind": "review_replies",
                "text": "Changes addressed",
            }
        ]
    )
    conn.execute("UPDATE attempt SET pending_tracker_actions_json = ?", (legacy,))

    store.record_tracker_refusal(SESSION, Attempt(1), COMMENT, 410)

    assert json.loads(column(conn, "attempt", "pending_tracker_actions_json")) == [
        COMMENT_STORED | {"refusals": 1, "last_refusal": 410}
    ]


def test_a_comment_stored_without_a_count_is_removed_by_the_comment_with_none(
    conn: sqlite3.Connection,
) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    store.save_attempt(ALPHA, record(pending=(COMMENT, SUBMIT)))
    legacy = json.dumps(
        [
            {
                "kind": "comment",
                "issue": "ALPHA-10",
                "comment_kind": "review_replies",
                "text": "Changes addressed",
            },
            {"kind": "transition", "ticket": "ALPHA-10", "transition": "submit", "refusals": 0},
        ]
    )
    conn.execute("UPDATE attempt SET pending_tracker_actions_json = ?", (legacy,))

    store.remove_pending(SESSION, Attempt(1), COMMENT)

    assert json.loads(column(conn, "attempt", "pending_tracker_actions_json")) == [
        {"kind": "transition", "ticket": "ALPHA-10", "transition": "submit", "refusals": 0}
    ]


def test_a_secret_in_an_attempt_is_stored_redacted(
    conn: sqlite3.Connection, secret_store: SqliteStore
) -> None:
    leaky = replace(
        record(
            state=AttemptState.FAILED,
            outcome_reason=f"crashed with {SECRET}",
            pending=(PostComment(issue=ALPHA_10, kind=CommentKind.RESUMED, text=f"see {SECRET}"),),
        ),
        profile=f"p-{SECRET}",
        image=f"img-{SECRET}",
        argv=("claude", f"--token={SECRET}"),
        output=ParsedOutput(final_message=f"STOPPED: {SECRET} expired"),
    )

    secret_store.save_attempt(ALPHA, leaky)

    assert conn.execute(
        "SELECT profile, image, outcome_reason, argv_json, final_message,"
        " pending_tracker_actions_json FROM attempt"
    ).fetchall() == [
        (
            "p-[redacted]",
            "img-[redacted]",
            "crashed with [redacted]",
            '["claude","--token=[redacted]"]',
            "STOPPED: [redacted] expired",
            '[{"kind":"comment","issue":"ALPHA-10","comment_kind":"resumed",'
            '"text":"see [redacted]","refusals":0,"last_refusal":null}]',
        )
    ]


def test_a_redacted_pending_action_is_removed_by_the_action_as_given(
    secret_store: SqliteStore,
) -> None:
    leaky = PostComment(issue=ALPHA_10, kind=CommentKind.RESUMED, text=f"see {SECRET}")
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


@pytest.mark.parametrize(
    ("action", "stored"),
    [
        pytest.param(
            Notify(
                rule="n",
                reason="r",
                event="e",
                severity=Severity.INFO,
                subject="s",
                one_time=False,
                message=f"say {SECRET}",
            ),
            ("message", "say [redacted]"),
            id="notify-message",
        ),
        pytest.param(
            StartSession(
                rule="ticket.start",
                reason="r",
                situation=Situation.START_TICKET,
                ticket=ALPHA_10,
                milestone=Milestone("M1"),
                session=SESSION,
                attempt=Attempt(1),
                profile="work",
                argv=("claude", f"--token={SECRET}"),
                prepare=(),
                timeout=timedelta(minutes=1),
                tracker_actions=(),
            ),
            ("argv", ["claude", "--token=[redacted]"]),
            id="start-session-argv",
        ),
    ],
)
def test_a_secret_in_a_notification_message_or_a_start_command_of_a_decision_is_stored_redacted(
    conn: sqlite3.Connection,
    secret_store: SqliteStore,
    action: Notify | StartSession,
    stored: tuple[str, object],
) -> None:
    secret_store.record_decision(
        DecisionEntry(
            id="d1",
            project=ALPHA,
            at=NOW,
            dry_run=False,
            snapshot_digest="abc",
            decision=Decision(actions=(action,), phases={}),
        )
    )

    [entry] = json.loads(column(conn, "decision", "actions_json"))
    field, expected = stored
    assert entry[field] == expected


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


def test_a_sent_notification_is_stored_with_the_time_it_was_sent(conn: sqlite3.Connection) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    store.enqueue("e", "s", Severity.INFO, NotificationPayload("m"), NOW)

    store.mark_sent(1, NOW + timedelta(seconds=2))

    assert column(conn, "notification_outbox", "sent_at") == "2026-10-15T12:00:02Z"


def test_a_write_against_a_file_locked_by_another_connection_fails_and_stores_nothing(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    other = sqlite3.connect(tmp_path / DATABASE_FILE, isolation_level=None, timeout=0)
    try:
        other.execute("BEGIN IMMEDIATE")
        store = SqliteStore(conn, NO_REDACTION, FakeClock())

        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            store.save_attempt(ALPHA, record())

        other.execute("ROLLBACK")
    finally:
        other.close()
    assert store.attempts(ALPHA) == ()


@pytest.mark.parametrize(
    "pause",
    [
        Pause(cause=PauseCause.MANUAL, since=NOW, until=NOW + timedelta(hours=1)),
        Pause(cause=PauseCause.USAGE_LIMIT, since=NOW),
    ],
    ids=["manual-with-end", "usage-limit-without-end"],
)
def test_a_pause_whose_end_does_not_match_its_cause_is_refused(
    conn: sqlite3.Connection, pause: Pause
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="pause_until_matches_cause"):
        SqliteStore(conn, NO_REDACTION, FakeClock()).set_pause(ALPHA, pause)


def test_a_notification_repeated_for_the_same_event_subject_and_time_is_refused(
    conn: sqlite3.Connection,
) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    store.enqueue("e", "s", Severity.INFO, NotificationPayload("m"), NOW)

    with pytest.raises(
        sqlite3.IntegrityError, match="UNIQUE constraint failed: notification_outbox"
    ):
        store.enqueue("e", "s", Severity.INFO, NotificationPayload("m"), NOW)


def test_a_hold_is_stored_with_its_project_and_times(conn: sqlite3.Connection) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())

    store.put_hold(
        ALPHA,
        Hold(ticket=ALPHA_10, reason=HoldReason.ORPHAN, held_at=NOW, held_state_entered_at=NOW),
    )

    assert conn.execute("SELECT * FROM ticket_hold").fetchall() == [
        ("ALPHA-10", "alpha", "orphan", "2026-10-15T12:00:00Z", "2026-10-15T12:00:00Z")
    ]


def test_a_release_is_stored_with_its_project_and_its_time(conn: sqlite3.Connection) -> None:
    store = SqliteStore(conn, NO_REDACTION, FakeClock())

    store.put_release(ALPHA, ALPHA_10, NOW)

    assert conn.execute("SELECT * FROM ticket_release").fetchall() == [
        ("ALPHA-10", "alpha", "2026-10-15T12:00:00Z")
    ]


def test_the_release_of_a_ticket_survives_a_reopen(tmp_path: Path) -> None:
    first = open_store(tmp_path)
    SqliteStore(first, NO_REDACTION, FakeClock()).put_release(ALPHA, ALPHA_10, NOW)
    first.close()

    second = open_store(tmp_path)
    try:
        assert SqliteStore(second, NO_REDACTION, FakeClock()).releases(ALPHA) == {ALPHA_10: NOW}
    finally:
        second.close()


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


def test_a_build_command_holding_a_secret_is_stored_redacted(
    conn: sqlite3.Connection, secret_store: SqliteStore
) -> None:
    secret_store.save_attempt(ALPHA, record(state=AttemptState.DELIVERED))

    secret_store.save_metrics(
        SESSION,
        Attempt(1),
        AttemptMetrics(
            partial=False,
            builds=(BuildRun(seq=1, command=f"make deploy TOKEN={SECRET}", started_at=NOW),),
        ),
    )

    assert conn.execute("SELECT command FROM build_run").fetchall() == [
        ("make deploy TOKEN=[redacted]",)
    ]


def test_a_secret_in_a_tool_name_or_a_usage_window_name_is_stored_redacted(
    conn: sqlite3.Connection, secret_store: SqliteStore
) -> None:
    secret_store.save_attempt(ALPHA, record(state=AttemptState.DELIVERED))

    secret_store.save_metrics(
        SESSION,
        Attempt(1),
        AttemptMetrics(
            partial=False,
            tool_calls={f"mcp__{SECRET}__run": 3},
            usage_windows={f"w-{SECRET}": UsageWindow(utilization=0.5, resets_at=NOW)},
        ),
    )

    assert conn.execute(
        "SELECT tool_calls_json, usage_windows_json FROM attempt_metrics"
    ).fetchall() == [
        (
            '{"mcp__[redacted]__run":3}',
            '{"w-[redacted]":{"utilization":0.5,"resets_at":"2026-10-15T12:00:00Z"}}',
        )
    ]


def test_metrics_are_stored_in_the_columns_of_the_table_with_unknown_figures_null(
    conn: sqlite3.Connection, secret_store: SqliteStore
) -> None:
    secret_store.save_attempt(ALPHA, record(state=AttemptState.DELIVERED))

    secret_store.save_metrics(
        SESSION,
        Attempt(1),
        AttemptMetrics(
            partial=True,
            wall_time_s=30.5,
            input_tokens=7,
            skipped_lines=2,
            builds=(
                BuildRun(seq=1, command="make", started_at=NOW, duration_s=4.5, succeeded=False),
                BuildRun(seq=2, command="make test", started_at=NOW + timedelta(seconds=9)),
            ),
        ),
    )

    assert conn.execute("SELECT * FROM attempt_metrics").fetchall() == [
        ("ALPHA-10-a1", 1, None, None, None, 30.5, None, 7, None, None, None, None, None,
         "{}", "{}", 2, 1)
    ]  # fmt: skip
    assert conn.execute("SELECT * FROM build_run ORDER BY seq").fetchall() == [
        ("ALPHA-10-a1", 1, "make", "2026-10-15T12:00:00Z", 4.5, 0),
        ("ALPHA-10-a1", 2, "make test", "2026-10-15T12:00:09Z", None, None),
    ]


@pytest.mark.parametrize("fail_on", ["INSERT INTO build_run", "COMMIT"])
def test_an_interrupted_write_of_metrics_leaves_the_earlier_metrics_untouched(
    tmp_path: Path, fail_on: str
) -> None:
    setup = open_store(tmp_path)
    earlier = AttemptMetrics(
        partial=False,
        turns=4,
        builds=(BuildRun(seq=1, command="make", started_at=NOW, duration_s=1.0, succeeded=True),),
    )
    setup_store = SqliteStore(setup, NO_REDACTION, FakeClock())
    stored = record(state=AttemptState.DELIVERED)
    setup_store.save_attempt(ALPHA, stored)
    setup_store.save_metrics(SESSION, Attempt(1), earlier)
    setup.close()
    failing = sqlite3.connect(
        tmp_path / DATABASE_FILE, isolation_level=None, factory=InterruptedConnection
    )
    failing.fail_on = fail_on
    store = SqliteStore(failing, NO_REDACTION, FakeClock())
    later = AttemptMetrics(
        partial=True, builds=(BuildRun(seq=1, command="make lint", started_at=NOW),)
    )

    with pytest.raises(RuntimeError, match="injected failure"):
        store.save_metrics(SESSION, Attempt(1), later)

    assert not failing.in_transaction
    [found] = store.metrics_of_ticket(ALPHA_10)
    assert (found.attempt, found.metrics) == (stored, earlier)
    failing.close()


def test_metrics_are_there_after_reopening_the_file(tmp_path: Path) -> None:
    first = open_store(tmp_path)
    store = SqliteStore(first, NO_REDACTION, FakeClock())
    stored = record(state=AttemptState.DELIVERED)
    metrics = AttemptMetrics(
        partial=False,
        cost=0.25,
        usage_windows={"five_hour": UsageWindow(utilization=0.9, resets_at=NOW)},
        builds=(BuildRun(seq=1, command="make", started_at=NOW),),
    )
    store.save_attempt(ALPHA, stored)
    store.save_metrics(SESSION, Attempt(1), metrics)
    first.close()

    second = open_store(tmp_path)
    try:
        [found] = SqliteStore(second, NO_REDACTION, FakeClock()).metrics_of_ticket(ALPHA_10)
    finally:
        second.close()

    assert (found.attempt, found.metrics) == (stored, metrics)


def test_a_period_compares_a_time_with_a_fraction_of_a_second_as_an_instant(
    tmp_path: Path,
) -> None:
    conn = open_store(tmp_path)
    store = SqliteStore(conn, NO_REDACTION, FakeClock())
    half_past = replace(
        record(state=AttemptState.DELIVERED), requested_at=NOW + timedelta(milliseconds=500)
    )
    store.save_attempt(ALPHA, half_past)
    store.save_metrics(SESSION, Attempt(1), AttemptMetrics(partial=False))

    found = store.metrics_between(ALPHA, NOW, NOW + timedelta(seconds=1))
    missed = store.metrics_between(ALPHA, NOW + timedelta(seconds=1), NOW + timedelta(seconds=2))

    assert ([f.attempt for f in found], missed) == ([half_past], ())
    conn.close()


def test_unknown_builds_survive_metrics_storage(secret_store: SqliteStore) -> None:
    stored = record(state=AttemptState.DELIVERED)
    secret_store.save_attempt(ALPHA, stored)
    secret_store.save_metrics(SESSION, Attempt(1), AttemptMetrics(partial=False, builds=None))
    [found] = secret_store.metrics_of_ticket(ALPHA_10)
    assert found.metrics.builds is None


def test_metrics_reads_include_attempts_without_metrics(secret_store: SqliteStore) -> None:
    stored = record(state=AttemptState.RUNNING)
    secret_store.save_attempt(ALPHA, stored)
    expected = (
        AttemptWithMetrics(
            attempt=stored, metrics=AttemptMetrics(partial=False, builds=None), reported=False
        ),
    )
    assert secret_store.metrics_of_ticket(ALPHA_10) == expected
    assert secret_store.metrics_of_milestone(ALPHA, stored.milestone) == expected
    assert secret_store.metrics_between(ALPHA, NOW, NOW + timedelta(seconds=1)) == expected
