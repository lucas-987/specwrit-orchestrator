"""Starting a session attempt: its sidecar, when the profile asks for one, then its runner."""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import timedelta

from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.values import SessionId
from orchestrator.core.ports.engine import (
    ContainerEngine,
    ContainerExists,
    ContainerRole,
    NoSuchContainer,
)
from orchestrator.core.ports.runtime import Clock
from orchestrator.sessions.specs import StartRequest, probe_spec, runner_spec, sidecar_spec

type Sleep = Callable[[timedelta], Awaitable[None]]

_NONE_LEFT = timedelta(0)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StartResult:
    """The state the attempt leaves `starting` for, and why. `sidecar_ready_duration` is the time
    from the start of the sidecar to its first successful probe, None without a sidecar or when
    it never became ready."""

    state: AttemptState
    reason: str
    sidecar_ready_duration: timedelta | None = None


class SessionStarter:
    """The sidecar of a session starts first and is probed every `poll_interval` until the
    probe succeeds or the readiness timeout passes; the runner starts only then. A start the
    engine refuses, or a sidecar never ready, fails the attempt and removes the sidecar (waiting
    `stop_grace` for it); any other error, and a cancellation, removes the sidecar and is raised
    again, whatever the removal does. A removal that fails never changes the outcome: after a
    failed result the result is still returned, after another error the first error stays; the
    removal error is dropped and logged as a warning."""

    def __init__(
        self,
        engine: ContainerEngine,
        clock: Clock,
        sleep: Sleep,
        *,
        stop_grace: timedelta,
        poll_interval: timedelta = timedelta(seconds=1),
    ) -> None:
        self._engine = engine
        self._clock = clock
        self._sleep = sleep
        self._stop_grace = stop_grace
        self._poll_interval = poll_interval

    async def start(self, request: StartRequest) -> StartResult:
        if not request.profile.sidecar:
            return await self._start_runner(request)
        sidecar_started = self._clock.now()
        try:
            await self._engine.start(sidecar_spec(request))
        except ContainerExists as refused:
            return _refused(refused)
        session = request.start.session
        try:
            if await self._ready(request):
                ready_after = self._clock.now() - sidecar_started
                result = replace(
                    await self._start_runner(request), sidecar_ready_duration=ready_after
                )
            else:
                result = StartResult(AttemptState.FAILED, "sidecar not ready")
        except BaseException:
            await self._discard_sidecar(session)
            raise
        if result.state is AttemptState.FAILED:
            await self._discard_sidecar(session)
        return result

    async def _start_runner(self, request: StartRequest) -> StartResult:
        try:
            await self._engine.start(runner_spec(request))
        except ContainerExists as refused:
            return _refused(refused)
        return StartResult(AttemptState.RUNNING, "runner started")

    async def _ready(self, request: StartRequest) -> bool:
        probe = probe_spec(request)
        deadline = self._clock.now() + request.runner.sidecar.readiness_timeout
        while (left := deadline - self._clock.now()) > _NONE_LEFT:
            try:
                async with asyncio.timeout(left.total_seconds()):
                    if (await self._engine.run_maintenance(probe)).code == 0:
                        return True
            except TimeoutError:
                return False
            left = deadline - self._clock.now()
            if left > _NONE_LEFT:
                await self._sleep(min(self._poll_interval, left))
        return False

    async def _discard_sidecar(self, session: SessionId) -> None:
        try:
            with contextlib.suppress(NoSuchContainer):
                await self._engine.stop(session, ContainerRole.SIDECAR, self._stop_grace)
        except Exception:
            logger.warning(
                "sidecar.removal_failed",
                extra={"event": "sidecar.removal_failed", "session": str(session)},
                exc_info=True,
            )


def _refused(refused: ContainerExists) -> StartResult:
    return StartResult(AttemptState.FAILED, f"start refused: {refused}")
