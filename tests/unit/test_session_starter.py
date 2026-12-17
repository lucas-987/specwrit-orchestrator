import asyncio
import logging
from dataclasses import dataclass, field, replace
from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import (
    Container,
    ContainerEngine,
    ContainerRole,
    ContainerSpec,
    EngineUnavailable,
    MaintenanceRun,
)
from orchestrator.core.session.profiles import MissingValue
from orchestrator.sessions.specs import IncompleteSidecar, StartRequest
from orchestrator.sessions.starter import SessionStarter, StartResult
from support.fakes import FakeEngine, ManualTime, Stopped
from support.sessions import a_profile, a_request, a_runner, a_sidecar, with_sidecar

SESSION = SessionId("ALPHA-10")
GRACE = timedelta(seconds=30)
SECOND = timedelta(seconds=1)
STARTED = StartResult(AttemptState.RUNNING, "runner started")
NOT_READY = StartResult(AttemptState.FAILED, "sidecar not ready")
RUNNER_REFUSED = StartResult(
    AttemptState.FAILED,
    "start refused: a runner container of the session ALPHA-10 already exists",
)
REMOVAL_FAILED = "sidecar.removal_failed"


@dataclass
class HangingProbe(FakeEngine):
    """A readiness probe that never answers."""

    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun:
        await super().run_maintenance(spec)
        await asyncio.Event().wait()
        return MaintenanceRun(0)


@dataclass
class CrashingSidecar(FakeEngine):
    """The sidecar, started with `--rm`, is gone when the first probe has run."""

    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun:
        self._present.clear()
        return await super().run_maintenance(spec)


@dataclass
class FailingStart(FakeEngine):
    """The start of one role fails the way an unreachable engine does."""

    role: ContainerRole = ContainerRole.RUNNER

    async def start(self, spec: ContainerSpec) -> None:
        if spec.container.role is self.role:
            self.calls.append(f"start {spec.container.role}")
            raise EngineUnavailable("the engine went away")
        await super().start(spec)


@dataclass
class FailingProbe(FakeEngine):
    """The engine stops answering while the readiness probe runs."""

    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun:
        await super().run_maintenance(spec)
        raise EngineUnavailable("the probe went unanswered")


@dataclass
class FailingStartAndStop(FailingStart):
    """The runner start fails and so does the removal of the sidecar."""

    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None:
        await super().stop(session, role, grace)
        raise EngineUnavailable("the removal failed")


@dataclass
class FailingStop(FakeEngine):
    """The removal of a container fails the way an unreachable engine does."""

    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None:
        await super().stop(session, role, grace)
        raise EngineUnavailable("the removal failed")


@dataclass
class HangingProbeAndFailingStop(HangingProbe, FailingStop):
    """A probe that never answers, and a removal that fails."""


@dataclass
class SlowRunnerStart(FakeEngine):
    """Starting the runner takes `duration`."""

    time: ManualTime = field(default_factory=ManualTime)
    duration: timedelta = SECOND

    async def start(self, spec: ContainerSpec) -> None:
        await super().start(spec)
        if spec.container.role is ContainerRole.RUNNER:
            self.time.advance(self.duration)


@dataclass
class SlowProbes(FakeEngine):
    """Each readiness probe takes `duration` and fails."""

    time: ManualTime = field(default_factory=ManualTime)
    duration: timedelta = SECOND

    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun:
        await super().run_maintenance(spec)
        self.time.advance(self.duration)
        return MaintenanceRun(1)


def starter(
    engine: ContainerEngine, time: ManualTime, interval: timedelta = SECOND
) -> SessionStarter:
    return SessionStarter(engine, time, time.sleep, stop_grace=GRACE, poll_interval=interval)


def sidecar_request(timeout: timedelta = timedelta(seconds=5)) -> StartRequest:
    request = with_sidecar(
        a_request(runner=a_runner(network="agents")),
        readiness_timeout=timeout,
        privileged=True,
    )
    return replace(request, profile=a_profile(sidecar=True, network="agents"))


def labels(attempt: int, role: ContainerRole) -> Container:
    return Container(
        session=SESSION,
        attempt=Attempt(attempt),
        project=ProjectId("alpha"),
        situation=Situation.START_TICKET,
        role=role,
    )


