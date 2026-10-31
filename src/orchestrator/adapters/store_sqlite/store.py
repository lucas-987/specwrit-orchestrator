"""The `Store` protocol over the SQLite tables of the migrations.

Every text and JSON value is redacted before it is inserted. Identifiers, enumeration values
and times are not: they are built from validated values and never carry free text.
"""

import json
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import datetime
from typing import Any

from orchestrator.adapters.store_sqlite.codec import (
    action_from_json,
    action_json,
    optional_time,
    optional_time_text,
    read_time,
    time_text,
    tracker_action_from_json,
    tracker_action_json,
)
from orchestrator.core.model.attempts import (
    AttemptRecord,
    AttemptState,
    PublishingAttempt,
    Situation,
    StopCause,
    TicketAttempt,
    TicketSituation,
)
from orchestrator.core.model.decision import Decision, MilestonePhase, Severity
from orchestrator.core.model.metrics import (
    AttemptMetrics,
    AttemptWithMetrics,
    BuildRun,
)
from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice, UsageWindow
from orchestrator.core.model.snapshot import Hold, HoldReason, Pause, PauseCause
from orchestrator.core.model.tracker_actions import PostComment, TrackerAction
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import (
    AttemptRefused,
    AttemptTransition,
    DecisionEntry,
    NoSuchAttempt,
    NoSuchNotification,
    NotificationPayload,
    OutboxEntry,
    Store,
)
from orchestrator.redaction import Redactor

_KILL_SWITCH = "kill_switch"

_TICKET_SITUATIONS: dict[str, TicketSituation] = {
    "start_ticket": Situation.START_TICKET,
    "resume_ticket": Situation.RESUME_TICKET,
    "address_review": Situation.ADDRESS_REVIEW,
}

_UPSERT_ATTEMPT = """
INSERT INTO attempt (
    id, session, attempt, project, milestone, ticket, situation, profile, image, argv_json,
    state, outcome_reason, request_state_entered_at, moved_state_entered_at, stop_cause,
    pending_tracker_actions_json, counts_against_budget, requested_at, started_at, ended_at,
    exit_code, container_id, sidecar_id, final_message, usage_limit_message, usage_limit_reset_at
) VALUES (
    :id, :session, :attempt, :project, :milestone, :ticket, :situation, :profile, :image,
    :argv_json, :state, :outcome_reason, :request_state_entered_at, :moved_state_entered_at,
    :stop_cause, :pending_tracker_actions_json, :counts_against_budget, :requested_at,
    :started_at, :ended_at, :exit_code, :container_id, :sidecar_id, :final_message,
    :usage_limit_message, :usage_limit_reset_at
)
ON CONFLICT (id) DO UPDATE SET
    project = excluded.project, milestone = excluded.milestone, ticket = excluded.ticket,
    situation = excluded.situation, profile = excluded.profile, image = excluded.image,
    argv_json = excluded.argv_json, state = excluded.state,
    outcome_reason = excluded.outcome_reason,
    request_state_entered_at = excluded.request_state_entered_at,
    moved_state_entered_at = excluded.moved_state_entered_at,
    stop_cause = excluded.stop_cause,
    pending_tracker_actions_json = excluded.pending_tracker_actions_json,
    counts_against_budget = excluded.counts_against_budget,
    requested_at = excluded.requested_at, started_at = excluded.started_at,
    ended_at = excluded.ended_at, exit_code = excluded.exit_code,
    container_id = excluded.container_id, sidecar_id = excluded.sidecar_id,
    final_message = excluded.final_message,
    usage_limit_message = excluded.usage_limit_message,
    usage_limit_reset_at = excluded.usage_limit_reset_at
"""

_ATTEMPT_COLUMNS = """
    session, attempt, milestone, ticket, situation, profile, image, argv_json, state,
    outcome_reason, request_state_entered_at, moved_state_entered_at, stop_cause,
    pending_tracker_actions_json, counts_against_budget, requested_at, started_at, ended_at,
    exit_code, container_id, sidecar_id, final_message, usage_limit_message,
    usage_limit_reset_at
"""

