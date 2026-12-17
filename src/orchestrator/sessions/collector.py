"""Collecting a session attempt whose runner is running: keep what it did, then remove it."""

import contextlib
import dataclasses
import logging
from collections.abc import Mapping
from datetime import timedelta

from orchestrator.config.model import Profile
from orchestrator.core.model.attempts import AttemptRecord, AttemptState, StopCause
from orchestrator.core.model.output import ParsedOutput
from orchestrator.core.model.values import ProjectId, SessionId
from orchestrator.core.ports.engine import ContainerEngine, ContainerRole, NoSuchContainer
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import Store
from orchestrator.parsers import ParserSettings, parser_for
from orchestrator.sessions.files import SessionFiles
from orchestrator.sessions.measures import measure

logger = logging.getLogger(__name__)

PLAIN = "plain"


class SessionCollector:
    """Follows the runner's output into `output.log` until the container ends, reads its exit
    code, writes `exit` and `meta.json`, and moves the attempt to `collecting` in the store
    with its exit code and end time. Only then are the runner and the sidecar removed, the
    runner first: what the outcome is read from is kept before anything is destroyed. Both
    removals are attempted even when the first fails, and the first error is raised. A sidecar
    already gone is no failure. The outcome is not computed here: the next reconcile does.

    The follow starts after the last line `output.log` already holds, so that a collection taken
    up again after a restart repeats no line and misses none.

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
        profiles: Mapping[str, Profile],
        parser_settings: ParserSettings,
    ) -> None:
        self._engine = engine
        self._store = store
        self._clock = clock
        self._files = files
        self._stop_grace = stop_grace
        self._profiles = profiles
        self._parser_settings = parser_settings

    async def collect(
        self,
        project: ProjectId,
        running: AttemptRecord,
        *,
        sidecar_ready_duration: timedelta | None,
        queue_wait: timedelta | None = None,
    ) -> AttemptRecord:
        session, attempt = running.session, running.attempt
        since = self._files.last_timestamp(session, attempt)
        with self._files.open_output_writer(session, attempt) as write:
            await self._engine.follow(session, ContainerRole.RUNNER, write, since)
        code = await self._engine.wait(session, ContainerRole.RUNNER)
        self._files.write_exit(session, attempt, code)
        parsed = self._parse(project, running)
        self._files.write_parsed(session, attempt, parsed)
        now = self._clock.now()
        metrics = measure(
            parsed,
            self._store.transitions(session, attempt),
            now,
            sidecar_ready_duration,
            queue_wait,
        )
        # The metrics go first: a crash after the attempt is `collecting` would leave it with none,
        # and nothing redoes the collection of an attempt in that state.
        self._store.save_metrics(session, attempt, metrics)
        collecting = dataclasses.replace(
            running,
            state=AttemptState.COLLECTING,
            exit_code=code,
            ended_at=now,
            output=parsed,
            stop_cause=self._stored_stop_cause(project, running),
        )
        self._files.write_meta(collecting)
        self._store.save_attempt(project, collecting)
        self._store.record_transition(
            session, attempt, AttemptState.COLLECTING, now, "container exited"
        )
        await self._remove_both(session)
        return collecting

    def _parse(self, project: ProjectId, running: AttemptRecord) -> ParsedOutput:
        profile = self._profiles.get(running.profile)
        output_format = PLAIN if profile is None else profile.output_format
        parsed = parser_for(output_format, self._parser_settings)(
            self._files.read_output(running.session, running.attempt)
        )
        logger.log(
            logging.WARNING if parsed.skipped_lines else logging.INFO,
            "session.parsed",
            extra={
                "event": "session.parsed",
                "project": str(project),
                "session": str(running.session),
                "attempt": str(running.attempt),
                "format": output_format,
                "partial": parsed.partial,
                "skipped_lines": parsed.skipped_lines,
            },
        )
        return parsed

    def _stored_stop_cause(self, project: ProjectId, running: AttemptRecord) -> StopCause | None:
        """A stop writes its cause while the follow holds the record it started with: the cause
        is read again, so that saving the collected attempt does not erase it."""
        stored = {(one.session, one.attempt): one for one in self._store.attempts(project)}
        # `save_metrics` ran first and refused an attempt the store does not hold.
        return stored[(running.session, running.attempt)].stop_cause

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
