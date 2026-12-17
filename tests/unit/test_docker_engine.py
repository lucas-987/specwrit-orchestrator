import json
import logging
import stat
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from orchestrator.adapters.engine_docker.cli import Completed, DockerCli
from orchestrator.adapters.engine_docker.engine import DockerEngine
from orchestrator.adapters.engine_docker.errors import CommandFailed, UnrecognisedOutput
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import (
    Container,
    ContainerExists,
    ContainerRole,
    ContainerSpec,
    EngineUnavailable,
    ListedContainer,
    MaintenanceRun,
    NoSuchContainer,
    RunnerExit,
)
from support.docker_events import die_event

SESSION = SessionId("ALPHA-10")
RUNNER = Container(
    session=SESSION,
    attempt=Attempt(1),
    project=ProjectId("alpha"),
    situation=Situation.START_TICKET,
    role=ContainerRole.RUNNER,
)
SPEC = ContainerSpec(container=RUNNER, image="agent-runner", argv=("runner",))
PROBE = ContainerSpec(
    container=replace(RUNNER, role=ContainerRole.MAINTENANCE),
    image="agent-runner",
    argv=("docker", "info"),
)
GRACE = timedelta(seconds=60)
DEFAULT_TIMEOUT = timedelta(seconds=30)
START_TIMEOUT = timedelta(minutes=5)
SINCE = datetime(2026, 10, 22, 10, 0, 1, 200000, tzinfo=UTC)
EVENTS_ARGUMENTS = [
    "events",
    "--filter",
    "label=specwrit-orchestrator.role=runner",
    "--filter",
    "event=die",
    "--format",
    "{{json .}}",
]


def exit_line(session: str, *, attempt: str = "1") -> str:
    return die_event(
        {
            "specwrit-orchestrator.session": session,
            "specwrit-orchestrator.attempt": attempt,
            "specwrit-orchestrator.project": "alpha",
        },
        name=f"runner-{session}",
    )


DIE = exit_line("ALPHA-10")


@dataclass
class ScriptedCli:
    """Answers `answer` to every call and records the arguments and timeouts."""

    answer: Completed = field(default_factory=lambda: Completed(0, "", ""))
    calls: list[tuple[list[str], timedelta]] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    streamed: list[list[str]] = field(default_factory=list)
    handed_on: int = 0
    closed: int = 0

    async def run(self, args: Sequence[str], timeout: timedelta) -> Completed:
        self.calls.append((list(args), timeout))
        return self.answer

    async def stream(self, args: Sequence[str]) -> AsyncGenerator[str]:
        """The lines, then the failure of `answer` when its code is not zero."""
        self.streamed.append(list(args))
        try:
            for line in self.lines:
                self.handed_on += 1
                yield line
            if self.answer.code != 0:
                raise CommandFailed(args[0], self.answer.code, self.answer.stderr.strip())
        finally:
            self.closed += 1


def failing(stderr: str, code: int = 1) -> ScriptedCli:
    return ScriptedCli(Completed(code=code, stdout="", stderr=stderr))


def engine_over(cli: ScriptedCli) -> DockerEngine:
    return DockerEngine(cli)


async def test_start_runs_the_container_with_the_start_timeout() -> None:
    cli = ScriptedCli()

    await engine_over(cli).start(SPEC)

    assert [args[:4] for args, _ in cli.calls] == [["run", "-d", "--name", "runner-ALPHA-10"]]
    assert [timeout for _, timeout in cli.calls] == [START_TIMEOUT]


async def test_the_start_timeout_is_the_one_given() -> None:
    cli = ScriptedCli()

    await DockerEngine(cli, start_timeout=timedelta(seconds=7)).start(SPEC)

    assert [timeout for _, timeout in cli.calls] == [timedelta(seconds=7)]


