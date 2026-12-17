"""A store keeping everything in memory, with the semantics the protocol states."""

import dataclasses
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime

from orchestrator.core.model.attempts import AttemptRecord, AttemptState, TicketAttempt
from orchestrator.core.model.decision import Severity
from orchestrator.core.model.metrics import AttemptMetrics, AttemptWithMetrics
from orchestrator.core.model.snapshot import Hold, Pause
from orchestrator.core.model.tracker_actions import PostComment, TrackerAction
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey
from orchestrator.core.ports.store import (
    AttemptRefused,
    AttemptTransition,
    DecisionEntry,
    NoSuchAttempt,
    NoSuchNotification,
    NotificationPayload,
    OutboxEntry,
)

type _AttemptKey = tuple[SessionId, Attempt]


@dataclass
class FakeStore:
    _attempts: dict[_AttemptKey, tuple[ProjectId, AttemptRecord]] = field(default_factory=dict)
    _transitions: dict[_AttemptKey, list[AttemptTransition]] = field(default_factory=dict)
    _metrics: dict[_AttemptKey, AttemptMetrics] = field(default_factory=dict)
    _holds: dict[TicketKey, tuple[ProjectId, Hold]] = field(default_factory=dict)
    _releases: dict[TicketKey, tuple[ProjectId, datetime]] = field(default_factory=dict)
    _pauses: dict[ProjectId, Pause] = field(default_factory=dict)
    _kill_switch: bool = False
    _decisions: list[DecisionEntry] = field(default_factory=list)
    _outbox: dict[int, OutboxEntry] = field(default_factory=dict)

    def attempts(self, project: ProjectId) -> tuple[AttemptRecord, ...]:
        return tuple(record for owner, record in self._attempts.values() if owner == project)

    def save_attempt(self, project: ProjectId, record: AttemptRecord) -> None:
        key = (record.session, record.attempt)
        if key not in self._attempts:
            last = self._last_attempt(record)
            if record.attempt.number != last + 1:
                raise AttemptRefused(
                    record.session,
                    record.attempt,
                    f"the next attempt is {last + 1}",
                )
        self._store(project, record)

    def save_rebuilt_attempt(self, project: ProjectId, record: AttemptRecord) -> None:
        last = self._last_attempt(record)
        if record.attempt.number <= last:
            raise AttemptRefused(record.session, record.attempt, f"the last attempt is {last}")
        self._store(project, record)

    def _last_attempt(self, record: AttemptRecord) -> int:
        return max((n.number for s, n in self._attempts if s == record.session), default=0)

    def _store(self, project: ProjectId, record: AttemptRecord) -> None:
        key = (record.session, record.attempt)
        if not record.state.is_terminal:
            for owner, other in self._attempts.values():
                if (
                    owner == project
                    and other.milestone == record.milestone
                    and not other.state.is_terminal
                    and other.id != record.id
                ):
                    raise AttemptRefused(
                        record.session,
                        record.attempt,
                        f"the attempt {other.id} of the milestone {record.milestone}"
                        " is still active",
                    )
        self._attempts[key] = (project, record)

    def remove_pending(self, session: SessionId, attempt: Attempt, action: TrackerAction) -> None:
        project, record = self._attempt(session, attempt)
        pending = list(record.pending_tracker_actions)
        if action in pending:
            pending.remove(action)
        self._attempts[(session, attempt)] = (
            project,
            dataclasses.replace(record, pending_tracker_actions=tuple(pending)),
        )

    def record_tracker_refusal(
        self, session: SessionId, attempt: Attempt, action: TrackerAction, status: int | None = None
    ) -> None:
        project, record = self._attempt(session, attempt)
        pending = list(record.pending_tracker_actions)
        if action in pending:
            counted = dataclasses.replace(action, refusals=action.refusals + 1)
            if isinstance(counted, PostComment):
                counted = dataclasses.replace(counted, last_refusal=status)
            pending[pending.index(action)] = counted
        self._attempts[(session, attempt)] = (
            project,
            dataclasses.replace(record, pending_tracker_actions=tuple(pending)),
        )

    def record_transition(
        self,
        session: SessionId,
        attempt: Attempt,
        to_state: AttemptState,
        at: datetime,
        reason: str | None,
    ) -> None:
        _, record = self._attempt(session, attempt)
        history = self._transitions.setdefault((session, attempt), [])
        history.append(
            AttemptTransition(
                attempt_id=record.id,
                seq=len(history) + 1,
                from_state=history[-1].to_state if history else None,
                to_state=to_state,
                at=at,
                reason=reason,
            )
        )

    def transitions(self, session: SessionId, attempt: Attempt) -> tuple[AttemptTransition, ...]:
        return tuple(self._transitions.get((session, attempt), ()))

    def save_metrics(self, session: SessionId, attempt: Attempt, metrics: AttemptMetrics) -> None:
        self._attempt(session, attempt)
        builds = (
            None
            if metrics.builds is None
            else tuple(sorted(metrics.builds, key=lambda build: build.seq))
        )
        self._metrics[(session, attempt)] = replace(metrics, builds=builds)

    def metrics_of_ticket(self, ticket: TicketKey) -> tuple[AttemptWithMetrics, ...]:
        return self._with_metrics(
            lambda _, record: isinstance(record, TicketAttempt) and record.ticket == ticket
        )

    def metrics_of_milestone(
        self, project: ProjectId, milestone: Milestone
    ) -> tuple[AttemptWithMetrics, ...]:
        return self._with_metrics(
            lambda owner, record: owner == project and record.milestone == milestone
        )

    def metrics_between(
        self, project: ProjectId, start: datetime, end: datetime
    ) -> tuple[AttemptWithMetrics, ...]:
        return self._with_metrics(
            lambda owner, record: owner == project and start <= record.requested_at < end
        )

    def _with_metrics(
        self, wanted: Callable[[ProjectId, AttemptRecord], bool]
    ) -> tuple[AttemptWithMetrics, ...]:
        return tuple(
            AttemptWithMetrics(
                attempt=record,
                metrics=self._metrics.get(key, AttemptMetrics(partial=False, builds=None)),
                reported=key in self._metrics,
            )
            for key, (owner, record) in self._attempts.items()
            if wanted(owner, record)
        )

    def holds(self, project: ProjectId) -> tuple[Hold, ...]:
        return tuple(hold for owner, hold in self._holds.values() if owner == project)

    def put_hold(self, project: ProjectId, hold: Hold) -> None:
        self._holds[hold.ticket] = (project, hold)

    def release_hold(self, ticket: TicketKey) -> None:
        self._holds.pop(ticket, None)

    def releases(self, project: ProjectId) -> Mapping[TicketKey, datetime]:
        return {
            ticket: released_at
            for ticket, (owner, released_at) in self._releases.items()
            if owner == project
        }

    def put_release(self, project: ProjectId, ticket: TicketKey, released_at: datetime) -> None:
        self._releases[ticket] = (project, released_at)

    def pause(self, project: ProjectId) -> Pause | None:
        return self._pauses.get(project)

    def set_pause(self, project: ProjectId, pause: Pause) -> None:
        self._pauses[project] = pause

    def clear_pause(self, project: ProjectId) -> None:
        self._pauses.pop(project, None)

    def kill_switch(self) -> bool:
        return self._kill_switch

    def set_kill_switch(self, on: bool) -> None:
        self._kill_switch = on

    def record_decision(self, entry: DecisionEntry) -> None:
        self._decisions.append(entry)

    def decisions(self, project: ProjectId) -> tuple[DecisionEntry, ...]:
        return tuple(entry for entry in self._decisions if entry.project == project)

    def enqueue(
        self,
        event: str,
        subject: str,
        severity: Severity,
        payload: NotificationPayload,
        created_at: datetime,
    ) -> OutboxEntry:
        entry = OutboxEntry(
            id=len(self._outbox) + 1,
            event=event,
            subject=subject,
            severity=severity,
            payload=payload,
            created_at=created_at,
        )
        self._outbox[entry.id] = entry
        return entry

    def unsent(self) -> tuple[OutboxEntry, ...]:
        return tuple(entry for entry in self._outbox.values() if entry.sent_at is None)

    def mark_sent(self, notification: int, at: datetime) -> None:
        entry = self._notification(notification)
        self._outbox[notification] = dataclasses.replace(entry, sent_at=at)

    def mark_failed(self, notification: int, error: str) -> None:
        entry = self._notification(notification)
        self._outbox[notification] = dataclasses.replace(
            entry, attempts=entry.attempts + 1, last_error=error
        )

    def _attempt(self, session: SessionId, attempt: Attempt) -> tuple[ProjectId, AttemptRecord]:
        found = self._attempts.get((session, attempt))
        if found is None:
            raise NoSuchAttempt(session, attempt)
        return found

    def _notification(self, notification: int) -> OutboxEntry:
        found = self._outbox.get(notification)
        if found is None:
            raise NoSuchNotification(notification)
        return found
