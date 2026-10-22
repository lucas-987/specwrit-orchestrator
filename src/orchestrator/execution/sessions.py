"""The steps `act` takes for a session: the stop of its runner."""

import dataclasses
import logging
from datetime import timedelta

from orchestrator.core.model.decision import StopSession
from orchestrator.core.model.values import ProjectId
from orchestrator.core.ports.engine import (
    ContainerEngine,
    ContainerRole,
    EngineUnavailable,
    NoSuchContainer,
)
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import Store
from orchestrator.execution.lookup import stored_attempt

logger = logging.getLogger(__name__)


class SessionSteps:
    """A stop writes its cause on the attempt first, so that a restart still computes
    `timed_out` or `cancelled`, then stops the runner waiting `stop_grace`. A container already
    gone, or an engine that does not answer, leaves the cause in place and is logged as a
    warning: the next reconcile decides again."""

    def __init__(
        self,
        *,
        engine: ContainerEngine,
        store: Store,
        clock: Clock,
        stop_grace: timedelta,
    ) -> None:
        self._engine = engine
        self._store = store
        self._clock = clock
        self._stop_grace = stop_grace

    async def stop(self, project: ProjectId, action: StopSession) -> None:
        attempt = stored_attempt(self._store, project, action.session, action.attempt)
        self._store.save_attempt(project, dataclasses.replace(attempt, stop_cause=action.cause))
        try:
            await self._engine.stop(action.session, ContainerRole.RUNNER, self._stop_grace)
        except NoSuchContainer:
            self._warn("session.stop_container_gone", project, action)
        except EngineUnavailable as unavailable:
            self._warn("session.stop_failed", project, action, error=str(unavailable))

    def _warn(self, event: str, project: ProjectId, action: StopSession, **more: str) -> None:
        logger.warning(
            event,
            extra={
                "event": event,
                "project": str(project),
                "session": str(action.session),
                "attempt": str(action.attempt),
                "cause": action.cause.value,
                **more,
            },
        )