async def test_a_name_already_in_use_is_refused_as_an_existing_container() -> None:
    stderr = (
        "docker: Error response from daemon: Conflict. The container name "
        '"/runner-ALPHA-10" is already in use by container "9e0f56". You have to remove '
        "(or rename) that container to be able to reuse that name.\n"
        "See 'docker run --help'.\n"
    )

    with pytest.raises(ContainerExists) as caught:
        await engine_over(failing(stderr, code=125)).start(SPEC)

    assert (caught.value.session, caught.value.role) == (SESSION, ContainerRole.RUNNER)
    assert str(caught.value) == "a runner container of the session ALPHA-10 already exists"


async def test_the_sidecar_refusal_names_the_sidecar() -> None:
    sidecar = ContainerSpec(
        container=Container(
            session=SESSION,
            attempt=Attempt(1),
            project=ProjectId("alpha"),
            situation=Situation.START_TICKET,
            role=ContainerRole.SIDECAR,
        ),
        image="dind",
        argv=(),
    )

    with pytest.raises(ContainerExists) as caught:
        await engine_over(failing("... is already in use by container ...", 125)).start(sidecar)

    assert caught.value.role == ContainerRole.SIDECAR


async def test_stop_gives_the_grace_in_whole_seconds_and_waits_for_it_plus_the_default() -> None:
    cli = ScriptedCli()

    await engine_over(cli).stop(SESSION, ContainerRole.RUNNER, timedelta(seconds=60))

    assert cli.calls == [(["stop", "--time", "60", "runner-ALPHA-10"], timedelta(seconds=90))]


async def test_stop_rounds_a_fractional_grace_up() -> None:
    cli = ScriptedCli()

    await engine_over(cli).stop(SESSION, ContainerRole.SIDECAR, timedelta(seconds=1.2))

    assert cli.calls == [(["stop", "--time", "2", "sidecar-ALPHA-10"], timedelta(seconds=32))]


async def test_stop_with_no_grace_asks_for_zero_seconds_and_waits_the_default() -> None:
    cli = ScriptedCli()

    await engine_over(cli).stop(SESSION, ContainerRole.RUNNER, timedelta(0))

    assert cli.calls == [(["stop", "--time", "0", "runner-ALPHA-10"], DEFAULT_TIMEOUT)]


async def test_remove_removes_the_container_by_name() -> None:
    cli = ScriptedCli()

    await engine_over(cli).remove(SESSION, ContainerRole.RUNNER)

    assert cli.calls == [(["rm", "runner-ALPHA-10"], DEFAULT_TIMEOUT)]


@pytest.mark.parametrize("action", ["stop", "remove"])
async def test_stopping_or_removing_an_absent_container_is_refused(action: str) -> None:
    engine = engine_over(failing("Error response from daemon: No such container: runner-ALPHA-10"))

    with pytest.raises(NoSuchContainer) as caught:
        if action == "stop":
            await engine.stop(SESSION, ContainerRole.RUNNER, GRACE)
        else:
            await engine.remove(SESSION, ContainerRole.RUNNER)

    assert (caught.value.session, caught.value.role) == (SESSION, ContainerRole.RUNNER)
    assert str(caught.value) == "no runner container of the session ALPHA-10"


async def test_containers_lists_with_the_all_flag_and_the_session_label_filter() -> None:
    cli = ScriptedCli()

    assert await engine_over(cli).containers() == []

    assert cli.calls == [
        (
            [
                "ps",
                "-a",
                "--filter",
                "label=specwrit-orchestrator.session",
                "--format",
                "{{json .}}",
            ],
            DEFAULT_TIMEOUT,
        )
    ]


async def test_inventory_lists_the_same_containers_with_their_image() -> None:
    row = json.dumps(
        {
            "Names": "runner-ALPHA-10",
            "Image": "agent-runner:2",
            "Labels": ",".join(
                [
                    "specwrit-orchestrator.session=ALPHA-10",
                    "specwrit-orchestrator.attempt=1",
                    "specwrit-orchestrator.project=alpha",
                    "specwrit-orchestrator.situation=start_ticket",
                    "specwrit-orchestrator.role=runner",
                ]
            ),
        }
    )
    cli = ScriptedCli(Completed(code=0, stdout=row + "\n", stderr=""))
    engine = engine_over(cli)

    assert await engine.inventory() == [ListedContainer(container=RUNNER, image="agent-runner:2")]
    assert await engine.containers() == [RUNNER]
    assert cli.calls[0] == cli.calls[1]


