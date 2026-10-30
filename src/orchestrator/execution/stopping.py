"""The stop of the runner of a session."""

import dataclasses
import logging
from datetime import timedelta

from orchestrator.core.model.attempts import AttemptRecord
from orchestrator.core.model.decision import StopSession
from orchestrator.core.model.values import ProjectId
from orchestrator.core.ports.engine import (
    ContainerEngine,
    ContainerRole,
    EngineUnavailable,
    NoSuchContainer,
)
from orchestrator.core.ports.store import Store
from orchestrator.execution.fields import attempt_fields
from orchestrator.execution.lookup import stored_attempt

logger = logging.getLogger(__name__)


class RunnerStop:
    """A stop writes its cause on the attempt first, so that a restart still computes
    `timed_out` or `cancelled`, then stops the runner waiting `stop_grace`. A container already
    gone, or an engine that does not answer, leaves the cause in place and is logged as a
    warning: the next reconcile decides again."""

    def __init__(self, store: Store, engine: ContainerEngine, stop_grace: timedelta) -> None:
        self._store = store
        self._engine = engine
        self._stop_grace = stop_grace

    async def stop(self, project: ProjectId, action: StopSession) -> bool:
        """Whether the engine answered: it did not when it was unavailable."""
        attempt = stored_attempt(self._store, project, action.session, action.attempt)
        stopping = dataclasses.replace(attempt, stop_cause=action.cause)
        self._store.save_attempt(project, stopping)
        try:
            await self._engine.stop(action.session, ContainerRole.RUNNER, self._stop_grace)
        except NoSuchContainer:
            self._warn("session.stop_container_gone", project, stopping, action)
        except EngineUnavailable as unavailable:
            self._warn("session.stop_failed", project, stopping, action, error=str(unavailable))
            return False
        return True

    def _warn(
        self,
        event: str,
        project: ProjectId,
        attempt: AttemptRecord,
        action: StopSession,
        **more: str,
    ) -> None:
        extra = {**attempt_fields(event, project, attempt), "cause": action.cause.value, **more}
        logger.warning(event, extra=extra)
