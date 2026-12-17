"""The actions of the operator, applied to the store by the daemon's loop."""

import logging
from collections.abc import Awaitable, Callable

from orchestrator.api.actions import ActionRefused
from orchestrator.api.reconciles import ReconcileRequest, RequestStore
from orchestrator.config import Config
from orchestrator.core.model.attempts import AttemptRecord, AttemptState, StopCause
from orchestrator.core.model.decision import StopSession
from orchestrator.core.model.snapshot import Pause, PauseCause
from orchestrator.core.model.values import ProjectId, TicketKey
from orchestrator.core.ports.engine import ContainerEngine
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import Store
from orchestrator.execution.releasing import release_ticket
from orchestrator.execution.stopping import RunnerStop

logger = logging.getLogger(__name__)

type Apply = Callable[[Callable[[], Awaitable[None]]], Awaitable[None]]


class OperatorActions:
    """`apply` runs the work it is given between two reconciles and returns when it is done;
    the work reads the configuration the daemon runs then."""

    def __init__(
        self,
        *,
        store: Store,
        clock: Clock,
        engine: Callable[[], ContainerEngine],
        config: Callable[[], Config],
        apply: Apply,
        requests: RequestStore,
        wake: Callable[[], None],
    ) -> None:
        self._store = store
        self._engine = engine
        self._clock = clock
        self._config = config
        self._apply = apply
        self._requests = requests
        self._wake = wake

    async def pause(self, project: str, reason: str | None) -> None:
        async def work() -> None:
            name = self._known(project)
            self._store.set_pause(
                name, Pause(cause=PauseCause.MANUAL, since=self._clock.now(), reason=reason)
            )
            logger.warning(
                "project.paused",
                extra={
                    "event": "project.paused",
                    "project": project,
                    "until": None,
                    "cause": PauseCause.MANUAL.value,
                },
            )

        await self._apply(work)

    async def resume(self, project: str) -> None:
        async def work() -> None:
            name = self._known(project)
            if self._store.pause(name) is None:
                return
            self._store.clear_pause(name)
            logger.info("project.resumed", extra={"event": "project.resumed", "project": project})

        await self._apply(work)

    async def stop(self, attempt: str) -> None:
        async def work() -> None:
            project, found = self._attempt(attempt)
            if found.state is not AttemptState.RUNNING:
                raise ActionRefused(
                    409, "conflict", f"attempt {attempt} is {found.state.value}, not running"
                )
            action = StopSession(
                rule="api.stop",
                reason=f"{attempt} was stopped by the operator",
                session=found.session,
                attempt=found.attempt,
                cause=StopCause.OPERATOR,
            )
            grace = self._config().sessions.stop_grace
            if not await RunnerStop(self._store, self._engine(), grace).stop(project, action):
                raise ActionRefused(503, "peer_unavailable", "the container engine did not answer")

        await self._apply(work)

    def _attempt(self, attempt: str) -> tuple[ProjectId, AttemptRecord]:
        for project in self._config().projects:
            name = ProjectId(project)
            for found in self._store.attempts(name):
                if found.id == attempt:
                    return name, found
        raise ActionRefused(404, "not_found", f"no attempt {attempt}")

    async def release(self, ticket: str) -> None:
        async def work() -> None:
            key = TicketKey(ticket)
            for project in self._config().projects:
                name = ProjectId(project)
                if any(hold.ticket == key for hold in self._store.holds(name)):
                    self._store.put_release(name, key, self._clock.now())
                    release_ticket(self._store, name, key)
                    return
            raise ActionRefused(404, "not_found", f"{ticket} is not held")

        await self._apply(work)

    async def set_kill_switch(self, enabled: bool) -> None:
        async def work() -> None:
            self._store.set_kill_switch(enabled)

        await self._apply(work)

    def kill_switch(self) -> bool:
        return self._store.kill_switch()

    def request_reconcile(self, project: str, dry_run: bool) -> ReconcileRequest:
        self._known(project)
        if not self._config().projects[project].enabled:
            raise ActionRefused(409, "conflict", f"project {project} is disabled")
        request = self._requests.submit(project, dry_run)
        self._wake()
        return request

    def reconcile_request(self, request_id: str) -> ReconcileRequest:
        request = self._requests.get(request_id)
        if request is None:
            raise ActionRefused(404, "not_found", f"no reconcile request {request_id}")
        return request

    def _known(self, project: str) -> ProjectId:
        if project not in self._config().projects:
            raise ActionRefused(404, "not_found", f"no project {project}")
        return ProjectId(project)