# The width is the number of columns of `_ATTEMPT_COLUMNS` (no comma inside a column): the metrics
# columns follow it in the joined read, so a column added there moves the split.
_ATTEMPT_WIDTH = len(_ATTEMPT_COLUMNS.split(","))

_METRICS_FIGURES = (
    "queue_wait_s", "prepare_duration_s", "sidecar_ready_duration_s", "wall_time_s",
    "api_time_s", "input_tokens", "output_tokens", "cache_read_tokens",
    "cache_creation_tokens", "turns", "cost",
)  # fmt: skip

_INSERT_METRICS = f"""
INSERT INTO attempt_metrics (
    attempt_id, partial, {", ".join(_METRICS_FIGURES)}, tool_calls_json, usage_windows_json,
    skipped_lines, builds_known
) VALUES (
    :attempt_id, :partial, {", ".join(f":{name}" for name in _METRICS_FIGURES)},
    :tool_calls_json, :usage_windows_json, :skipped_lines, :builds_known
)
"""

_METRICS_COLUMNS = (
    f"attempt_metrics.partial, {', '.join(f'attempt_metrics.{n}' for n in _METRICS_FIGURES)},"
    " attempt_metrics.tool_calls_json, attempt_metrics.usage_windows_json,"
    " attempt_metrics.skipped_lines, attempt_metrics.builds_known"
)

_OUTBOX_COLUMNS = (
    "id, event, subject, severity, payload_json, created_at, sent_at, attempts, last_error"
)


