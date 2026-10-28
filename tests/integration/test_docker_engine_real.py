import asyncio
import contextlib
import json
import os
import shutil
import time
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.adapters.engine_docker.cli import DockerCli
from orchestrator.adapters.engine_docker.engine import DockerEngine
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import (
    Container,
    ContainerExists,
    ContainerRole,
    ContainerSpec,
    EngineUnavailable,
    Mount,
    NoSuchContainer,
    RunnerExit,
)
from orchestrator.parsers.timestamps import split_timestamp
from support.docker_engine import (
    build_image,
    docker,
    engine_answers,
    exit_code_of,
    names_left,
    unique_session,
    unreachable_engine,
)

pytestmark = [pytest.mark.slow, pytest.mark.timeout(300)]

SLEEP = ("sleep", "60")
IGNORES_TERM = ("sh", "-c", "trap '' TERM; while true; do sleep 1; done")


@pytest.fixture(scope="session")
def image() -> str:
    if not engine_answers():
        unreachable_engine(os.environ)
    return build_image()


@pytest.fixture
def session(image: str) -> Iterator[SessionId]:
    """A session name unused on the engine; its containers are removed afterwards."""
    session = SessionId(unique_session())
    yield session
    for role in ContainerRole:
        docker("rm", "-f", f"{role}-{session}")


@pytest.fixture
def engine() -> DockerEngine:
    return DockerEngine(DockerCli())


def spec_of(
    session: SessionId,
    image: str,
    argv: tuple[str, ...] = (),
    *,
    role: ContainerRole = ContainerRole.RUNNER,
    attempt: int = 1,
    env: dict[str, str] | None = None,
) -> ContainerSpec:
    return ContainerSpec(
        container=Container(
            session=session,
            attempt=Attempt(attempt),
            project=ProjectId("alpha"),
            situation=Situation.RESUME_TICKET,
            role=role,
        ),
        image=image,
        argv=argv,
        env=env or {},
    )


async def listed(engine: DockerEngine, session: SessionId) -> list[Container]:
    return [c for c in await engine.containers() if c.session == session]


