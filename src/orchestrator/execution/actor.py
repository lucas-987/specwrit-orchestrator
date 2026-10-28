"""Acting on a decision: its actions are executed in order, each failure logged."""

import dataclasses
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.errors import JiraError
from orchestrator.core.model.decision import (
    Action,
    Decision,
    DropPending,
    EndPause,
    HoldTicket,
    Notify,
    PauseProject,
    ReapplyStep,
    RecordOutcome,
    ReleaseHold,
    StartSession,
    StopSession,
)
from orchestrator.core.model.snapshot import Hold, Pause, PauseCause
from orchestrator.core.model.tracker_actions import MoveTicket, PostComment, Refused, TrackerAction
from orchestrator.core.model.values import Attempt, ProjectId, SessionId, TicketKey
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import NotificationPayload, Store
from orchestrator.core.ports.tracker import Tracker
from orchestrator.core.rules.refusals import COMMENT_REFUSED_RULE
from orchestrator.execution.lookup import stored_attempt
from orchestrator.execution.moves import log_move_made
from orchestrator.execution.sessions import SessionSteps
from orchestrator.execution.transitions import save_and_log_transition

logger = logging.getLogger(__name__)

type _AttemptKey = tuple[SessionId, Attempt]

_REFUSED = "the tracker refused the call"
_ONE_TICK = timedelta(microseconds=1)


class Actor:
    """`act` executes the actions of a decision in order.

    An outcome is stored with the tracker actions it owes in one write, before the first is
    sent; each action is removed from the record once the tracker made it. A tracker action
    that fails (refused, or the tracker does not answer, or its answer is lost, or the update
    conflicts) is logged and stays in its record; an action the tracker refused also adds one to
    its count of refusals (a comment keeps the status of the answer), which no other failure
    does; a dropped comment is logged; the tracker actions of the same attempt
    after it, whether they come from the outcome or from re-applied steps, are not sent, so a
    comment never precedes a move that did not happen. Everything else goes on. An error of the
    store propagates.

    The creation times of the notifications queued by one call are strictly increasing. Two
    calls at the same clock instant are not guarded: the outbox, unique on event, subject and
    creation time, would refuse the second.

    In shadow mode (`dry_run`) nothing is executed but the notifications, whose message is
    marked `[dry-run]`: no tracker call, no container, no change to the store but the outbox."""

    def __init__(
        self,
        *,
        tracker: Tracker,
        store: Store,
        clock: Clock,
        sessions: SessionSteps,
        dry_run: bool = False,
    ) -> None:
        self._tracker = tracker
        self._store = store
        self._clock = clock
        self._sessions = sessions
        self._dry_run = dry_run

    async def act(
        self,
        project: ProjectId,
        decision: Decision,
        keep_going: Callable[[], bool] = lambda: True,
    ) -> bool:
        """Executes the actions in order; `keep_going` is asked before each one and the rest of
        the decision is left unexecuted once it says no. False when some action was left out
        that way."""
        run = _Run(self._tracker, self._store, self._clock, self._sessions, project, self._dry_run)
        for action in decision.actions:
            if not keep_going():
                return False
            if self._dry_run and not isinstance(action, Notify):
                continue
            logger.info(
                "decision.made",
                extra={
                    "event": "decision.made",
                    "project": str(project),
                    "rule": action.rule,
                    "reason": action.reason,
                },
            )
            await run.execute(action)
        return True