class SqliteStore(Store):
    """Writes are small, local and from one writer: the connection is the daemon's own.

    The connection is in autocommit mode (as `open_store` returns it); a write that takes
    several statements runs in one explicit transaction.
    """

    def __init__(self, conn: sqlite3.Connection, redactor: Redactor, clock: Clock) -> None:
        self._conn = conn
        self._redactor = redactor
        self._clock = clock

    @contextmanager
    def _write(self) -> Iterator[None]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self._conn.execute("COMMIT")
        except BaseException:
            # The failure may already have ended the transaction; keep the original error.
            with suppress(sqlite3.Error):
                self._conn.execute("ROLLBACK")
            raise

    def _text(self, value: str) -> str:
        return str(self._redactor.redact(value))

    def _optional_text(self, value: str | None) -> str | None:
        return None if value is None else self._text(value)

    def _json(self, value: Any) -> str:
        return json.dumps(self._redactor.redact_value(value), separators=(",", ":"))

    # Attempts

    def attempts(self, project: ProjectId) -> tuple[AttemptRecord, ...]:
        rows = self._conn.execute(
            f"SELECT {_ATTEMPT_COLUMNS} FROM attempt WHERE project = ? ORDER BY rowid",
            (str(project),),
        ).fetchall()
        return tuple(_attempt_record(row) for row in rows)

    def save_attempt(self, project: ProjectId, record: AttemptRecord) -> None:
        values = self._attempt_values(project, record)
        with self._write():
            self._check_number(record)
            if not record.state.is_terminal:
                self._check_milestone_free(project, record)
            self._conn.execute(_UPSERT_ATTEMPT, values)

    def save_rebuilt_attempt(self, project: ProjectId, record: AttemptRecord) -> None:
        values = self._attempt_values(project, record)
        with self._write():
            last = self._last_attempt(record)
            if record.attempt.number <= last:
                raise AttemptRefused(record.session, record.attempt, f"the last attempt is {last}")
            if not record.state.is_terminal:
                self._check_milestone_free(project, record)
            self._conn.execute(_UPSERT_ATTEMPT, values)

    def _check_number(self, record: AttemptRecord) -> None:
        if self._conn.execute("SELECT 1 FROM attempt WHERE id = ?", (record.id,)).fetchone():
            return
        last = self._last_attempt(record)
        if record.attempt.number != last + 1:
            raise AttemptRefused(record.session, record.attempt, f"the next attempt is {last + 1}")

    def _last_attempt(self, record: AttemptRecord) -> int:
        (last,) = self._conn.execute(
            "SELECT COALESCE(MAX(attempt), 0) FROM attempt WHERE session = ?",
            (str(record.session),),
        ).fetchone()
        return int(last)

    def _check_milestone_free(self, project: ProjectId, record: AttemptRecord) -> None:
        terminal = ", ".join(f"'{state.value}'" for state in AttemptState if state.is_terminal)
        row = self._conn.execute(
            "SELECT id FROM attempt"
            f" WHERE project = ? AND milestone = ? AND id <> ? AND state NOT IN ({terminal})",
            (str(project), str(record.milestone), record.id),
        ).fetchone()
        if row is not None:
            raise AttemptRefused(
                record.session,
                record.attempt,
                f"the attempt {row[0]} of the milestone {record.milestone} is still active",
            )

    def _attempt_values(self, project: ProjectId, record: AttemptRecord) -> dict[str, Any]:
        ticket = record.ticket if isinstance(record, TicketAttempt) else None
        output = record.output
        final_message = None if output is None else output.final_message
        notice = None if output is None else output.usage_limit
        return {
            "id": record.id,
            "session": str(record.session),
            "attempt": record.attempt.number,
            "project": str(project),
            "milestone": str(record.milestone),
            "ticket": None if ticket is None else str(ticket),
            "situation": record.situation.value,
            "profile": self._text(record.profile),
            "image": self._text(record.image),
            "argv_json": self._json(list(record.argv)),
            "state": record.state.value,
            "outcome_reason": self._optional_text(record.outcome_reason),
            "request_state_entered_at": optional_time_text(record.request_state_entered_at),
            "moved_state_entered_at": optional_time_text(record.moved_state_entered_at),
            "stop_cause": None if record.stop_cause is None else record.stop_cause.value,
            "pending_tracker_actions_json": self._json(
                [tracker_action_json(a) for a in record.pending_tracker_actions]
            ),
            "counts_against_budget": int(record.counts_against_budget),
            "requested_at": time_text(record.requested_at),
            "started_at": optional_time_text(record.started_at),
            "ended_at": optional_time_text(record.ended_at),
            "exit_code": record.exit_code,
            "container_id": record.container_id,
            "sidecar_id": record.sidecar_id,
            "final_message": self._optional_text(final_message),
            "usage_limit_message": None if notice is None else self._text(notice.message),
            "usage_limit_reset_at": None if notice is None else optional_time_text(notice.reset_at),
        }

    def remove_pending(self, session: SessionId, attempt: Attempt, action: TrackerAction) -> None:
        wanted = self._stored_form(action)
        with self._write():
            pending = self._pending(session, attempt)
            at = _index_of(pending, wanted)
            if at is not None:
                del pending[at]
                self._store_pending(session, attempt, pending)

    def record_tracker_refusal(
        self, session: SessionId, attempt: Attempt, action: TrackerAction, status: int | None = None
    ) -> None:
        wanted = self._stored_form(action)
        with self._write():
            pending = self._pending(session, attempt)
            at = _index_of(pending, wanted)
            if at is not None:
                counted = wanted | {"refusals": action.refusals + 1}
                if isinstance(action, PostComment):
                    counted["last_refusal"] = status
                pending[at] = counted
                self._store_pending(session, attempt, pending)

    def _stored_form(self, action: TrackerAction) -> dict[str, Any]:
        """The action as `_attempt_values` writes it: secrets redacted."""
        form: dict[str, Any] = self._redactor.redact_value(tracker_action_json(action))
        return form

    def _pending(self, session: SessionId, attempt: Attempt) -> list[Any]:
        row = self._conn.execute(
            "SELECT pending_tracker_actions_json FROM attempt WHERE session = ? AND attempt = ?",
            (str(session), attempt.number),
        ).fetchone()
        if row is None:
            raise NoSuchAttempt(session, attempt)
        pending: list[Any] = json.loads(row[0])
        return pending

    def _store_pending(self, session: SessionId, attempt: Attempt, pending: list[Any]) -> None:
        self._conn.execute(
            "UPDATE attempt SET pending_tracker_actions_json = ? WHERE session = ? AND attempt = ?",
            (json.dumps(pending, separators=(",", ":")), str(session), attempt.number),
        )

    def record_transition(
        self,
        session: SessionId,
        attempt: Attempt,
        to_state: AttemptState,
        at: datetime,
        reason: str | None,
    ) -> None:
        attempt_id = f"{session}-a{attempt}"
        with self._write():
            if not self._conn.execute(
                "SELECT 1 FROM attempt WHERE id = ?", (attempt_id,)
            ).fetchone():
                raise NoSuchAttempt(session, attempt)
            last = self._conn.execute(
                "SELECT seq, to_state FROM attempt_transition WHERE attempt_id = ?"
                " ORDER BY seq DESC LIMIT 1",
                (attempt_id,),
            ).fetchone()
            self._conn.execute(
                "INSERT INTO attempt_transition (attempt_id, seq, from_state, to_state, at, reason)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    attempt_id,
                    1 if last is None else last[0] + 1,
                    None if last is None else last[1],
                    to_state.value,
                    time_text(at),
                    self._optional_text(reason),
                ),
            )

    def transitions(self, session: SessionId, attempt: Attempt) -> tuple[AttemptTransition, ...]:
        rows = self._conn.execute(
            "SELECT attempt_id, seq, from_state, to_state, at, reason FROM attempt_transition"
            " WHERE attempt_id = ? ORDER BY seq",
            (f"{session}-a{attempt}",),
        ).fetchall()
        return tuple(
            AttemptTransition(
                attempt_id=attempt_id,
                seq=seq,
                from_state=None if from_state is None else AttemptState(from_state),
                to_state=AttemptState(to_state),
                at=read_time(at),
                reason=reason,
            )
            for attempt_id, seq, from_state, to_state, at, reason in rows
        )

    # Metrics

    def save_metrics(self, session: SessionId, attempt: Attempt, metrics: AttemptMetrics) -> None:
        attempt_id = f"{session}-a{attempt}"
        values = {name: getattr(metrics, name) for name in _METRICS_FIGURES} | {
            "attempt_id": attempt_id,
            "partial": int(metrics.partial),
            "tool_calls_json": self._json(dict(metrics.tool_calls)),
            "usage_windows_json": self._json(
                {
                    window: {
                        "utilization": usage.utilization,
                        "resets_at": time_text(usage.resets_at),
                    }
                    for window, usage in metrics.usage_windows.items()
                }
            ),
            "skipped_lines": metrics.skipped_lines,
            "builds_known": int(metrics.builds is not None),
        }
        with self._write():
            if not self._conn.execute(
                "SELECT 1 FROM attempt WHERE id = ?", (attempt_id,)
            ).fetchone():
                raise NoSuchAttempt(session, attempt)
            self._conn.execute("DELETE FROM build_run WHERE attempt_id = ?", (attempt_id,))
            self._conn.execute("DELETE FROM attempt_metrics WHERE attempt_id = ?", (attempt_id,))
            self._conn.execute(_INSERT_METRICS, values)
            for build in metrics.builds or ():
                self._conn.execute(
                    "INSERT INTO build_run (attempt_id, seq, command, started_at, duration_s,"
                    " succeeded) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        attempt_id,
                        build.seq,
                        self._text(build.command),
                        time_text(build.started_at),
                        build.duration_s,
                        None if build.succeeded is None else int(build.succeeded),
                    ),
                )

    def metrics_of_ticket(self, ticket: TicketKey) -> tuple[AttemptWithMetrics, ...]:
        return self._metrics_where("attempt.ticket = ?", (str(ticket),))

    def metrics_of_milestone(
        self, project: ProjectId, milestone: Milestone
    ) -> tuple[AttemptWithMetrics, ...]:
        return self._metrics_where(
            "attempt.project = ? AND attempt.milestone = ?", (str(project), str(milestone))
        )

    def metrics_between(
        self, project: ProjectId, start: datetime, end: datetime
    ) -> tuple[AttemptWithMetrics, ...]:
        # The times are text, whose order is not the order of instants when a fraction of a
        # second is present on one side only: the bounds are compared as datetimes.
        return tuple(
            found
            for found in self._metrics_where("attempt.project = ?", (str(project),))
            if start <= found.attempt.requested_at < end
        )

    def _metrics_where(
        self, condition: str, parameters: tuple[str, ...]
    ) -> tuple[AttemptWithMetrics, ...]:
        rows = self._conn.execute(
            f"SELECT {_ATTEMPT_COLUMNS}, {_METRICS_COLUMNS} FROM attempt"
            " LEFT JOIN attempt_metrics ON attempt_metrics.attempt_id = attempt.id"
            f" WHERE {condition} ORDER BY attempt.rowid",
            parameters,
        ).fetchall()
        found = []
        for row in rows:
            # One query of builds per attempt: v0.1 volumes are small, a batch is not worth it yet.
            record = _attempt_record(row[:_ATTEMPT_WIDTH])
            if row[_ATTEMPT_WIDTH] is None:
                found.append(
                    AttemptWithMetrics(
                        attempt=record,
                        metrics=AttemptMetrics(partial=False, builds=None),
                        reported=False,
                    )
                )
                continue
            builds = self._conn.execute(
                "SELECT seq, command, started_at, duration_s, succeeded FROM build_run"
                " WHERE attempt_id = ? ORDER BY seq",
                (record.id,),
            ).fetchall()
            found.append(
                AttemptWithMetrics(
                    attempt=record, metrics=_attempt_metrics(row[_ATTEMPT_WIDTH:], builds)
                )
            )
        return tuple(found)

    # Holds, pauses, kill switch

    def holds(self, project: ProjectId) -> tuple[Hold, ...]:
        rows = self._conn.execute(
            "SELECT ticket, reason, held_at, held_state_entered_at FROM ticket_hold"
            " WHERE project = ? ORDER BY rowid",
            (str(project),),
        ).fetchall()
        return tuple(
            Hold(
                ticket=TicketKey(ticket),
                reason=HoldReason(reason),
                held_at=read_time(held_at),
                held_state_entered_at=read_time(entered),
            )
            for ticket, reason, held_at, entered in rows
        )

    def put_hold(self, project: ProjectId, hold: Hold) -> None:
        self._conn.execute(
            "INSERT INTO ticket_hold (ticket, project, reason, held_at, held_state_entered_at)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT (ticket) DO UPDATE SET project = excluded.project,"
            " reason = excluded.reason, held_at = excluded.held_at,"
            " held_state_entered_at = excluded.held_state_entered_at",
            (
                str(hold.ticket),
                str(project),
                hold.reason.value,
                time_text(hold.held_at),
                time_text(hold.held_state_entered_at),
            ),
        )

    def release_hold(self, ticket: TicketKey) -> None:
        self._conn.execute("DELETE FROM ticket_hold WHERE ticket = ?", (str(ticket),))

    def releases(self, project: ProjectId) -> Mapping[TicketKey, datetime]:
        rows = self._conn.execute(
            "SELECT ticket, released_at FROM ticket_release WHERE project = ?", (str(project),)
        ).fetchall()
        return {TicketKey(ticket): read_time(released_at) for ticket, released_at in rows}

    def put_release(self, project: ProjectId, ticket: TicketKey, released_at: datetime) -> None:
        self._conn.execute(
            "INSERT INTO ticket_release (ticket, project, released_at) VALUES (?, ?, ?)"
            " ON CONFLICT (ticket) DO UPDATE SET project = excluded.project,"
            " released_at = excluded.released_at",
            (str(ticket), str(project), time_text(released_at)),
        )

    def pause(self, project: ProjectId) -> Pause | None:
        row = self._conn.execute(
            "SELECT cause, since, until, reason FROM project_pause WHERE project = ?",
            (str(project),),
        ).fetchone()
        if row is None:
            return None
        cause, since, until, reason = row
        return Pause(
            cause=PauseCause(cause),
            since=read_time(since),
            until=optional_time(until),
            reason=reason,
        )

    def set_pause(self, project: ProjectId, pause: Pause) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO project_pause (project, cause, since, until, reason)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                str(project),
                pause.cause.value,
                time_text(pause.since),
                optional_time_text(pause.until),
                self._optional_text(pause.reason),
            ),
        )

    def clear_pause(self, project: ProjectId) -> None:
        self._conn.execute("DELETE FROM project_pause WHERE project = ?", (str(project),))

    def kill_switch(self) -> bool:
        row = self._conn.execute(
            "SELECT value_json FROM flag WHERE name = ?", (_KILL_SWITCH,)
        ).fetchone()
        return row is not None and bool(json.loads(row[0]))

    def set_kill_switch(self, on: bool) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO flag (name, value_json, updated_at) VALUES (?, ?, ?)",
            (_KILL_SWITCH, json.dumps(on), time_text(self._clock.now())),
        )

    # Decision journal

    def record_decision(self, entry: DecisionEntry) -> None:
        phases = {str(milestone): phase.value for milestone, phase in entry.decision.phases.items()}
        actions = [action_json(action) for action in entry.decision.actions]
        self._conn.execute(
            "INSERT INTO decision (id, project, at, dry_run, snapshot_digest, phases_json,"
            " actions_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                entry.id,
                str(entry.project),
                time_text(entry.at),
                int(entry.dry_run),
                entry.snapshot_digest,
                self._json(phases),
                self._json(actions),
            ),
        )

    def decisions(self, project: ProjectId) -> tuple[DecisionEntry, ...]:
        rows = self._conn.execute(
            "SELECT id, at, dry_run, snapshot_digest, phases_json, actions_json FROM decision"
            " WHERE project = ? ORDER BY rowid",
            (str(project),),
        ).fetchall()
        return tuple(
            DecisionEntry(
                id=entry_id,
                project=project,
                at=read_time(at),
                dry_run=bool(dry_run),
                snapshot_digest=digest,
                decision=Decision(
                    actions=tuple(action_from_json(a) for a in json.loads(actions)),
                    phases={
                        Milestone(milestone): MilestonePhase(phase)
                        for milestone, phase in json.loads(phases).items()
                    },
                ),
            )
            for entry_id, at, dry_run, digest, phases, actions in rows
        )

    # Notification outbox

    def enqueue(
        self,
        event: str,
        subject: str,
        severity: Severity,
        payload: NotificationPayload,
        created_at: datetime,
    ) -> OutboxEntry:
        event = self._text(event)
        subject = self._text(subject)
        cursor = self._conn.execute(
            "INSERT INTO notification_outbox (event, subject, severity, payload_json, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                event,
                subject,
                severity.value,
                self._json({"message": payload.message}),
                time_text(created_at),
            ),
        )
        row = self._conn.execute(
            f"SELECT {_OUTBOX_COLUMNS} FROM notification_outbox WHERE id = ?", (cursor.lastrowid,)
        ).fetchone()
        return _outbox_entry(row)

    def unsent(self) -> tuple[OutboxEntry, ...]:
        rows = self._conn.execute(
            f"SELECT {_OUTBOX_COLUMNS} FROM notification_outbox WHERE sent_at IS NULL ORDER BY id"
        ).fetchall()
        return tuple(_outbox_entry(row) for row in rows)

    def mark_sent(self, notification: int, at: datetime) -> None:
        cursor = self._conn.execute(
            "UPDATE notification_outbox SET sent_at = ? WHERE id = ?",
            (time_text(at), notification),
        )
        if cursor.rowcount == 0:
            raise NoSuchNotification(notification)

    def mark_failed(self, notification: int, error: str) -> None:
        cursor = self._conn.execute(
            "UPDATE notification_outbox SET attempts = attempts + 1, last_error = ? WHERE id = ?",
            (self._text(error), notification),
        )
        if cursor.rowcount == 0:
            raise NoSuchNotification(notification)