@pytest.mark.scenario("M2-S01")
async def test_the_sidecar_is_ready_before_the_runner_starts() -> None:
    """The sidecar is ready before the runner starts."""
    engine = FakeEngine(maintenance_exit_codes=[1, 1, 0])
    time = ManualTime()

    result = await starter(engine, time).start(sidecar_request())

    assert result == replace(STARTED, sidecar_ready_duration=2 * SECOND)
    assert engine.calls == [
        "start sidecar",
        "run maintenance",
        "run maintenance",
        "run maintenance",
        "start runner",
    ]
    assert [(s.container, s.image) for s in engine.started] == [
        (labels(1, ContainerRole.SIDECAR), "docker:dind"),
        (labels(1, ContainerRole.RUNNER), "agent-runner"),
    ]
    assert engine.stopped == []


async def test_a_sidecar_ready_at_its_first_probe_has_a_readiness_duration_of_zero() -> None:
    result = await starter(FakeEngine(), ManualTime()).start(sidecar_request())

    assert result == replace(STARTED, sidecar_ready_duration=timedelta(0))


async def test_the_readiness_duration_ends_at_the_probe_not_at_the_runner_start() -> None:
    time = ManualTime()
    engine = SlowRunnerStart(
        time=time, duration=timedelta(seconds=10), maintenance_exit_codes=[1, 0]
    )

    result = await starter(engine, time).start(sidecar_request())

    assert result == replace(STARTED, sidecar_ready_duration=SECOND)


async def test_the_probe_is_retried_every_interval_until_it_succeeds() -> None:
    engine = FakeEngine(maintenance_exit_codes=[1, 7])
    time = ManualTime()

    await starter(engine, time, interval=timedelta(seconds=2)).start(sidecar_request())

    assert [spec.image for spec in engine.maintenance] == ["agent-runner"] * 3
    assert time.slept == [timedelta(seconds=2)] * 2


async def test_a_probe_that_succeeds_just_before_the_timeout_starts_the_runner() -> None:
    engine = FakeEngine(maintenance_exit_codes=[1, 1, 1, 1, 0])
    time = ManualTime()

    result = await starter(engine, time).start(sidecar_request(timedelta(seconds=5)))

    assert result == replace(STARTED, sidecar_ready_duration=4 * SECOND)
    assert len(engine.maintenance) == 5
    assert time.slept == [SECOND] * 4


@pytest.mark.scenario("M2-S03")
async def test_a_sidecar_that_never_becomes_ready_fails_the_attempt() -> None:
    """A sidecar that never becomes ready fails the attempt."""
    engine = FakeEngine(maintenance_exit_codes=[1] * 50)
    time = ManualTime()

    result = await starter(engine, time).start(sidecar_request(timedelta(seconds=5)))

    assert result == NOT_READY
    assert [spec.container.role for spec in engine.started] == [ContainerRole.SIDECAR]
    assert engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]
    assert await engine.containers() == []
    assert len(engine.maintenance) == 5
    assert time.slept == [SECOND] * 5


async def test_the_last_wait_is_cut_to_the_time_left() -> None:
    engine = FakeEngine(maintenance_exit_codes=[1] * 50)
    time = ManualTime()

    result = await starter(engine, time, interval=timedelta(seconds=2)).start(
        sidecar_request(timedelta(seconds=5))
    )

    assert result == NOT_READY
    assert len(engine.maintenance) == 3
    assert time.slept == [timedelta(seconds=2), timedelta(seconds=2), SECOND]


async def test_no_wait_follows_a_probe_that_used_up_the_time() -> None:
    time = ManualTime()
    engine = SlowProbes(time=time, duration=timedelta(seconds=6))

    result = await starter(engine, time).start(sidecar_request(timedelta(seconds=5)))

    assert result == NOT_READY
    assert len(engine.maintenance) == 1
    assert time.slept == []


async def test_no_wait_follows_a_probe_that_ends_exactly_at_the_timeout() -> None:
    time = ManualTime()
    engine = SlowProbes(time=time, duration=timedelta(seconds=5))

    result = await starter(engine, time).start(sidecar_request(timedelta(seconds=5)))

    assert result == NOT_READY
    assert len(engine.maintenance) == 1
    assert time.slept == []