async def test_a_container_without_the_session_label_is_never_in_the_inventory() -> None:
    foreign = json.dumps({"Names": "billing-db", "Image": "postgres:16", "Labels": "team=billing"})
    unlabelled = json.dumps({"Names": "bare", "Image": "alpine", "Labels": ""})
    cli = ScriptedCli(Completed(code=0, stdout=f"{foreign}\n{unlabelled}\n", stderr=""))

    assert await engine_over(cli).inventory() == []


async def test_running_asks_the_engine_for_the_running_names_and_keeps_the_requested_ones() -> None:
    cli = ScriptedCli(Completed(code=0, stdout="egress-proxy\nother\n", stderr=""))

    found = await engine_over(cli).running(["egress-proxy", "maven-mirror"])

    assert found == frozenset({"egress-proxy"})
    assert cli.calls == [(["ps", "--format", "{{.Names}}"], DEFAULT_TIMEOUT)]


async def test_running_answers_nothing_when_no_container_runs() -> None:
    assert await engine_over(ScriptedCli()).running(["egress-proxy"]) == frozenset()


@pytest.mark.parametrize(
    "stderr",
    [
        "Cannot connect to the Docker daemon at unix:///nonexistent. Is the docker daemon "
        "running?\n",
        'error during connect: Get "http://bogus:2375/v1.47/containers/json": dial tcp: lookup '
        "bogus: no such host\n",
        "docker: Cannot connect to the Docker daemon at tcp://127.0.0.1:1. Is the docker "
        "daemon running?.\nSee 'docker run --help'.\n",
        "failed to connect to the docker API at unix:///nonexistent; check if the path is "
        "correct and if the daemon is running: dial unix /nonexistent: connect: no such file "
        "or directory\n",
    ],
    ids=["cannot connect", "error during connect", "run cannot connect", "failed to connect"],
)
async def test_every_call_reports_an_engine_that_cannot_be_reached(stderr: str) -> None:
    engine = engine_over(failing(stderr))
    calls = {
        "containers": engine.containers(),
        "inventory": engine.inventory(),
        "start": engine.start(SPEC),
        "stop": engine.stop(SESSION, ContainerRole.RUNNER, GRACE),
        "remove": engine.remove(SESSION, ContainerRole.RUNNER),
        "running": engine.running(["x"]),
        "run_maintenance": engine.run_maintenance(PROBE),
        "follow": engine.follow(SESSION, ContainerRole.RUNNER, lambda line: None),
        "resumed follow": engine.follow(SESSION, ContainerRole.RUNNER, lambda line: None, SINCE),
        "wait": engine.wait(SESSION, ContainerRole.RUNNER),
    }
    answers: dict[str, str] = {}
    for name, call in calls.items():
        with pytest.raises(EngineUnavailable) as caught:
            await call
        answers[name] = str(caught.value)

    assert answers == dict.fromkeys(calls, stderr.strip())


async def test_an_unexpected_failure_raises_with_the_stderr_of_the_command() -> None:
    cli = failing("docker: Error response from daemon: pull access denied for nope\n", code=125)

    with pytest.raises(CommandFailed) as caught:
        await engine_over(cli).start(SPEC)

    assert str(caught.value) == (
        "docker run failed with exit code 125: "
        "docker: Error response from daemon: pull access denied for nope"
    )
    assert (caught.value.code, caught.value.stderr) == (
        125,
        "docker: Error response from daemon: pull access denied for nope",
    )