def _attempt_record(row: tuple[Any, ...]) -> AttemptRecord:
    (
        session, number, milestone, ticket, situation, profile, image, argv_json, state,
        outcome_reason, request_entered, moved_entered, stop_cause, pending_json, counts,
        requested_at, started_at, ended_at, exit_code, container_id, sidecar_id, final_message,
        limit_message, limit_reset_at,
    ) = row  # fmt: skip
    common: dict[str, Any] = {
        "session": SessionId(session),
        "attempt": Attempt(number),
        "milestone": Milestone(milestone),
        "state": AttemptState(state),
        "requested_at": read_time(requested_at),
        "profile": profile,
        "image": image,
        "argv": tuple(json.loads(argv_json)),
        "outcome_reason": outcome_reason,
        "request_state_entered_at": optional_time(request_entered),
        "moved_state_entered_at": optional_time(moved_entered),
        "pending_tracker_actions": tuple(
            tracker_action_from_json(a) for a in json.loads(pending_json)
        ),
        "counts_against_budget": bool(counts),
        "started_at": optional_time(started_at),
        "ended_at": optional_time(ended_at),
        "exit_code": exit_code,
        "container_id": container_id,
        "sidecar_id": sidecar_id,
        "output": _stored_output(final_message, limit_message, limit_reset_at),
        "stop_cause": None if stop_cause is None else StopCause(stop_cause),
    }
    if situation == Situation.PUBLISH_MILESTONE.value:
        return PublishingAttempt(**common)
    return TicketAttempt(
        **common, ticket=TicketKey(ticket), situation=_TICKET_SITUATIONS[situation]
    )


