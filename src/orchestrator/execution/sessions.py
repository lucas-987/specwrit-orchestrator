"""The steps `act` takes for a session: its start, its follow and the stop of its runner."""

import dataclasses
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.errors import AnswerLost, JiraError, TransitionUnconfirmed
from orchestrator.config.model import Runner
from orchestrator.core.model.attempts import (
    TRANSITION_ACCEPTED_PENDING,
    TRANSITION_CONFIRMATION_PENDING,
    AttemptRecord,
    AttemptState,
    PublishingAttempt,
    Situation,
    TicketAttempt,
    TicketSituation,
)
from orchestrator.core.model.decision import StartSession, StopSession
from orchestrator.core.model.snapshot import Preconditions
from orchestrator.core.model.tracker_actions import (
    ActionResult,
    Moved,
    MoveTicket,
    PostComment,
    Refused,
)
from orchestrator.core.model.values import ProjectId, TicketKey
from orchestrator.core.ports.engine import (
    ContainerEngine,
    ContainerRole,
    EngineUnavailable,
    container_name,
)
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import Store
from orchestrator.core.ports.tracker import Tracker
from orchestrator.core.session.preparation import MaintenanceStep, Preparation, prepare
from orchestrator.execution.fields import attempt_fields
from orchestrator.execution.followers import SessionFollowers
from orchestrator.execution.moves import log_move_made
from orchestrator.execution.stopping import RunnerStop
from orchestrator.execution.transitions import save_and_log_transition
from orchestrator.observation.observer import ENGINE_UNREACHABLE
from orchestrator.sessions.collector import SessionCollector
from orchestrator.sessions.maintenance import MaintenanceRunner
from orchestrator.sessions.specs import StartRequest, maintenance_spec
from orchestrator.sessions.starter import SessionStarter

logger = logging.getLogger(__name__)


class UnknownTicket(LookupError):
    """The tracker does not know the ticket a session was decided for."""

    def __init__(self, ticket: TicketKey) -> None:
        super().__init__(f"the tracker does not know {ticket}")
        self.ticket = ticket


class TransitionPending(Exception):
    pass


@dataclass(frozen=True, kw_only=True)
class SessionSettings:
    """What starting a session takes from one project's configuration: the runner settings as
    the project resolves them, and the containers that must be running."""

    runner: Runner
    required_containers: tuple[str, ...] = ()