@pytest.mark.parametrize(
    ("call", "verb"),
    [
        ("containers", "ps"),
        ("inventory", "ps"),
        ("running", "ps"),
        ("remove", "rm"),
        ("stop", "stop"),
        ("follow", "logs"),
        ("wait", "wait"),
    ],
)
async def test_an_unexpected_failure_of_any_call_names_its_subcommand(call: str, verb: str) -> None:
    engine = engine_over(failing("boom\n", code=2))

    with pytest.raises(CommandFailed) as caught:
        match call:
            case "containers":
                await engine.containers()
            case "inventory":
                await engine.inventory()
            case "running":
                await engine.running(["x"])
            case "remove":
                await engine.remove(SESSION, ContainerRole.RUNNER)
            case "follow":
                await engine.follow(SESSION, ContainerRole.RUNNER, lambda line: None)
            case "wait":
                await engine.wait(SESSION, ContainerRole.RUNNER)
            case _:
                await engine.stop(SESSION, ContainerRole.RUNNER, GRACE)

    assert str(caught.value) == f"docker {verb} failed with exit code 2: boom"


@pytest.mark.parametrize("code", [0, 1, 125], ids=["success", "failure", "docker error"])
async def test_a_maintenance_run_answers_the_exit_code_of_the_container(code: int) -> None:
    cli = ScriptedCli(Completed(code=code, stdout="", stderr="the probe said no\n"))

    assert (await engine_over(cli).run_maintenance(PROBE)).code == code


async def test_a_maintenance_run_answers_its_output_standard_then_error() -> None:
    cli = ScriptedCli(Completed(code=1, stdout="saved 2 files\n", stderr="warning: dirty\n"))

    assert await engine_over(cli).run_maintenance(PROBE) == MaintenanceRun(
        code=1, output="saved 2 files\nwarning: dirty\n"
    )


async def test_a_maintenance_run_is_a_foreground_run_with_the_start_timeout() -> None:
    cli = ScriptedCli()

    await engine_over(cli).run_maintenance(PROBE)

    assert cli.calls == [(["run", "--rm", "agent-runner", "docker", "info"], START_TIMEOUT)]


async def test_follow_streams_the_timestamped_output_of_the_container_line_by_line() -> None:
    cli = ScriptedCli(lines=["2026-10-22T10:00:00.1Z one", "2026-10-22T10:00:01.2Z two"])
    seen: list[str] = []

    await engine_over(cli).follow(SESSION, ContainerRole.RUNNER, seen.append)

    assert cli.streamed == [["logs", "--follow", "--timestamps", "runner-ALPHA-10"]]
    assert seen == ["2026-10-22T10:00:00.1Z one", "2026-10-22T10:00:01.2Z two"]


async def test_follow_of_a_container_that_is_gone_is_refused() -> None:
    cli = failing("Error response from daemon: No such container: sidecar-ALPHA-10\n")

    with pytest.raises(NoSuchContainer) as caught:
        await engine_over(cli).follow(SESSION, ContainerRole.SIDECAR, lambda line: None)

    assert str(caught.value) == "no sidecar container of the session ALPHA-10"


async def test_follow_stops_when_the_reader_of_a_line_fails() -> None:
    cli = ScriptedCli(lines=["one", "two"])
    seen: list[str] = []

    def refuse(line: str) -> None:
        seen.append(line)
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        await engine_over(cli).follow(SESSION, ContainerRole.RUNNER, refuse)

    assert seen == ["one"]


@pytest.mark.parametrize("code", [0, 3, 137], ids=["success", "failure", "killed"])
async def test_wait_answers_the_exit_code_of_the_container(code: int) -> None:
    cli = ScriptedCli(lines=[str(code)])

    assert await engine_over(cli).wait(SESSION, ContainerRole.RUNNER) == code
    assert cli.streamed == [["wait", "runner-ALPHA-10"]]


@pytest.mark.parametrize("lines", [["running"], [], ["0", "1"]], ids=["text", "none", "two"])
async def test_wait_refuses_an_output_that_is_not_an_exit_code(lines: list[str]) -> None:
    with pytest.raises(UnrecognisedOutput) as caught:
        await engine_over(ScriptedCli(lines=lines)).wait(SESSION, ContainerRole.RUNNER)

    assert str(caught.value) == (
        f"docker wait answered a line that is not an exit code: {chr(10).join(lines)!r}"
    )


async def test_wait_of_a_container_that_is_gone_is_refused() -> None:
    cli = failing("Error response from daemon: No such container: runner-ALPHA-10\n")

    with pytest.raises(NoSuchContainer) as caught:
        await engine_over(cli).wait(SESSION, ContainerRole.RUNNER)

    assert str(caught.value) == "no runner container of the session ALPHA-10"