def _stored_output(
    final_message: str | None, limit_message: str | None, limit_reset_at: str | None
) -> ParsedOutput | None:
    if final_message is None and limit_message is None:
        return None
    notice = (
        None
        if limit_message is None
        else UsageLimitNotice(message=limit_message, reset_at=optional_time(limit_reset_at))
    )
    return ParsedOutput(final_message=final_message, usage_limit=notice)


def _attempt_metrics(row: tuple[Any, ...], builds: list[tuple[Any, ...]]) -> AttemptMetrics:
    partial, *figures, tool_calls_json, usage_windows_json, skipped_lines, builds_known = row
    return AttemptMetrics(
        partial=bool(partial),
        **dict(zip(_METRICS_FIGURES, figures, strict=True)),
        tool_calls=json.loads(tool_calls_json),
        usage_windows={
            window: UsageWindow(
                utilization=usage["utilization"], resets_at=read_time(usage["resets_at"])
            )
            for window, usage in json.loads(usage_windows_json).items()
        },
        skipped_lines=skipped_lines,
        builds=None
        if not builds_known
        else tuple(
            BuildRun(
                seq=seq,
                command=command,
                started_at=read_time(started_at),
                duration_s=duration,
                succeeded=None if succeeded is None else bool(succeeded),
            )
            for seq, command, started_at, duration, succeeded in builds
        ),
    )


def _outbox_entry(row: tuple[Any, ...]) -> OutboxEntry:
    entry_id, event, subject, severity, payload_json, created_at, sent_at, attempts, error = row
    return OutboxEntry(
        id=entry_id,
        event=event,
        subject=subject,
        severity=Severity(severity),
        payload=NotificationPayload(json.loads(payload_json)["message"]),
        created_at=read_time(created_at),
        sent_at=optional_time(sent_at),
        attempts=attempts,
        last_error=error,
    )


_NO_REFUSAL: dict[str, dict[str, Any]] = {
    "transition": {"refusals": 0},
    "comment": {"refusals": 0, "last_refusal": None},
}


def _index_of(pending: list[Any], wanted: dict[str, Any]) -> int | None:
    """Where `wanted` is pending. An action stored before the count existed has no `refusals`
    (nor, for a comment, `last_refusal`): they read as 0 and none."""
    for at, stored in enumerate(pending):
        if _NO_REFUSAL.get(stored.get("kind"), {}) | stored == wanted:
            return at
    return None