async def test_a_probe_that_does_not_answer_before_the_timeout_ends_the_wait() -> None:
    engine = HangingProbe()
    time = ManualTime()

    result = await starter(engine, time).start(sidecar_request(timedelta(milliseconds=50)))

    assert result == NOT_READY
    assert len(engine.maintenance) == 1
    assert time.slept == []
    assert engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]


async def test_a_cancelled_start_removes_the_sidecar_and_stays_cancelled() -> None:
    engine = HangingProbe()
    task = asyncio.create_task(starter(engine, ManualTime()).start(sidecar_request()))
    while not engine.maintenance:
        await asyncio.sleep(0)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert engine.calls == ["start sidecar", "run maintenance", "stop sidecar"]
    assert engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]
    assert await engine.containers() == []


def assert_the_removal_failure_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    [record] = [r for r in caplog.records if r.name == "orchestrator.sessions.starter"]
    assert (record.levelno, record.getMessage()) == (logging.WARNING, REMOVAL_FAILED)
    assert (record.__dict__["event"], record.__dict__["session"]) == (REMOVAL_FAILED, "ALPHA-10")
    assert isinstance(record.exc_info, tuple)
    assert (record.exc_info[0], str(record.exc_info[1])) == (
        EngineUnavailable,
        "the removal failed",
    )


