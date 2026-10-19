from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import (
    Container,
    ContainerEngine,
    ContainerExists,
    ContainerRole,
    ContainerSpec,
    NoSuchContainer,
)
from support.fakes import FakeEngine, Stopped

GRACE = timedelta(seconds=60)


def container(session: str = "ALPHA-10", role: ContainerRole = ContainerRole.RUNNER) -> Container:
    return Container(
        session=SessionId(session),
        attempt=Attempt(1),
        project=ProjectId("alpha"),
        situation=Situation.START_TICKET,
        role=role,
    )


def spec(of: Container, image: str = "agent-runner") -> ContainerSpec:
    return ContainerSpec(container=of, image=image, argv=("runner", "-p"))


def test_the_fake_is_accepted_where_the_protocol_is_expected() -> None:
    engine: ContainerEngine = FakeEngine()

    assert engine is not None


async def test_a_started_container_is_recorded_and_listed() -> None:
    engine = FakeEngine()
    runner = spec(container())

    await engine.start(runner)

    assert engine.started == [runner]
    assert await engine.containers() == [container()]


async def test_a_second_container_with_the_same_session_name_is_refused() -> None:
    engine = FakeEngine()
    await engine.start(spec(container()))

    with pytest.raises(ContainerExists) as caught:
        await engine.start(spec(container(), image="other"))

    assert (caught.value.session, caught.value.role) == (
        SessionId("ALPHA-10"),
        ContainerRole.RUNNER,
    )
    assert str(caught.value) == "a runner container of the session ALPHA-10 already exists"
    assert [s.image for s in engine.started] == ["agent-runner"]


async def test_the_sidecar_of_a_session_does_not_clash_with_its_runner() -> None:
    engine = FakeEngine()
    await engine.start(spec(container(role=ContainerRole.SIDECAR)))
    await engine.start(spec(container()))

    assert [c.role for c in await engine.containers()] == [
        ContainerRole.SIDECAR,
        ContainerRole.RUNNER,
    ]


async def test_a_stop_is_recorded_with_its_session_and_grace_period() -> None:
    engine = FakeEngine()
    await engine.start(spec(container()))

    await engine.stop(SessionId("ALPHA-10"), ContainerRole.RUNNER, GRACE)

    assert engine.stopped == [Stopped(SessionId("ALPHA-10"), ContainerRole.RUNNER, GRACE)]
    assert await engine.containers() == [container()]


async def test_a_removed_container_is_no_longer_listed_and_its_name_is_free() -> None:
    engine = FakeEngine()
    await engine.start(spec(container()))

    await engine.remove(SessionId("ALPHA-10"), ContainerRole.RUNNER)
    await engine.start(spec(container()))

    assert engine.removed == [(SessionId("ALPHA-10"), ContainerRole.RUNNER)]
    assert len(engine.started) == 2
    assert await engine.containers() == [container()]


async def test_stopping_or_removing_a_container_that_does_not_exist_is_refused() -> None:
    engine = FakeEngine()

    with pytest.raises(NoSuchContainer) as stopping:
        await engine.stop(SessionId("ALPHA-10"), ContainerRole.RUNNER, GRACE)
    with pytest.raises(NoSuchContainer) as removing:
        await engine.remove(SessionId("ALPHA-10"), ContainerRole.RUNNER)

    for refused in (stopping, removing):
        assert (refused.value.session, refused.value.role) == (
            SessionId("ALPHA-10"),
            ContainerRole.RUNNER,
        )
        assert str(refused.value) == "no runner container of the session ALPHA-10"
    assert engine.stopped == []
    assert engine.removed == []


async def test_a_maintenance_run_answers_the_scripted_exit_codes_then_zero() -> None:
    engine = FakeEngine(maintenance_exit_codes=[3])
    step = spec(container(role=ContainerRole.MAINTENANCE), image="save-partial-state")

    first = await engine.run_maintenance(step)
    second = await engine.run_maintenance(step)

    assert (first, second) == (3, 0)
    assert engine.maintenance == [step, step]
    assert await engine.containers() == []