class _Run:
    def __init__(
        self,
        tracker: Tracker,
        store: Store,
        clock: Clock,
        sessions: SessionSteps,
        project: ProjectId,
        dry_run: bool,
    ) -> None:
        self._dry_run = dry_run
        self._tracker = tracker
        self._store = store
        self._clock = clock
        self._sessions = sessions
        self._project = project
        self._failed: set[_AttemptKey] = set()
        self._last_queued: datetime | None = None

    async def execute(self, action: Action) -> None:
        match action:
            case RecordOutcome():
                await self._record_outcome(action)
            case ReapplyStep():
                await self._resend_pending_tracker_action(action)
            case StartSession():
                await self._sessions.start(self._project, action)
            case StopSession():
                await self._sessions.stop(self._project, action)
            case DropPending():
                self._drop_pending_tracker_actions(action)
            case HoldTicket():
                self._hold_ticket(action)
            case ReleaseHold():
                self._release_ticket(action)
            case PauseProject():
                self._pause_project(action)
            case EndPause():
                self._resume_project()
            case Notify():
                self._queue_notification(action)

    async def _record_outcome(self, action: RecordOutcome) -> None:
        stored = stored_attempt(self._store, self._project, action.session, action.attempt)
        save_and_log_transition(
            self._store,
            self._clock,
            self._project,
            dataclasses.replace(
                stored,
                state=action.outcome,
                pending_tracker_actions=action.tracker_actions,
                outcome_reason=action.reason,
            ),
            action.reason,
            stored.state,
        )
        for tracker_action in action.tracker_actions:
            await self._send_tracker_action_or_keep_pending(
                action.session, action.attempt, tracker_action
            )

    async def _resend_pending_tracker_action(self, action: ReapplyStep) -> None:
        await self._send_tracker_action_or_keep_pending(
            action.session, action.attempt, action.action
        )

    def _drop_pending_tracker_actions(self, action: DropPending) -> None:
        for dropped in action.dropped:
            self._store.remove_pending(action.session, action.attempt, dropped)
        if action.rule == COMMENT_REFUSED_RULE:
            self._log_dropped_comments(action)
        if action.rule == "tracker.action_superseded" and action.dropped:
            first = action.dropped[0]
            logger.warning(
                "tracker.action_superseded",
                extra={
                    "event": "tracker.action_superseded",
                    "project": str(self._project),
                    "session": str(action.session),
                    "attempt": str(action.attempt),
                    "ticket": str(_ticket_of(first)),
                    "transition": str(first.transition) if isinstance(first, MoveTicket) else None,
                    "reason": action.reason,
                },
            )

    def _log_dropped_comments(self, action: DropPending) -> None:
        for comment in [c for c in action.dropped if isinstance(c, PostComment)]:
            logger.warning(
                "tracker.action_dropped",
                extra={
                    "event": "tracker.action_dropped",
                    "project": str(self._project),
                    "issue": str(comment.issue),
                    "kind": comment.kind.value,
                    "refusals": comment.refusals,
                    "last_refusal": comment.last_refusal,
                },
            )

    def _hold_ticket(self, action: HoldTicket) -> None:
        self._store.put_hold(
            self._project,
            Hold(
                ticket=action.ticket,
                reason=action.hold,
                held_at=self._clock.now(),
                held_state_entered_at=action.state_entered_at,
            ),
        )
        logger.warning(
            "ticket.held",
            extra={
                "event": "ticket.held",
                "project": str(self._project),
                "ticket": str(action.ticket),
                "hold": action.hold.value,
            },
        )

    def _release_ticket(self, action: ReleaseHold) -> None:
        self._store.release_hold(action.ticket)
        logger.info(
            "ticket.released",
            extra={
                "event": "ticket.released",
                "project": str(self._project),
                "ticket": str(action.ticket),
            },
        )

    def _pause_project(self, action: PauseProject) -> None:
        current = self._store.pause(self._project)
        if current is not None and (current.until is None or current.until >= action.until):
            return
        self._store.set_pause(
            self._project,
            Pause(
                cause=PauseCause.USAGE_LIMIT,
                since=self._clock.now(),
                until=action.until,
                reason=action.reason,
            ),
        )
        logger.warning(
            "project.paused",
            extra={
                "event": "project.paused",
                "project": str(self._project),
                "until": action.until.isoformat(),
            },
        )

    def _resume_project(self) -> None:
        self._store.clear_pause(self._project)
        logger.info(
            "project.resumed",
            extra={"event": "project.resumed", "project": str(self._project)},
        )

    def _queue_notification(self, action: Notify) -> None:
        now = self._clock.now()
        if self._last_queued is not None and now <= self._last_queued:
            now = self._last_queued + _ONE_TICK
        self._last_queued = now
        self._store.enqueue(
            action.event,
            action.subject,
            action.severity,
            NotificationPayload(_marked(action.message or action.reason, self._dry_run)),
            now,
        )

    async def _send_tracker_action_or_keep_pending(
        self, session: SessionId, attempt: Attempt, action: TrackerAction
    ) -> None:
        key = (session, attempt)
        if key in self._failed:
            return
        try:
            refused = await self._send_tracker_action(action)
        except (PeerUnavailable, JiraError) as error:
            self._mark_attempt_failed(session, attempt, action, str(error))
            return
        if refused is not None:
            self._store.record_tracker_refusal(session, attempt, action, refused.status)
            self._mark_attempt_failed(session, attempt, action, _REFUSED)
            return
        self._store.remove_pending(session, attempt, action)

    async def _send_tracker_action(self, action: TrackerAction) -> Refused | None:
        """The refusal of the tracker, none when the action was made."""
        if isinstance(action, PostComment):
            answer = await self._tracker.comment(action.issue, action.text)
            return answer if isinstance(answer, Refused) else None
        moved = await self._tracker.move(action.ticket, action.transition)
        if isinstance(moved, Refused):
            return moved
        log_move_made(self._project, action)
        return None

    def _mark_attempt_failed(
        self, session: SessionId, attempt: Attempt, action: TrackerAction, error: str
    ) -> None:
        self._failed.add((session, attempt))
        logger.warning(
            "tracker.action_pending",
            extra={
                "event": "tracker.action_pending",
                "project": str(self._project),
                "session": str(session),
                "attempt": str(attempt),
                "ticket": str(_ticket_of(action)),
                "error": error,
            },
        )


def _marked(text: str, dry_run: bool) -> str:
    return f"[dry-run] {text}" if dry_run else text


def _ticket_of(action: TrackerAction) -> TicketKey:
    return action.ticket if isinstance(action, MoveTicket) else action.issue
