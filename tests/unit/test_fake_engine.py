from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import (
    Container,
    ContainerEngine,
    ContainerExists,
    ContainerRole,
    ContainerSpec,
    EngineUnavailable,
    ListedContainer,
    MaintenanceRun,
    Mount,
    NoSuchContainer,
    RunnerExit,
    container_name,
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


async def test_the_inventory_lists_a_started_container_with_its_image() -> None:
    engine = FakeEngine()
    await engine.start(spec(container(), image="agent-runner:2"))

    assert await engine.inventory() == [
        ListedContainer(container=container(), image="agent-runner:2")
    ]


async def test_a_container_left_by_an_earlier_daemon_is_listed_and_running() -> None:
    engine = FakeEngine()

    engine.leave(container(), image="agent-runner:2")

    assert await engine.inventory() == [
        ListedContainer(container=container(), image="agent-runner:2")
    ]
    assert await engine.containers() == [container()]
    assert await engine.running(["runner-ALPHA-10"]) == frozenset({"runner-ALPHA-10"})
    assert (engine.started, engine.calls) == ([], [])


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


async def test_a_stopped_sidecar_is_removed_as_the_real_engine_does() -> None:
    engine = FakeEngine()
    await engine.start(spec(container(role=ContainerRole.SIDECAR)))

    await engine.stop(SessionId("ALPHA-10"), ContainerRole.SIDECAR, GRACE)

    assert engine.stopped == [Stopped(SessionId("ALPHA-10"), ContainerRole.SIDECAR, GRACE)]
    assert engine.removed == []
    assert await engine.containers() == []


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


async def test_a_maintenance_run_answers_the_scripted_output_every_time() -> None:
    engine = FakeEngine(maintenance_output="saved\n")

    assert await engine.run_maintenance(spec(container(role=ContainerRole.MAINTENANCE))) == (
        MaintenanceRun(0, "saved\n")
    )


async def test_a_maintenance_run_answers_the_scripted_exit_codes_then_zero() -> None:
    engine = FakeEngine(maintenance_exit_codes=[3])
    step = spec(container(role=ContainerRole.MAINTENANCE), image="save-partial-state")

    first = await engine.run_maintenance(step)
    second = await engine.run_maintenance(step)

    assert (first, second) == (MaintenanceRun(3), MaintenanceRun(0))
    assert engine.maintenance == [step, step]
    assert await engine.containers() == []


def test_a_spec_holds_no_run_option_unless_given() -> None:
    bare = spec(container())

    assert (bare.mounts, dict(bare.env), bare.env_file) == ((), {}, None)
    assert (bare.user, bare.network, bare.cpus, bare.memory) == (None, None, None, None)
    assert (bare.entrypoint, bare.workdir, bare.privileged) == (None, None, False)


def test_a_spec_holds_every_run_option_it_is_given() -> None:
    full = ContainerSpec(
        container=container(),
        image="agent-runner",
        argv=("runner",),
        mounts=(Mount(source="/srv/work", target="/work", read_only=True),),
        env={"MODE": "ci"},
        env_file=Path("/run/secrets/alpha.env"),
        user="1000:1000",
        network="sessions",
        cpus="1.5",
        memory="2g",
        entrypoint="sh",
        workdir="/work",
        privileged=True,
    )

    assert full.mounts == (Mount(source="/srv/work", target="/work", read_only=True),)
    assert dict(full.env) == {"MODE": "ci"}
    assert full.env_file == Path("/run/secrets/alpha.env")
    assert (full.user, full.network, full.cpus, full.memory) == (
        "1000:1000",
        "sessions",
        "1.5",
        "2g",
    )
    assert (full.entrypoint, full.workdir, full.privileged) == ("sh", "/work", True)


def test_a_mount_is_writable_unless_it_says_otherwise() -> None:
    assert Mount(source="/srv/work", target="/work").read_only is False


@pytest.mark.parametrize(
    ("role", "name"),
    [
        (ContainerRole.RUNNER, "runner-ALPHA-10"),
        (ContainerRole.SIDECAR, "sidecar-ALPHA-10"),
        (ContainerRole.MAINTENANCE, "maintenance-ALPHA-10"),
    ],
    ids=["runner", "sidecar", "maintenance"],
)
def test_the_name_of_a_container_is_its_role_then_its_session(
    role: ContainerRole, name: str
) -> None:
    assert container_name(SessionId("ALPHA-10"), role) == name


async def test_a_started_container_is_running_until_it_is_stopped() -> None:
    engine = FakeEngine()
    await engine.start(spec(container()))

    before = await engine.running(["runner-ALPHA-10", "egress-proxy"])
    await engine.stop(SessionId("ALPHA-10"), ContainerRole.RUNNER, GRACE)
    after = await engine.running(["runner-ALPHA-10", "egress-proxy"])

    assert (before, after) == (frozenset({"runner-ALPHA-10"}), frozenset())


async def test_a_container_declared_running_is_answered_by_name() -> None:
    engine = FakeEngine(running_names={"egress-proxy"})

    assert await engine.running(["egress-proxy", "other"]) == frozenset({"egress-proxy"})


async def test_a_removed_container_is_no_longer_running() -> None:
    engine = FakeEngine()
    await engine.start(spec(container()))

    await engine.remove(SessionId("ALPHA-10"), ContainerRole.RUNNER)

    assert await engine.running(["runner-ALPHA-10"]) == frozenset()


async def test_every_call_is_remembered_in_the_order_it_was_made() -> None:
    engine = FakeEngine()
    sidecar = container(role=ContainerRole.SIDECAR)

    await engine.start(spec(sidecar))
    await engine.run_maintenance(spec(container(role=ContainerRole.MAINTENANCE)))
    await engine.start(spec(container()))
    await engine.stop(SessionId("ALPHA-10"), ContainerRole.SIDECAR, GRACE)
    await engine.remove(SessionId("ALPHA-10"), ContainerRole.RUNNER)

    assert engine.calls == [
        "start sidecar",
        "run maintenance",
        "start runner",
        "stop sidecar",
        "remove runner",
    ]


async def test_follow_delivers_the_output_of_the_container_line_by_line() -> None:
    engine = FakeEngine(output=["2026-10-22T10:00:00Z one", "2026-10-22T10:00:01Z two"])
    await engine.start(spec(container()))
    seen: list[str] = []

    await engine.follow(SessionId("ALPHA-10"), ContainerRole.RUNNER, seen.append)

    assert seen == ["2026-10-22T10:00:00Z one", "2026-10-22T10:00:01Z two"]


@pytest.mark.parametrize(("scripted", "expected"), [(None, 0), (3, 3)], ids=["default", "set"])
async def test_wait_answers_the_exit_code_of_the_container(
    scripted: int | None, expected: int
) -> None:
    engine = FakeEngine() if scripted is None else FakeEngine(exit_code=scripted)
    await engine.start(spec(container()))

    assert await engine.wait(SessionId("ALPHA-10"), ContainerRole.RUNNER) == expected


async def test_follow_and_wait_are_recorded_in_the_calls() -> None:
    engine = FakeEngine()
    await engine.start(spec(container()))

    await engine.follow(SessionId("ALPHA-10"), ContainerRole.RUNNER, lambda line: None)
    await engine.wait(SessionId("ALPHA-10"), ContainerRole.RUNNER)

    assert engine.calls == ["start runner", "follow runner", "wait runner"]


@pytest.mark.parametrize("call", ["follow", "wait"])
async def test_follow_and_wait_refuse_an_absent_container(call: str) -> None:
    engine = FakeEngine()

    with pytest.raises(NoSuchContainer):
        if call == "follow":
            await engine.follow(SessionId("ALPHA-10"), ContainerRole.RUNNER, lambda line: None)
        else:
            await engine.wait(SessionId("ALPHA-10"), ContainerRole.RUNNER)


@pytest.mark.parametrize("call", ["containers", "inventory", "running"])
async def test_an_unreachable_engine_answers_no_read(call: str) -> None:
    engine = FakeEngine(unreachable=True, running_names={"egress-proxy"})

    with pytest.raises(EngineUnavailable):
        if call == "containers":
            await engine.containers()
        elif call == "inventory":
            await engine.inventory()
        else:
            await engine.running(["egress-proxy"])


TIMED_OUTPUT = [
    "2026-10-22T10:00:00.000100Z one",
    "2026-10-22T10:00:01.200000Z two",
    "2026-10-22T10:00:01.200000Z two again",
    "2026-10-22T10:00:02.000000Z three",
]


async def followed(engine: FakeEngine, since: datetime | None) -> list[str]:
    await engine.start(spec(container()))
    seen: list[str] = []
    await engine.follow(SessionId("ALPHA-10"), ContainerRole.RUNNER, seen.append, since)
    return seen


async def test_a_follow_with_no_start_hands_on_every_line() -> None:
    assert await followed(FakeEngine(output=TIMED_OUTPUT), None) == TIMED_OUTPUT


async def test_a_resumed_follow_hands_on_the_lines_written_after_the_instant() -> None:
    since = datetime(2026, 10, 22, 10, 0, 1, 200000, tzinfo=UTC)

    assert await followed(FakeEngine(output=TIMED_OUTPUT), since) == [TIMED_OUTPUT[3]]


async def test_a_resumed_follow_reads_the_zone_of_the_line_timestamps() -> None:
    engine = FakeEngine(output=["2026-10-22T12:00:00.000001+02:00 late"])

    assert await followed(engine, datetime(2026, 10, 22, 10, 0, 0, tzinfo=UTC)) == [
        "2026-10-22T12:00:00.000001+02:00 late"
    ]


async def test_a_resumed_follow_of_a_line_without_a_timestamp_is_refused() -> None:
    engine = FakeEngine(output=["no timestamp here"])

    with pytest.raises(ValueError, match="the output line 'no timestamp here' has no timestamp"):
        await followed(engine, datetime(2026, 10, 22, 10, 0, 0, tzinfo=UTC))


async def test_a_resumed_follow_of_an_absent_container_is_refused() -> None:
    with pytest.raises(NoSuchContainer):
        await FakeEngine().follow(
            SessionId("ALPHA-10"),
            ContainerRole.RUNNER,
            lambda line: None,
            datetime(2026, 10, 22, tzinfo=UTC),
        )


def runner_exit(session: str) -> RunnerExit:
    return RunnerExit(session=SessionId(session), attempt=Attempt(1), project=ProjectId("alpha"))


async def test_the_exit_events_are_handed_on_then_the_engine_stops_answering() -> None:
    engine = FakeEngine(exit_events=[runner_exit("ALPHA-10"), runner_exit("ALPHA-11")])
    seen: list[RunnerExit] = []

    with pytest.raises(EngineUnavailable) as caught:
        async for found in engine.exits():
            seen.append(found)

    assert seen == [runner_exit("ALPHA-10"), runner_exit("ALPHA-11")]
    assert str(caught.value) == "the fake engine does not answer"


async def test_an_unreachable_engine_hands_on_no_exit_event() -> None:
    engine = FakeEngine(exit_events=[runner_exit("ALPHA-10")], unreachable=True)
    seen: list[RunnerExit] = []

    with pytest.raises(EngineUnavailable):
        async for found in engine.exits():
            seen.append(found)

    assert seen == []