async def test_the_argument_list_of_each_call_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    binary = tmp_path / "docker"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    engine = DockerEngine(DockerCli(str(binary)))

    with caplog.at_level(logging.INFO):
        await engine.containers()
        await engine.start(SPEC)
        await engine.stop(SESSION, ContainerRole.RUNNER, GRACE)
        await engine.remove(SESSION, ContainerRole.RUNNER)
        await engine.running(["x"])

    def logged(*args: str) -> tuple[int, str]:
        return (logging.INFO, f"docker call: {[str(binary), *args]}")

    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        logged(
            "ps", "-a", "--filter", "label=specwrit-orchestrator.session", "--format", "{{json .}}"
        ),
        logged(
            "run",
            "-d",
            "--name",
            "runner-ALPHA-10",
            "--label",
            "specwrit-orchestrator.session=ALPHA-10",
            "--label",
            "specwrit-orchestrator.attempt=1",
            "--label",
            "specwrit-orchestrator.project=alpha",
            "--label",
            "specwrit-orchestrator.situation=start_ticket",
            "--label",
            "specwrit-orchestrator.role=runner",
            "agent-runner",
            "runner",
        ),
        logged("stop", "--time", "60", "runner-ALPHA-10"),
        logged("rm", "runner-ALPHA-10"),
        logged("ps", "--format", "{{.Names}}"),
    ]


async def test_the_value_of_an_environment_entry_of_the_spec_is_not_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    binary = tmp_path / "docker"
    binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    spec = replace(SPEC, env={"TOKEN": "s3cret"})

    with caplog.at_level(logging.INFO):
        await DockerEngine(DockerCli(str(binary))).start(spec)

    (record,) = caplog.records
    assert [(record.levelno, record.getMessage())] == [
        (
            logging.INFO,
            f"docker call: ['{binary}', 'run', '-d', '--name', 'runner-ALPHA-10', "
            "'-e', 'TOKEN=<hidden>', "
            "'--label', 'specwrit-orchestrator.session=ALPHA-10', "
            "'--label', 'specwrit-orchestrator.attempt=1', "
            "'--label', 'specwrit-orchestrator.project=alpha', "
            "'--label', 'specwrit-orchestrator.situation=start_ticket', "
            "'--label', 'specwrit-orchestrator.role=runner', 'agent-runner', 'runner']",
        )
    ]


async def test_follow_resumed_asks_for_the_lines_after_the_microsecond_of_the_last_kept() -> None:
    cli = ScriptedCli()

    await engine_over(cli).follow(SESSION, ContainerRole.RUNNER, lambda line: None, SINCE)

    assert cli.streamed == [
        [
            "logs",
            "--follow",
            "--timestamps",
            "--since",
            "2026-10-22T10:00:01.200001Z",
            "runner-ALPHA-10",
        ]
    ]


@pytest.mark.parametrize(
    ("since", "rendered"),
    [
        (datetime(2026, 10, 22, 10, 0, 1, tzinfo=UTC), "2026-10-22T10:00:01.000001Z"),
        (datetime(2026, 10, 22, 10, 0, 1, 999999, tzinfo=UTC), "2026-10-22T10:00:02.000000Z"),
        (
            datetime(2026, 10, 22, 12, 0, 1, 5, tzinfo=timezone(timedelta(hours=2))),
            "2026-10-22T10:00:01.000006Z",
        ),
    ],
    ids=["no fraction", "carry into the second", "offset zone"],
)
async def test_the_start_of_a_resumed_follow_is_rendered_in_utc_with_its_fraction(
    since: datetime, rendered: str
) -> None:
    cli = ScriptedCli()

    await engine_over(cli).follow(SESSION, ContainerRole.RUNNER, lambda line: None, since)

    assert cli.streamed[0][3:5] == ["--since", rendered]


