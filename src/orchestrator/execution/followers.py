"""The tasks that follow running sessions until they are collected."""

import asyncio
import logging
from datetime import timedelta
from typing import Protocol

from orchestrator.core.model.attempts import AttemptRecord
from orchestrator.core.model.values import ProjectId
from orchestrator.execution.fields import attempt_fields
from orchestrator.sessions.collector import SessionCollector

logger = logging.getLogger(__name__)


class Following(Protocol):
    """What the daemon asks of whoever follows sessions: whether it still does, and to let go
    of them at a stop."""

    def is_following(self) -> bool: ...

    async def abandon_followers(self) -> None: ...


class SessionFollowers:
    """Each session handed to `follow` is collected by a task of its own. A collection that
    raises is logged as `session.follow_failed` and leaves the attempt at its last completed
    write."""

    def __init__(self, collector: SessionCollector) -> None:
        self._collector = collector
        self._following: set[asyncio.Task[None]] = set()

    def follow(
        self,
        project: ProjectId,
        running: AttemptRecord,
        *,
        sidecar_ready: timedelta | None = None,
        queue_wait: timedelta | None = None,
    ) -> None:
        task = asyncio.create_task(
            self._collect_safely(project, running, sidecar_ready, queue_wait)
        )
        self._following.add(task)
        task.add_done_callback(self._following.discard)

    def is_following(self) -> bool:
        """Whether some session handed over so far is still being followed."""
        return bool(self._following)

    async def abandon_followers(self) -> None:
        """Stops following the sessions handed over so far; their runners keep running and the
        attempts stay as they are, for whoever follows them next."""
        followers = list(self._following)
        for task in followers:
            task.cancel()
        await asyncio.gather(*followers, return_exceptions=True)

    async def wait_until_collected(self) -> None:
        """Waits until every session handed over so far is collected, or could not be."""
        await asyncio.gather(*self._following)

    async def _collect_safely(
        self,
        project: ProjectId,
        running: AttemptRecord,
        sidecar_ready: timedelta | None,
        queue_wait: timedelta | None,
    ) -> None:
        try:
            await self._collector.collect(
                project, running, sidecar_ready_duration=sidecar_ready, queue_wait=queue_wait
            )
        except Exception:
            logger.warning(
                "session.follow_failed",
                extra=attempt_fields("session.follow_failed", project, running),
                exc_info=True,
            )