class SessionSteps:
    """A start records the attempt `requested`, then `preparing`, and every change after it, in
    the store and in the log. It checks the preconditions again, makes the tracker actions
    before the session, runs the maintenance steps in order, starts the containers and follows
    the session: the attempt is collected outside the call, by a task that
    `wait_until_collected` waits for.

    The first failure ends the attempt `failed` with its reason and nothing after it runs: a
    refused move leaves the ticket where it was and starts no container, a refused comment goes
    unnoticed. An uncertain tracker move stays in preparation for confirmation. Container ids
    are the derived container names: the engine does not hand over its own.

    A stop is delegated to `RunnerStop`; `stop` here drops the bool it returns (whether the
    engine answered), which the reconcile does not need and the operator's stop does.

    Writers of an attempt: a stop owns `stop_cause` only and changes nothing else; the collector,
    running meanwhile, owns the state, exit code and end time and reads the cause again from the
    store before it saves. A start owns the whole record until the attempt is `running`."""

    def __init__(
        self,
        *,
        tracker: Tracker,
        engine: ContainerEngine,
        store: Store,
        clock: Clock,
        starter: SessionStarter,
        maintenance: MaintenanceRunner,
        collector: SessionCollector,
        stop_grace: timedelta,
        settings: Mapping[ProjectId, SessionSettings],
        eligible_since: Mapping[TicketKey, datetime] | None = None,
    ) -> None:
        self._tracker = tracker
        self._engine = engine
        self._store = store
        self._clock = clock
        self._starter = starter
        self._maintenance = maintenance
        self._followers = SessionFollowers(collector)
        self._runner_stop = RunnerStop(store, engine, stop_grace)
        self._settings = settings
        self._eligible_since = {} if eligible_since is None else eligible_since

    async def start(self, project: ProjectId, action: StartSession) -> None:
        settings = self._settings[project]
        profile = settings.runner.profiles[action.profile]
        request = StartRequest(
            start=action, project=project, profile=profile, runner=settings.runner
        )
        requested = await self._new_attempt_record(action, profile.image)
        attempt = self._save_and_log_transition(project, requested, action.reason, None)
        attempt = self._transition_to(project, attempt, AttemptState.PREPARING, "preparing")
        try:
            attempt, prepared = await self._run_preparation(
                project, request, attempt, settings.required_containers
            )
        except TransitionPending:
            return
        if prepared.state is AttemptState.FAILED:
            self._fail_attempt(project, attempt, prepared.reason)
            return
        attempt = self._transition_to(project, attempt, AttemptState.STARTING, prepared.reason)
        try:
            result = await self._starter.start(request)
        except Exception as error:
            self._warn("session.start_failed", project, attempt, error=str(error))
            self._fail_attempt(project, attempt, f"start failed: {error}")
            return
        if result.state is AttemptState.FAILED:
            self._fail_attempt(project, attempt, result.reason)
            return
        sidecar = container_name(action.session, ContainerRole.SIDECAR)
        running = self._transition_to(
            project,
            attempt,
            AttemptState.RUNNING,
            result.reason,
            started_at=self._clock.now(),
            container_id=container_name(action.session, ContainerRole.RUNNER),
            sidecar_id=sidecar if profile.sidecar else None,
        )
        self._followers.follow(
            project,
            running,
            sidecar_ready=result.sidecar_ready_duration,
            queue_wait=self._queue_wait(action, requested),
        )

    def is_following(self) -> bool:
        """Whether some session started so far is still being followed."""
        return self._followers.is_following()

    async def abandon_followers(self) -> None:
        """Stops following the sessions started so far; their runners keep running and the
        attempts stay as they are, for whoever follows them next."""
        await self._followers.abandon_followers()

    async def wait_until_collected(self) -> None:
        """Waits until every session started so far is collected, or could not be."""
        await self._followers.wait_until_collected()

    async def stop(self, project: ProjectId, action: StopSession) -> None:
        await self._runner_stop.stop(project, action)

    async def _new_attempt_record(self, action: StartSession, image: str) -> AttemptRecord:
        common: dict[str, Any] = {
            "session": action.session,
            "attempt": action.attempt,
            "milestone": action.milestone,
            "state": AttemptState.REQUESTED,
            "requested_at": self._clock.now(),
            "profile": action.profile,
            "image": image,
            "argv": action.argv,
            "counts_against_budget": action.counts_against_budget,
        }
        if action.ticket is None:
            return PublishingAttempt(**common)
        seen = await self._tracker.state_of(action.ticket)
        if isinstance(seen, Refused):
            raise UnknownTicket(action.ticket)
        return TicketAttempt(
            **common,
            ticket=action.ticket,
            situation=cast(TicketSituation, action.situation),
            request_state_entered_at=seen.entered_at,
        )

    async def _run_preparation(
        self,
        project: ProjectId,
        request: StartRequest,
        attempt: AttemptRecord,
        required: tuple[str, ...],
    ) -> tuple[AttemptRecord, Preparation]:
        preconditions = await self._check_required_containers(required)
        results: list[ActionResult] = []
        codes: list[int] = []
        while True:
            preparation = prepare(request.start, preconditions, results, codes)
            step = preparation.next
            if step is None:
                return attempt, preparation
            if isinstance(step, MaintenanceStep):
                try:
                    codes.append(await self._run_maintenance_step(request, attempt, step))
                except Exception as error:
                    self._warn(
                        "session.step_failed", project, attempt, step=step.name, error=str(error)
                    )
                    cause = f"the maintenance step {step.name} could not run: {error}"
                    failed = dataclasses.replace(
                        preparation,
                        state=AttemptState.FAILED,
                        reason=f"preparation failed: {cause}",
                    )
                    return attempt, failed
            elif isinstance(step, PostComment):
                results.append(await self._post_comment(project, attempt, step))
            else:
                attempt = dataclasses.replace(
                    attempt, outcome_reason=TRANSITION_CONFIRMATION_PENDING,
                    pending_tracker_actions=(step,),
                )
                self._store.save_attempt(project, attempt)
                result = await self._move_ticket(project, attempt, step)
                if (
                    isinstance(result, Moved)
                    and result.entered_at == attempt.request_state_entered_at
                ):
                    raise TransitionPending
                entered = result.entered_at if isinstance(result, Moved) else None
                attempt = dataclasses.replace(
                    attempt, outcome_reason=None, pending_tracker_actions=(),
                    moved_state_entered_at=entered,
                )
                self._store.save_attempt(project, attempt)
                results.append(result)

    async def _check_required_containers(self, required: tuple[str, ...]) -> Preconditions:
        try:
            running = await self._engine.running(required)
        except EngineUnavailable:
            return Preconditions(failures=(ENGINE_UNREACHABLE,))
        return Preconditions(failures=tuple(name for name in required if name not in running))

    async def _run_maintenance_step(
        self, request: StartRequest, attempt: AttemptRecord, step: MaintenanceStep
    ) -> int:
        spec = maintenance_spec(request, request.runner.maintenance[step.name])
        return await self._maintenance.run(attempt.session, attempt.attempt, step, spec)

    async def _post_comment(
        self, project: ProjectId, attempt: AttemptRecord, action: PostComment
    ) -> ActionResult:
        try:
            return await self._tracker.comment(action.issue, action.text)
        except (PeerUnavailable, JiraError) as error:
            self._warn_tracker_action_failed(project, attempt, action.issue, error)
            return Refused()

    async def _move_ticket(
        self, project: ProjectId, attempt: AttemptRecord, action: MoveTicket
    ) -> Moved | Refused:
        try:
            moved = await self._tracker.move(action.ticket, action.transition)
        except TransitionUnconfirmed as error:
            self._warn_tracker_action_failed(project, attempt, action.ticket, error)
            self._store.save_attempt(
                project, dataclasses.replace(attempt, outcome_reason=TRANSITION_ACCEPTED_PENDING)
            )
            raise TransitionPending from error
        except AnswerLost as error:
            self._warn_tracker_action_failed(project, attempt, action.ticket, error)
            raise TransitionPending from error
        except (PeerUnavailable, JiraError) as error:
            self._warn_tracker_action_failed(project, attempt, action.ticket, error)
            raise TransitionPending from error
        if not isinstance(moved, Refused):
            log_move_made(project, action)
        return moved

    def _queue_wait(self, action: StartSession, requested: AttemptRecord) -> timedelta | None:
        """How long a ticket waited between the first reconcile that found it eligible and the
        request of its first session; none for any other session, and for a ticket the caller
        did not see eligible."""
        if action.situation is not Situation.START_TICKET or action.ticket is None:
            return None
        eligible = self._eligible_since.get(action.ticket)
        return None if eligible is None else requested.requested_at - eligible

    def _save_and_log_transition(
        self,
        project: ProjectId,
        attempt: AttemptRecord,
        reason: str,
        previous: AttemptState | None,
    ) -> AttemptRecord:
        return save_and_log_transition(self._store, self._clock, project, attempt, reason, previous)

    def _transition_to(
        self,
        project: ProjectId,
        attempt: AttemptRecord,
        state: AttemptState,
        reason: str,
        **changes: Any,
    ) -> AttemptRecord:
        advanced = dataclasses.replace(attempt, state=state, **changes)
        return self._save_and_log_transition(project, advanced, reason, attempt.state)

    def _fail_attempt(self, project: ProjectId, attempt: AttemptRecord, reason: str) -> None:
        self._transition_to(
            project,
            attempt,
            AttemptState.FAILED,
            reason,
            ended_at=self._clock.now(),
            outcome_reason=reason,
        )

    def _warn_tracker_action_failed(
        self, project: ProjectId, attempt: AttemptRecord, ticket: TicketKey, error: Exception
    ) -> None:
        self._warn(
            "session.tracker_action_failed", project, attempt, ticket=str(ticket), error=str(error)
        )

    def _warn(self, event: str, project: ProjectId, attempt: AttemptRecord, **more: str) -> None:
        logger.warning(event, extra={**attempt_fields(event, project, attempt), **more})
