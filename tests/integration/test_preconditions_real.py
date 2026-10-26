import os
from collections.abc import Iterator
from datetime import timedelta

import pytest

from orchestrator.adapters.engine_docker.cli import DockerCli
from orchestrator.adapters.engine_docker.engine import DockerEngine
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.snapshot import Preconditions
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import Container, ContainerRole, ContainerSpec
from orchestrator.observation.observer import ObservedProject, Observer
from support.configs import a_project_config
from support.docker_engine import (
    build_image,
    docker,
    engine_answers,
    unique_session,
    unreachable_engine,
)
from support.fakes import FakeClock, FakeCodeHost, FakeStore, FakeTracker

pytestmark = [pytest.mark.slow, pytest.mark.timeout(300)]


@pytest.fixture(scope="session")
def image() -> str:
    if not engine_answers():
        unreachable_engine(os.environ)
    return build_image()


@pytest.fixture
def session(image: str) -> Iterator[SessionId]:
    session = SessionId(unique_session())
    yield session
    docker("rm", "-f", f"runner-{session}")


def observer_over(engine: DockerEngine) -> Observer:
    return Observer(
        tracker=FakeTracker(),
        code_host=FakeCodeHost(),
        engine=engine,
        store=FakeStore(),
        clock=FakeClock(),
    )


def project_requiring(*names: str) -> ObservedProject:
    return ObservedProject(
        config=a_project_config(), tracker_key="ALPHA", required_containers=names
    )


def runner_spec(session: SessionId, image: str) -> ContainerSpec:
    return ContainerSpec(
        container=Container(
            session=session,
            attempt=Attempt(1),
            project=ProjectId("alpha"),
            situation=Situation.START_TICKET,
            role=ContainerRole.RUNNER,
        ),
        image=image,
        argv=("sleep", "60"),
    )


async def test_a_missing_required_container_fails_while_a_running_one_passes(
    session: SessionId, image: str
) -> None:
    engine = DockerEngine(DockerCli())
    await engine.start(runner_spec(session, image))
    missing = f"egress-proxy-{session}"

    snapshot = await observer_over(engine).observe(project_requiring(f"runner-{session}", missing))

    assert snapshot.preconditions == Preconditions(failures=(missing,))
    assert snapshot.containers == frozenset({session})


async def test_a_stopped_required_container_fails(session: SessionId, image: str) -> None:
    engine = DockerEngine(DockerCli())
    await engine.start(runner_spec(session, image))
    await engine.stop(session, ContainerRole.RUNNER, timedelta(seconds=1))

    snapshot = await observer_over(engine).observe(project_requiring(f"runner-{session}"))

    assert snapshot.preconditions == Preconditions(failures=(f"runner-{session}",))


async def test_an_engine_that_does_not_answer_is_the_failure_engine_unreachable(
    image: str,
) -> None:
    cli = DockerCli(environ={**os.environ, "DOCKER_HOST": "unix:///nonexistent/docker.sock"})

    snapshot = await observer_over(DockerEngine(cli)).observe(project_requiring("egress-proxy"))

    assert snapshot.preconditions == Preconditions(failures=("engine_unreachable",))
    assert snapshot.containers == frozenset()
