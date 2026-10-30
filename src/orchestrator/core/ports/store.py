"""What the orchestrator keeps between reconciles, in the vocabulary of the snapshot."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from orchestrator.core.model.attempts import AttemptRecord, AttemptState
from orchestrator.core.model.decision import Decision, Severity
from orchestrator.core.model.metrics import AttemptMetrics, AttemptWithMetrics
from orchestrator.core.model.snapshot import Hold, Pause
from orchestrator.core.model.tracker_actions import TrackerAction
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey


class NoSuchAttempt(LookupError):
    """The store holds no attempt with this session and number."""

    def __init__(self, session: SessionId, attempt: Attempt) -> None:
        super().__init__(f"no attempt {attempt} of the session {session}")
        self.session = session
        self.attempt = attempt


class AttemptRefused(ValueError):
    """The record cannot be saved: its number skips one, or its milestone has another active
    attempt."""

    def __init__(self, session: SessionId, attempt: Attempt, why: str) -> None:
        super().__init__(f"attempt {attempt} of the session {session} cannot be saved: {why}")
        self.session = session
        self.attempt = attempt


class NoSuchNotification(LookupError):
    """The outbox holds no notification with this id."""

    def __init__(self, notification: int) -> None:
        super().__init__(f"no notification {notification} in the outbox")
        self.notification = notification


@dataclass(frozen=True, kw_only=True)
class AttemptTransition:
    """One state change of an attempt; `seq` starts at 1 and `from_state` is None for the first."""

    attempt_id: str
    seq: int
    from_state: AttemptState | None
    to_state: AttemptState
    at: datetime
    reason: str | None


@dataclass(frozen=True, kw_only=True)
class DecisionEntry:
    """One row of the decision journal: a reconcile of a project, real or dry run."""

    id: str
    project: ProjectId
    at: datetime
    dry_run: bool
    snapshot_digest: str
    decision: Decision


@dataclass(frozen=True)
class NotificationPayload:
    """What a notification says, as the channels send it."""

    message: str


@dataclass(frozen=True, kw_only=True)
class OutboxEntry:
    """A notification waiting to be sent, or already sent when `sent_at` is set."""

    id: int
    event: str
    subject: str
    severity: Severity
    payload: NotificationPayload
    created_at: datetime
    sent_at: datetime | None = None
    attempts: int = 0
    last_error: str | None = None


class Store(Protocol):
    """Writes are small, local and from one writer.

    `save_attempt` inserts the record of `(session, number)` or replaces it in place: its state,
    outcome and pending actions are stored together. A new record must be numbered one above
    the last attempt of its session (1 for the first), and a record in a non-terminal state must
    be the only one of its project's milestone: `save_attempt` raises `AttemptRefused` otherwise
    and stores nothing. `save_rebuilt_attempt` inserts a record rebuilt from the labels of a
    container, whose attempt directory carries its number: the earlier attempts of the session
    may be lost, so the number only has to be above the session's last (any number for the first
    one), and it never replaces a stored record; the milestone rule is the same.
    `remove_pending` drops the first pending action equal to the one given, none when it is not
    pending; `record_tracker_refusal` adds one to the `refusals` of the
    first pending action equal to the one given (and, for a comment, keeps `status` as its
    `last_refusal`), none when it is not pending, so an action is found by the count it had when
    it was read; `remove_pending`, `record_tracker_refusal` and `record_transition` raise
    `NoSuchAttempt` for an unknown attempt. `save_metrics` stores the metrics of an attempt with
    its builds in one transaction, replacing the metrics and builds it already had, and raises
    `NoSuchAttempt` for an unknown attempt. The builds of an attempt are read in the order of their
    number. The metrics reads return the attempts that have metrics, with their records, in the
    order the attempts were first saved: the attempts of a ticket, of a milestone of a project,
    and of a project whose request time is at or after `start` and before `end`. `mark_sent` and
    `mark_failed` raise `NoSuchNotification` for an unknown id.

    A durable store also enforces the rules of its tables, which the in-memory fake does not:
    `set_pause` refuses a manual pause that has an `until` and a usage-limit pause without one,
    and `enqueue` refuses a second notification with the same event, subject and creation time
    (the SQLite store raises `sqlite3.IntegrityError` for both). The in-memory fake does not
    redact either: `save_metrics` of the SQLite store redacts the build commands and the tool and
    window names.
    """

    def attempts(self, project: ProjectId) -> tuple[AttemptRecord, ...]: ...

    def save_attempt(self, project: ProjectId, record: AttemptRecord) -> None: ...

    def save_rebuilt_attempt(self, project: ProjectId, record: AttemptRecord) -> None: ...

    def remove_pending(
        self, session: SessionId, attempt: Attempt, action: TrackerAction
    ) -> None: ...

    def record_tracker_refusal(
        self, session: SessionId, attempt: Attempt, action: TrackerAction, status: int | None = None
    ) -> None: ...

    def record_transition(
        self,
        session: SessionId,
        attempt: Attempt,
        to_state: AttemptState,
        at: datetime,
        reason: str | None,
    ) -> None: ...

    def transitions(
        self, session: SessionId, attempt: Attempt
    ) -> tuple[AttemptTransition, ...]: ...

    def save_metrics(
        self, session: SessionId, attempt: Attempt, metrics: AttemptMetrics
    ) -> None: ...

    def metrics_of_ticket(self, ticket: TicketKey) -> tuple[AttemptWithMetrics, ...]: ...

    def metrics_of_milestone(
        self, project: ProjectId, milestone: Milestone
    ) -> tuple[AttemptWithMetrics, ...]: ...

    def metrics_between(
        self, project: ProjectId, start: datetime, end: datetime
    ) -> tuple[AttemptWithMetrics, ...]: ...

    def holds(self, project: ProjectId) -> tuple[Hold, ...]: ...

    def put_hold(self, project: ProjectId, hold: Hold) -> None: ...

    def release_hold(self, ticket: TicketKey) -> None: ...

    def releases(self, project: ProjectId) -> Mapping[TicketKey, datetime]: ...

    def put_release(self, project: ProjectId, ticket: TicketKey, released_at: datetime) -> None: ...

    def pause(self, project: ProjectId) -> Pause | None: ...

    def set_pause(self, project: ProjectId, pause: Pause) -> None: ...

    def clear_pause(self, project: ProjectId) -> None: ...

    def kill_switch(self) -> bool: ...

    def set_kill_switch(self, on: bool) -> None: ...

    def record_decision(self, entry: DecisionEntry) -> None: ...

    def decisions(self, project: ProjectId) -> tuple[DecisionEntry, ...]: ...

    def enqueue(
        self,
        event: str,
        subject: str,
        severity: Severity,
        payload: NotificationPayload,
        created_at: datetime,
    ) -> OutboxEntry: ...

    def unsent(self) -> tuple[OutboxEntry, ...]: ...

    def mark_sent(self, notification: int, at: datetime) -> None: ...

    def mark_failed(self, notification: int, error: str) -> None: ...