async def test_a_removal_that_fails_does_not_hide_the_cancellation(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = HangingProbeAndFailingStop()
    task = asyncio.create_task(starter(engine, ManualTime()).start(sidecar_request()))
    async with asyncio.timeout(5):
        while not engine.maintenance:
            await asyncio.sleep(0)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert engine.calls == ["start sidecar", "run maintenance", "stop sidecar"]
    assert_the_removal_failure_is_logged(caplog)


async def test_a_removal_that_fails_after_a_sidecar_not_ready_still_returns_the_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = FailingStop(maintenance_exit_codes=[1] * 50)

    result = await starter(engine, ManualTime()).start(sidecar_request(timedelta(seconds=2)))

    assert result == NOT_READY
    assert engine.calls == ["start sidecar", "run maintenance", "run maintenance", "stop sidecar"]
    assert_the_removal_failure_is_logged(caplog)


async def test_a_removal_that_fails_after_a_refused_runner_still_returns_the_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = await an_engine_holding(ContainerRole.RUNNER, "other", FailingStop())

    result = await starter(engine, ManualTime()).start(sidecar_request())

    assert result == replace(RUNNER_REFUSED, sidecar_ready_duration=timedelta(0))
    assert engine.calls == ["start sidecar", "run maintenance", "start runner", "stop sidecar"]
    assert_the_removal_failure_is_logged(caplog)


async def test_a_removal_that_works_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    engine = FakeEngine(maintenance_exit_codes=[1] * 50)

    await starter(engine, ManualTime()).start(sidecar_request(timedelta(seconds=2)))

    assert caplog.records == []


async def test_a_start_whose_runner_spec_is_refused_removes_the_sidecar_and_is_reported() -> None:
    request = sidecar_request()
    request = replace(
        request,
        start=replace(request.start, ticket=None),
        profile=replace(request.profile, env={"TICKET": "{ticket}"}),
    )
    engine = FakeEngine()

    with pytest.raises(MissingValue, match=r"no value for the placeholder \{ticket\}"):
        await starter(engine, ManualTime()).start(request)

    assert engine.calls == ["start sidecar", "run maintenance", "stop sidecar"]
    assert await engine.containers() == []


async def test_an_engine_failing_during_the_probe_removes_the_sidecar_and_is_reported() -> None:
    engine = FailingProbe()

    with pytest.raises(EngineUnavailable, match="the probe went unanswered"):
        await starter(engine, ManualTime()).start(sidecar_request())

    assert engine.calls == ["start sidecar", "run maintenance", "stop sidecar"]
    assert await engine.containers() == []


async def test_a_removal_that_fails_does_not_hide_the_error_that_led_to_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = FailingStartAndStop(role=ContainerRole.RUNNER)

    with pytest.raises(EngineUnavailable, match="the engine went away"):
        await starter(engine, ManualTime()).start(sidecar_request())

    assert engine.calls == ["start sidecar", "run maintenance", "start runner", "stop sidecar"]
    assert_the_removal_failure_is_logged(caplog)


async def test_a_sidecar_gone_by_itself_is_not_an_error_when_the_attempt_fails() -> None:
    engine = CrashingSidecar(maintenance_exit_codes=[1] * 50)

    result = await starter(engine, ManualTime()).start(sidecar_request())

    assert result == NOT_READY
    assert engine.calls == ["start sidecar"] + ["run maintenance"] * 5 + ["stop sidecar"]


async def test_a_profile_without_a_sidecar_starts_the_runner_directly() -> None:
    engine = FakeEngine()
    time = ManualTime()

    result = await starter(engine, time).start(a_request())

    assert result == STARTED
    assert engine.calls == ["start runner"]
    assert time.slept == []


async def test_a_profile_without_a_sidecar_ignores_the_sidecar_settings() -> None:
    request = replace(a_request(), runner=a_runner(sidecar=a_sidecar()))
    engine = FakeEngine()

    result = await starter(engine, ManualTime()).start(request)

    assert (result, engine.calls) == (STARTED, ["start runner"])


async def an_engine_holding(
    role: ContainerRole, image: str, engine: FakeEngine | None = None
) -> FakeEngine:
    engine = engine or FakeEngine()
    await engine.start(ContainerSpec(container=labels(1, role), image=image, argv=()))
    engine.calls.clear()
    return engine


async def test_a_sidecar_refused_at_start_fails_the_attempt_and_starts_no_runner() -> None:
    engine = await an_engine_holding(ContainerRole.SIDECAR, "dind")

    result = await starter(engine, ManualTime()).start(sidecar_request())

    assert result == StartResult(
        AttemptState.FAILED,
        "start refused: a sidecar container of the session ALPHA-10 already exists",
    )
    assert engine.calls == ["start sidecar"]


async def test_a_runner_refused_at_start_fails_the_attempt_and_removes_the_sidecar() -> None:
    engine = await an_engine_holding(ContainerRole.RUNNER, "other")

    result = await starter(engine, ManualTime()).start(sidecar_request())

    assert result == replace(RUNNER_REFUSED, sidecar_ready_duration=timedelta(0))
    assert engine.calls == ["start sidecar", "run maintenance", "start runner", "stop sidecar"]
    assert [c.role for c in await engine.containers()] == [ContainerRole.RUNNER]


async def test_a_runner_refused_without_a_sidecar_fails_the_attempt() -> None:
    engine = await an_engine_holding(ContainerRole.RUNNER, "other")

    result = await starter(engine, ManualTime()).start(a_request())

    assert result == StartResult(
        AttemptState.FAILED,
        "start refused: a runner container of the session ALPHA-10 already exists",
    )
    assert engine.stopped == []


async def test_an_engine_failing_at_the_runner_start_removes_the_sidecar_and_is_reported() -> None:
    engine = FailingStart(role=ContainerRole.RUNNER)

    with pytest.raises(EngineUnavailable):
        await starter(engine, ManualTime()).start(sidecar_request())

    assert engine.calls == ["start sidecar", "run maintenance", "start runner", "stop sidecar"]
    assert engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]
    assert await engine.containers() == []


async def test_an_incomplete_sidecar_removes_the_sidecar_already_started() -> None:
    request = with_sidecar(a_request())
    request = replace(request, runner=a_runner(sidecar=a_sidecar(readiness=None)))
    engine = FakeEngine()

    with pytest.raises(IncompleteSidecar):
        await starter(engine, ManualTime()).start(request)

    assert engine.calls == ["start sidecar", "stop sidecar"]
    assert engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]


async def test_an_engine_failing_at_the_sidecar_start_is_reported_with_nothing_to_remove() -> None:
    engine = FailingStart(role=ContainerRole.SIDECAR)

    with pytest.raises(EngineUnavailable):
        await starter(engine, ManualTime()).start(sidecar_request())

    assert engine.calls == ["start sidecar"]