async def test_a_resumed_follow_from_a_time_without_a_zone_is_refused() -> None:
    cli = ScriptedCli()

    with pytest.raises(ValueError, match="the start of a follow carries no time zone"):
        await engine_over(cli).follow(
            SESSION, ContainerRole.RUNNER, lambda line: None, datetime(2026, 10, 22, 10, 0, 1)
        )

    assert cli.streamed == []


async def test_exits_filters_the_die_events_of_the_runners_at_the_engine() -> None:
    cli = ScriptedCli(lines=[DIE])

    with pytest.raises(EngineUnavailable):
        [found async for found in engine_over(cli).exits()]

    assert cli.streamed == [EVENTS_ARGUMENTS]


async def test_exits_hands_on_one_exit_per_event_and_skips_the_unreadable_ones() -> None:
    cli = ScriptedCli(lines=[exit_line("ALPHA-10"), exit_line("a b"), exit_line("ALPHA-11")])
    seen: list[RunnerExit] = []

    with pytest.raises(EngineUnavailable):
        async for found in engine_over(cli).exits():
            seen.append(found)

    assert seen == [
        RunnerExit(session=SessionId("ALPHA-10"), attempt=Attempt(1), project=ProjectId("alpha")),
        RunnerExit(session=SessionId("ALPHA-11"), attempt=Attempt(1), project=ProjectId("alpha")),
    ]


async def test_exits_that_ends_cleanly_reports_an_engine_that_stopped_answering() -> None:
    with pytest.raises(EngineUnavailable) as caught:
        [found async for found in engine_over(ScriptedCli()).exits()]

    assert str(caught.value) == "docker events ended: the engine stopped answering"


async def test_exits_refuses_a_line_that_is_not_an_event() -> None:
    cli = ScriptedCli(lines=["not json"])

    with pytest.raises(UnrecognisedOutput) as caught:
        [found async for found in engine_over(cli).exits()]

    assert str(caught.value) == "docker events answered a line that is not an event: 'not json'"


async def test_exits_reports_a_failure_of_the_command_as_an_engine_that_stopped_answering() -> None:
    cli = failing("boom\n", code=2)

    with pytest.raises(EngineUnavailable) as caught:
        [found async for found in engine_over(cli).exits()]

    assert str(caught.value) == "docker events failed with exit code 2: boom"
    assert isinstance(caught.value.__cause__, CommandFailed)


async def test_exits_never_reports_the_absence_of_a_container() -> None:
    cli = failing("Error: No such container: runner-ALPHA-10\n")

    with pytest.raises(EngineUnavailable) as caught:
        [found async for found in engine_over(cli).exits()]

    assert (
        str(caught.value)
        == "docker events failed with exit code 1: Error: No such container: runner-ALPHA-10"
    )


async def test_exits_stops_following_when_its_reader_closes_it() -> None:
    cli = ScriptedCli(lines=[DIE, exit_line("ALPHA-11")])
    exits = engine_over(cli).exits()

    first = await anext(exits)
    await exits.aclose()

    assert first == RunnerExit(
        session=SessionId("ALPHA-10"), attempt=Attempt(1), project=ProjectId("alpha")
    )
    assert (cli.handed_on, cli.closed) == (1, 1)


@pytest.mark.parametrize(
    "stderr",
    [
        "Cannot connect to the Docker daemon at unix:///nonexistent. Is the docker daemon "
        "running?\n",
        'error during connect: Get "http://bogus:2375/v1.47/events": EOF\n',
    ],
    ids=["cannot connect", "error during connect"],
)
async def test_exits_reports_an_engine_that_cannot_be_reached(stderr: str) -> None:
    with pytest.raises(EngineUnavailable) as caught:
        [found async for found in engine_over(failing(stderr)).exits()]

    assert str(caught.value) == stderr.strip()


async def test_exits_reports_the_engine_that_cannot_be_reached_when_it_says_so_as_a_line() -> None:
    said = "Cannot connect to the Docker daemon at unix:///nonexistent. Is it running?"
    cli = ScriptedCli(lines=[said])

    with pytest.raises(EngineUnavailable) as caught:
        [found async for found in engine_over(cli).exits()]

    assert str(caught.value) == said
