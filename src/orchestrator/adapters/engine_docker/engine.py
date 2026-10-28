"""The `ContainerEngine` protocol over the `docker` command line."""

import math
from collections.abc import AsyncGenerator, Callable, Iterator, Sequence
from contextlib import aclosing, contextmanager
from datetime import UTC, datetime, timedelta

from orchestrator.adapters.engine_docker import labels
from orchestrator.adapters.engine_docker.arguments import maintenance_arguments, run_arguments
from orchestrator.adapters.engine_docker.cli import Cli, Completed
from orchestrator.adapters.engine_docker.errors import CommandFailed, UnrecognisedOutput
from orchestrator.adapters.engine_docker.events import read_exit
from orchestrator.adapters.engine_docker.listing import read_listing
from orchestrator.core.model.values import SessionId
from orchestrator.core.ports.engine import (
    Container,
    ContainerEngine,
    ContainerExists,
    ContainerRole,
    ContainerSpec,
    EngineUnavailable,
    ListedContainer,
    MaintenanceRun,
    NoSuchContainer,
    RunnerExit,
    container_name,
)

_UNREACHABLE = (
    "Cannot connect to the Docker daemon",
    "error during connect",
    "failed to connect to the docker API",
)
_NAME_IN_USE = "is already in use by container"
_ABSENT = "No such container"


class DockerEngine(ContainerEngine):
    """Every call waits `call_timeout`, except `start` and `run_maintenance`, which may pull an
    image and wait `start_timeout`, `stop`, which waits its grace plus `call_timeout`, and
    `follow` and `wait`, which wait for the container to end, and `exits`, which waits for the
    engine to stop answering."""

    def __init__(
        self,
        cli: Cli,
        *,
        call_timeout: timedelta = timedelta(seconds=30),
        start_timeout: timedelta = timedelta(minutes=5),
    ) -> None:
        self._cli = cli
        self._call_timeout = call_timeout
        self._start_timeout = start_timeout

    async def containers(self) -> list[Container]:
        return [listed.container for listed in await self.inventory()]

    async def inventory(self) -> list[ListedContainer]:
        result = await self._run(
            ["ps", "-a", "--filter", f"label={labels.SESSION}", "--format", "{{json .}}"],
            self._call_timeout,
        )
        return read_listing(_succeeded(result, "ps"))

    async def start(self, spec: ContainerSpec) -> None:
        result = await self._run(run_arguments(spec), self._start_timeout)
        if _NAME_IN_USE in result.stderr:
            raise ContainerExists(spec.container.session, spec.container.role)
        _succeeded(result, "run")

    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None:
        seconds = math.ceil(grace.total_seconds())
        result = await self._run(
            ["stop", "--time", str(seconds), container_name(session, role)],
            timedelta(seconds=seconds) + self._call_timeout,
        )
        _succeeded(_absent_refused(result, session, role), "stop")

    async def remove(self, session: SessionId, role: ContainerRole) -> None:
        result = await self._run(["rm", container_name(session, role)], self._call_timeout)
        _succeeded(_absent_refused(result, session, role), "rm")

    async def running(self, names: Sequence[str]) -> frozenset[str]:
        result = await self._run(["ps", "--format", "{{.Names}}"], self._call_timeout)
        return frozenset(_succeeded(result, "ps").split()) & frozenset(names)

    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun:
        """The exit code of the container, whatever it is (a failed image pull is code 125), and
        its output: standard output, then standard error."""
        result = await self._run(maintenance_arguments(spec), self._start_timeout)
        return MaintenanceRun(result.code, result.stdout + result.stderr)

    async def follow(
        self,
        session: SessionId,
        role: ContainerRole,
        on_line: Callable[[str], None],
        since: datetime | None = None,
    ) -> None:
        name = container_name(session, role)
        await self._stream(
            ["logs", "--follow", "--timestamps", *_since(since), name],
            on_line,
            absent=NoSuchContainer(session, role),
        )

    async def wait(self, session: SessionId, role: ContainerRole) -> int:
        lines: list[str] = []
        await self._stream(
            ["wait", container_name(session, role)],
            lines.append,
            absent=NoSuchContainer(session, role),
        )
        if len(lines) == 1 and lines[0].isdecimal():
            return int(lines[0])
        raise UnrecognisedOutput("\n".join(lines), command="docker wait", expected="an exit code")

    async def exits(self) -> AsyncGenerator[RunnerExit]:
        """The engine filters on the runner role: a sidecar or a maintenance container that ends
        sends no event. The stream has no end of its own: a command that ends or fails, whatever it
        prints, is the engine going away."""
        arguments = [
            "events",
            "--filter",
            f"label={labels.ROLE}={ContainerRole.RUNNER}",
            "--filter",
            "event=die",
            "--format",
            "{{json .}}",
        ]
        try:
            async with aclosing(self._cli.stream(arguments)) as lines:
                async for line in lines:
                    if (found := _exit_or_unreachable(line)) is not None:
                        yield found
        except CommandFailed as failed:
            unreachable = any(text in failed.stderr for text in _UNREACHABLE)
            raise EngineUnavailable(
                failed.stderr.strip() if unreachable else str(failed)
            ) from failed
        raise EngineUnavailable("docker events ended: the engine stopped answering")

    async def _stream(
        self,
        args: Sequence[str],
        on_line: Callable[[str], None],
        *,
        absent: NoSuchContainer,
    ) -> None:
        with _engine_errors(absent):
            async with aclosing(self._cli.stream(args)) as lines:
                async for line in lines:
                    on_line(line)

    async def _run(self, args: Sequence[str], timeout: timedelta) -> Completed:
        result = await self._cli.run(args, timeout)
        if result.code != 0 and any(text in result.stderr for text in _UNREACHABLE):
            raise EngineUnavailable(result.stderr.strip())
        return result


def _absent_refused(result: Completed, session: SessionId, role: ContainerRole) -> Completed:
    if _ABSENT in result.stderr:
        raise NoSuchContainer(session, role)
    return result


def _succeeded(result: Completed, subcommand: str) -> str:
    if result.code != 0:
        raise CommandFailed(subcommand, result.code, result.stderr.strip())
    return result.stdout


def _exit_or_unreachable(line: str) -> RunnerExit | None:
    """The command writes its errors to the stream the events come on: a line that says the
    engine is unreachable is that error, before the command ends."""
    try:
        return read_exit(line)
    except UnrecognisedOutput:
        if any(text in line for text in _UNREACHABLE):
            raise EngineUnavailable(line.strip()) from None
        raise


@contextmanager
def _engine_errors(absent: NoSuchContainer) -> Iterator[None]:
    try:
        yield
    except CommandFailed as failed:
        if any(text in failed.stderr for text in _UNREACHABLE):
            raise EngineUnavailable(failed.stderr.strip()) from failed
        if _ABSENT in failed.stderr:
            raise absent from failed
        raise


def _since(start: datetime | None) -> list[str]:
    """`docker logs --since` includes a line written at the very instant, and a datetime keeps
    microseconds where the engine stamps nanoseconds: the next microsecond leaves out the line
    the instant belongs to."""
    if start is None:
        return []
    if start.tzinfo is None:
        raise ValueError("the start of a follow carries no time zone")
    after = start.astimezone(UTC) + timedelta(microseconds=1)
    return ["--since", after.isoformat(timespec="microseconds").replace("+00:00", "Z")]
