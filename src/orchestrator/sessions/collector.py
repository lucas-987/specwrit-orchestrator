"""Collecting a session attempt whose runner is running: keep what it did, then remove it."""

import contextlib
import dataclasses
import logging
from datetime import timedelta

from orchestrator.core.model.attempts import AttemptRecord, AttemptState, StopCause
from orchestrator.core.model.values import ProjectId, SessionId
from orchestrator.core.ports.engine import ContainerEngine, ContainerRole, NoSuchContainer
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import NoSuchAttempt, Store
from orchestrator.sessions.files import SessionFiles

logger = logging.getLogger(__name__)


class SessionCollector:
    """Follows the runner's output into `output.log` until the container ends, reads its exit
    code, writes `exit` and `meta.json`, and moves the attempt to `collecting` in the store
    with its exit code and end time. Only then are the runner and the sidecar removed, the
    runner first: what the outcome is read from is kept before anything is destroyed. Both
    removals are attempted even when the first fails, and the first error is raised. A sidecar
    already gone is no failure. The outcome is not computed here: the next reconcile does.

    The collector owns the state, exit code and end time of the attempt; it keeps the stop cause
    the store holds when it saves, since a stop writes it while the session runs."""

    def __init__(
        self,
        engine: ContainerEngine,
        store: Store,
        clock: Clock,
        files: SessionFiles,
        *,
        stop_grace: timedelta,
    ) -> None:
        self._engine = engine
        self._store = store
        self._clock = clock
        self._files = files
        self._stop_grace = stop_grace

    async def collect(self, project: ProjectId, running: AttemptRecord) -> AttemptRecord:
        session, attempt = running.session, running.attempt
        with self._files.open_output_writer(session, attempt) as write:
            await self._engine.follow(session, ContainerRole.RUNNER, write)
        code = await self._engine.wait(session, ContainerRole.RUNNER)
        self._files.write_exit(session, attempt, code)
        now = self._clock.now()
        collecting = dataclasses.replace(
            running,
            state=AttemptState.COLLECTING,
            exit_code=code,
            ended_at=now,
            stop_cause=self._stored_stop_cause(project, running),
        )
        self._files.write_meta(collecting)
        self._store.save_attempt(project, collecting)
        self._store.record_transition(
            session, attempt, AttemptState.COLLECTING, now, "container exited"
        )
        await self._remove_both(session)
        return collecting

    def _stored_stop_cause(self, project: ProjectId, running: AttemptRecord) -> StopCause | None:
        """A stop writes its cause while the follow holds the record it started with: the cause
        is read again, so that saving the collected attempt does not erase it."""
        stored = {(one.session, one.attempt): one for one in self._store.attempts(project)}
        try:
            return stored[(running.session, running.attempt)].stop_cause
        except KeyError:
            raise NoSuchAttempt(running.session, running.attempt) from None

    async def _remove_both(self, session: SessionId) -> None:
        """Both removals are attempted whatever the first does; the first error is raised."""
        failure: Exception | None = None
        try:
            await self._engine.remove(session, ContainerRole.RUNNER)
        except Exception as error:
            failure = error
        try:
            with contextlib.suppress(NoSuchContainer):
                await self._engine.stop(session, ContainerRole.SIDECAR, self._stop_grace)
        except Exception as error:
            if failure is None:
                failure = error
            else:
                logger.warning(
                    "collection.removal_failed",
                    extra={"event": "collection.removal_failed", "session": str(session)},
                    exc_info=True,
                )
        if failure is not None:
            raise failure
