import asyncio
import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from orchestrator.adapters.engine_docker.cli import DockerCli
from orchestrator.adapters.engine_docker.engine import DockerEngine
from orchestrator.config.model import Probe
from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.values import SessionId
from orchestrator.core.ports.engine import ContainerRole, ContainerSpec, MaintenanceRun
from orchestrator.sessions.specs import StartRequest
from orchestrator.sessions.starter import SessionStarter, StartResult
from support.docker_engine import (
    build_image,
    build_server_image,
    docker,
    engine_answers,
    names_left,
    unique_session,
    unreachable_engine,
)
from support.sessions import a_profile, a_request, a_runner, a_start, with_sidecar

pytestmark = [pytest.mark.slow, pytest.mark.timeout(300)]


class RealClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


async def sleep(by: timedelta) -> None:
    await asyncio.sleep(by.total_seconds())


class CountingEngine(DockerEngine):
    """Keeps the exit code of each readiness probe."""

    def __init__(self, codes: list[int]) -> None:
        super().__init__(DockerCli())
        self._codes = codes

    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun:
        run = await super().run_maintenance(spec)
        self._codes.append(run.code)
        return run


@pytest.fixture(scope="module")
def images() -> tuple[str, str]:
    if not engine_answers():
        unreachable_engine(os.environ)
    return build_image(), build_server_image()


@pytest.fixture
def session() -> Iterator[SessionId]:
    session = SessionId(unique_session())
    network = f"net-{session}"
    assert docker("network", "create", network).returncode == 0
    yield session
    for role in ContainerRole:
        docker("rm", "-f", f"{role}-{session}")
    docker("network", "rm", network)


def request_of(session: SessionId, images: tuple[str, str], delay: int) -> StartRequest:
    runner_image, server_image = images
    request = with_sidecar(
        a_request(
            start=a_start(session=session, argv=("sleep", "60")),
            profile=a_profile(image=runner_image, network=f"net-{session}"),
            runner=a_runner(),
        ),
        image=server_image,
        env={"DELAY": str(delay)},
        readiness=Probe(
            image=runner_image,
            argv=("nc", "-z", "{sidecar}", "8080"),
        ),
        readiness_timeout=timedelta(seconds=30),
    )
    return replace(request, profile=replace(request.profile, sidecar=True))


def starter_over(codes: list[int]) -> SessionStarter:
    engine = CountingEngine(codes)
    return SessionStarter(engine, RealClock(), sleep, stop_grace=timedelta(seconds=1))


async def test_the_runner_starts_after_the_probe_that_follows_the_failed_ones(
    session: SessionId, images: tuple[str, str]
) -> None:
    codes: list[int] = []

    result = await starter_over(codes).start(request_of(session, images, delay=3))

    assert (result.state, result.reason) == (AttemptState.RUNNING, "runner started")
    assert result.sidecar_ready_duration is not None
    assert result.sidecar_ready_duration >= timedelta(seconds=3)
    assert codes[-1] == 0
    assert len(codes) >= 3
    assert set(codes[:-1]) == {1}
    sidecar_created = docker("inspect", "--format", "{{.Created}}", f"sidecar-{session}")
    runner_created = docker("inspect", "--format", "{{.Created}}", f"runner-{session}")
    assert sidecar_created.stdout < runner_created.stdout
    labelled = docker(
        "ps",
        "--filter",
        f"label=specwrit-orchestrator.session={session}",
        "--filter",
        "label=specwrit-orchestrator.attempt=1",
        "--format",
        "{{.Names}}",
    )
    assert sorted(labelled.stdout.split()) == [f"runner-{session}", f"sidecar-{session}"]


async def test_a_sidecar_that_never_answers_is_removed_and_no_runner_starts(
    session: SessionId, images: tuple[str, str]
) -> None:
    request = request_of(session, images, delay=300)
    request = replace(
        request,
        runner=replace(
            request.runner,
            sidecar=replace(request.runner.sidecar, readiness_timeout=timedelta(seconds=5)),
        ),
    )
    codes: list[int] = []

    result = await starter_over(codes).start(request)

    assert result == StartResult(AttemptState.FAILED, "sidecar not ready")
    assert set(codes) == {1}
    assert names_left(session) == ""