async def test_a_started_container_is_listed_with_every_label_read_back(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    await engine.start(spec_of(session, image, SLEEP, attempt=3))

    assert await listed(engine, session) == [
        Container(
            session=session,
            attempt=Attempt(3),
            project=ProjectId("alpha"),
            situation=Situation.RESUME_TICKET,
            role=ContainerRole.RUNNER,
        )
    ]


async def test_the_inventory_holds_the_image_the_container_was_started_from(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    await engine.start(spec_of(session, image, SLEEP))

    [found] = [c for c in await engine.inventory() if c.container.session == session]

    assert found.image == image


async def test_an_exited_runner_is_still_listed(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    await engine.start(spec_of(session, image, env={"EXIT_CODE": "7"}))
    assert docker("wait", f"runner-{session}").stdout.strip() == "7"

    found = await listed(engine, session)

    assert found == [
        Container(
            session=session,
            attempt=Attempt(1),
            project=ProjectId("alpha"),
            situation=Situation.RESUME_TICKET,
            role=ContainerRole.RUNNER,
        )
    ]
    assert await engine.running([f"runner-{session}"]) == frozenset()


async def test_a_container_without_the_session_label_is_not_listed(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    name = f"runner-{session}"
    assert docker("run", "-d", "--name", name, image, *SLEEP).returncode == 0

    assert await listed(engine, session) == []


async def test_a_container_carrying_the_session_label_with_unreadable_others_is_left_out(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    name = f"runner-{session}"
    started = docker(
        "run", "-d", "--name", name, "--label", f"specwrit-orchestrator.session={session}",
        image, *SLEEP,
    )  # fmt: skip
    assert started.returncode == 0

    assert await listed(engine, session) == []


@pytest.mark.scenario("M2-S02")
async def test_a_second_start_for_the_same_session_is_refused(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    """A second start for the same session is refused."""
    await engine.start(spec_of(session, image, SLEEP, attempt=1))

    with pytest.raises(ContainerExists) as refused:
        await engine.start(spec_of(session, image, SLEEP, attempt=2))

    assert (refused.value.session, refused.value.role) == (session, ContainerRole.RUNNER)
    assert str(refused.value) == f"a runner container of the session {session} already exists"
    assert await engine.running([f"runner-{session}"]) == frozenset({f"runner-{session}"})
    assert [c.attempt for c in await listed(engine, session)] == [Attempt(1)]


async def test_the_sidecar_of_a_session_starts_beside_its_runner(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    await engine.start(spec_of(session, image, SLEEP))
    await engine.start(spec_of(session, image, SLEEP, role=ContainerRole.SIDECAR))

    assert sorted(c.role for c in await listed(engine, session)) == [
        ContainerRole.RUNNER,
        ContainerRole.SIDECAR,
    ]


async def test_a_container_that_ignores_sigterm_is_killed_after_the_grace(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    await engine.start(spec_of(session, image, IGNORES_TERM))
    name = f"runner-{session}"
    started = time.monotonic()

    await engine.stop(session, ContainerRole.RUNNER, timedelta(seconds=2))

    assert time.monotonic() - started >= 2
    assert await engine.running([name]) == frozenset()
    assert exit_code_of(name) == 137


async def test_a_removed_container_is_gone_and_its_name_is_free(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    await engine.start(spec_of(session, image, env={"EXIT_CODE": "0"}))
    docker("wait", f"runner-{session}")

    await engine.remove(session, ContainerRole.RUNNER)

    assert await listed(engine, session) == []
    await engine.start(spec_of(session, image, SLEEP))
    assert [c.role for c in await listed(engine, session)] == [ContainerRole.RUNNER]


async def test_stopping_or_removing_an_absent_container_is_refused(
    engine: DockerEngine, session: SessionId
) -> None:
    with pytest.raises(NoSuchContainer) as stopping:
        await engine.stop(session, ContainerRole.RUNNER, timedelta(seconds=5))
    with pytest.raises(NoSuchContainer) as removing:
        await engine.remove(session, ContainerRole.SIDECAR)

    assert (stopping.value.session, stopping.value.role) == (session, ContainerRole.RUNNER)
    assert (removing.value.session, removing.value.role) == (session, ContainerRole.SIDECAR)


async def test_running_tells_a_running_container_from_a_stopped_and_an_absent_one(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    await engine.start(spec_of(session, image, SLEEP))
    await engine.start(spec_of(session, image, SLEEP, role=ContainerRole.SIDECAR))
    await engine.stop(session, ContainerRole.SIDECAR, timedelta(seconds=1))

    found = await engine.running(
        [f"runner-{session}", f"sidecar-{session}", f"maintenance-{session}"]
    )

    assert found == frozenset({f"runner-{session}"})


async def test_the_environment_of_the_spec_reaches_the_container(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    await engine.start(spec_of(session, image, ("sh", "-c", "exit ${WANTED}"), env={"WANTED": "5"}))

    assert docker("wait", f"runner-{session}").stdout.strip() == "5"


async def test_the_run_options_of_the_spec_reach_the_container(
    engine: DockerEngine, session: SessionId, image: str, tmp_path: Path
) -> None:
    env_file = tmp_path / "secrets.env"
    env_file.write_text("FROM_FILE=1\n", encoding="utf-8")
    spec = replace(
        spec_of(session, image, SLEEP, env={"FROM_ENV": "2"}),
        mounts=(
            Mount(source=str(tmp_path), target="/data", read_only=True),
            Mount(source=str(tmp_path), target="/scratch", read_only=False),
        ),
        env_file=env_file,
        user="1234:1234",
        network="none",
        cpus="0.5",
        memory="64m",
    )

    await engine.start(spec)

    inspected = json.loads(docker("inspect", f"runner-{session}").stdout)[0]
    config, host = inspected["Config"], inspected["HostConfig"]
    assert {
        "user": config["User"],
        "network": host["NetworkMode"],
        "nano_cpus": host["NanoCpus"],
        "memory": host["Memory"],
        "binds": sorted(host["Binds"]),
        "env": sorted(e for e in config["Env"] if e.startswith("FROM_")),
    } == {
        "user": "1234:1234",
        "network": "none",
        "nano_cpus": 500_000_000,
        "memory": 64 * 1024 * 1024,
        "binds": sorted([f"{tmp_path}:/data:ro", f"{tmp_path}:/scratch"]),
        "env": ["FROM_ENV=2", "FROM_FILE=1"],
    }


async def test_a_maintenance_run_answers_the_exit_code_and_leaves_nothing_behind(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    marker = f"exit 3 # {session}"
    probe = spec_of(session, image, ("sh", "-c", marker), role=ContainerRole.MAINTENANCE)

    run = await engine.run_maintenance(probe)

    commands = docker("ps", "-a", "--no-trunc", "--format", "{{.Command}}").stdout
    assert (run.code, marker in commands) == (3, False)


async def test_a_sidecar_is_removed_by_the_engine_once_stopped(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    await engine.start(spec_of(session, image, SLEEP, role=ContainerRole.SIDECAR))

    await engine.stop(session, ContainerRole.SIDECAR, timedelta(seconds=1))

    assert names_left(session) == ""
    assert await listed(engine, session) == []


async def test_the_privilege_the_entrypoint_and_the_workdir_reach_the_container(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    spec = replace(
        spec_of(session, image, ("-c", "sleep 60")),
        privileged=True,
        entrypoint="sh",
        workdir="/tmp",
    )

    await engine.start(spec)

    inspected = json.loads(docker("inspect", f"runner-{session}").stdout)[0]
    config, host = inspected["Config"], inspected["HostConfig"]
    assert (host["Privileged"], config["Entrypoint"], config["WorkingDir"]) == (
        True,
        ["sh"],
        "/tmp",
    )


async def test_every_call_reports_an_engine_that_is_not_there() -> None:
    if shutil.which("docker") is None:
        unreachable_engine(os.environ)
    timeout = timedelta(seconds=10)
    engine = DockerEngine(
        DockerCli(environ={**os.environ, "DOCKER_HOST": "unix:///nonexistent/docker.sock"}),
        call_timeout=timeout,
        start_timeout=timeout,
    )
    session = SessionId("SWO35-nowhere")
    spec = spec_of(session, "irrelevant")
    calls = (
        engine.containers(),
        engine.start(spec),
        engine.stop(session, ContainerRole.RUNNER, timedelta(seconds=1)),
        engine.remove(session, ContainerRole.RUNNER),
        engine.running(["x"]),
    )
    answers: list[str] = []

    for call in calls:
        with pytest.raises(EngineUnavailable) as caught:
            await call
        answers.append(str(caught.value))

    # The wording around the address is the engine's own and changes between versions.
    address = "unix:///nonexistent/docker.sock"
    assert [address in answer for answer in answers] == [True] * 5


@pytest.fixture
async def exit_events(engine: DockerEngine, image: str) -> AsyncIterator[asyncio.Queue[RunnerExit]]:
    """The exits the engine reports, once its stream is live: runners that end are started until
    one of them is reported, since the engine gives no sign that a subscription is in place."""
    queue: asyncio.Queue[RunnerExit] = asyncio.Queue()

    async def pump() -> None:
        async for found in engine.exits():
            queue.put_nowait(found)

    pumping = asyncio.create_task(pump())
    warm_ups: list[SessionId] = []
    try:
        while True:
            warm_up = SessionId(unique_session())
            warm_ups.append(warm_up)
            await engine.start(spec_of(warm_up, image))
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(2):
                    while (await queue.get()).session != warm_up:
                        pass
                break
        yield queue
    finally:
        pumping.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pumping
        for warm_up in warm_ups:
            docker("rm", "-f", f"runner-{warm_up}")


async def exits_until(queue: asyncio.Queue[RunnerExit], last: SessionId) -> list[RunnerExit]:
    seen: list[RunnerExit] = []
    async with asyncio.timeout(30):
        while not seen or seen[-1].session != last:
            seen.append(await queue.get())
    return seen


async def test_a_runner_that_exits_gives_one_event_with_its_labels_and_a_sidecar_gives_none(
    engine: DockerEngine,
    session: SessionId,
    image: str,
    exit_events: asyncio.Queue[RunnerExit],
) -> None:
    sidecar_session = SessionId(unique_session())
    marker = SessionId(unique_session())
    try:
        await engine.start(spec_of(sidecar_session, image, SLEEP, role=ContainerRole.SIDECAR))
        await engine.stop(sidecar_session, ContainerRole.SIDECAR, timedelta(seconds=1))
        await engine.start(spec_of(session, image, attempt=3))
        await engine.start(spec_of(marker, image))

        seen = await exits_until(exit_events, marker)
    finally:
        docker("rm", "-f", f"runner-{marker}", f"sidecar-{sidecar_session}")

    mine = [found for found in seen if found.session in {session, sidecar_session, marker}]
    assert mine == [
        RunnerExit(session=session, attempt=Attempt(3), project=ProjectId("alpha")),
        RunnerExit(session=marker, attempt=Attempt(1), project=ProjectId("alpha")),
    ]


async def test_a_container_that_is_not_a_runner_gives_no_event_when_it_exits_by_itself(
    engine: DockerEngine,
    session: SessionId,
    image: str,
    exit_events: asyncio.Queue[RunnerExit],
) -> None:
    maintenance_session = SessionId(unique_session())
    marker = SessionId(unique_session())
    try:
        await engine.start(spec_of(maintenance_session, image, role=ContainerRole.MAINTENANCE))
        await engine.start(spec_of(marker, image))

        seen = await exits_until(exit_events, marker)
    finally:
        docker("rm", "-f", f"runner-{marker}", f"maintenance-{maintenance_session}")

    assert seen[-1].session == marker
    assert maintenance_session not in {found.session for found in seen}


async def test_the_exit_stream_reports_an_engine_that_is_not_there() -> None:
    if shutil.which("docker") is None:
        unreachable_engine(os.environ)
    engine = DockerEngine(
        DockerCli(environ={**os.environ, "DOCKER_HOST": "unix:///nonexistent/docker.sock"})
    )

    with pytest.raises(EngineUnavailable) as caught:
        [found async for found in engine.exits()]

    assert "unix:///nonexistent/docker.sock" in str(caught.value)
    assert not str(caught.value).startswith("docker events ended")


async def test_a_follow_resumed_from_the_second_line_hands_on_the_lines_after_it_once(
    engine: DockerEngine, session: SessionId, image: str
) -> None:
    script = "echo one; sleep 0.2; echo two; sleep 0.2; echo three; sleep 0.2; echo four"
    await engine.start(spec_of(session, image, ("sh", "-c", script)))
    docker("wait", f"runner-{session}")
    written = docker("logs", "--timestamps", f"runner-{session}").stdout.splitlines()
    second = split_timestamp(written[1])
    assert second is not None
    resumed: list[str] = []

    await engine.follow(session, ContainerRole.RUNNER, resumed.append, second[0])

    assert [line.partition(" ")[2] for line in written] == ["one", "two", "three", "four"]
    assert resumed == written[2:]
