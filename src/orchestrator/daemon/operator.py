"""The actions of the operator, applied to the store by the daemon's loop."""

import logging
from collections.abc import Awaitable, Callable

from orchestrator.api.actions import ActionRefused
from orchestrator.config import Config
from orchestrator.core.model.snapshot import Pause, PauseCause
from orchestrator.core.model.values import ProjectId, TicketKey
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import Store
from orchestrator.execution.releasing import release_ticket

logger = logging.getLogger(__name__)

type Apply = Callable[[Callable[[], Awaitable[None]]], Awaitable[None]]


class OperatorActions:
    """`apply` runs the work it is given between two reconciles and returns when it is done;
    the work reads the configuration the daemon runs then."""

    def __init__(
        self, *, store: Store, clock: Clock, config: Callable[[], Config], apply: Apply
    ) -> None:
        self._store = store
        self._clock = clock
        self._config = config
        self._apply = apply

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

    async def release(self, ticket: str) -> None:
        async def work() -> None:
            key = TicketKey(ticket)
            for project in self._config().projects:
                name = ProjectId(project)
                if any(hold.ticket == key for hold in self._store.holds(name)):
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

    def _known(self, project: str) -> ProjectId:
        if project not in self._config().projects:
            raise ActionRefused(404, "not_found", f"no project {project}")
        return ProjectId(project)
