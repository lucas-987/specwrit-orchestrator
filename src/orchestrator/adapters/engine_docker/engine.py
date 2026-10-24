"""The `ContainerEngine` protocol over the `docker` command line."""

import math
from collections.abc import Callable, Sequence
from contextlib import aclosing
from datetime import timedelta

from orchestrator.adapters.engine_docker import labels
from orchestrator.adapters.engine_docker.arguments import maintenance_arguments, run_arguments
from orchestrator.adapters.engine_docker.cli import Cli, Completed
from orchestrator.adapters.engine_docker.errors import CommandFailed, UnrecognisedOutput
from orchestrator.adapters.engine_docker.listing import read_containers
from orchestrator.core.model.values import SessionId
from orchestrator.core.ports.engine import (
    Container,
    ContainerEngine,
    ContainerExists,
    ContainerRole,
    ContainerSpec,
    EngineUnavailable,
    MaintenanceRun,
    NoSuchContainer,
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
    `follow` and `wait`, which wait for the container to end."""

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
        result = await self._run(
            ["ps", "-a", "--filter", f"label={labels.SESSION}", "--format", "{{json .}}"],
            self._call_timeout,
        )
        return read_containers(_succeeded(result, "ps"))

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
        self, session: SessionId, role: ContainerRole, on_line: Callable[[str], None]
    ) -> None:
        name = container_name(session, role)
        await self._stream(["logs", "--follow", "--timestamps", name], session, role, on_line)

    async def wait(self, session: SessionId, role: ContainerRole) -> int:
        lines: list[str] = []
        await self._stream(["wait", container_name(session, role)], session, role, lines.append)
        if len(lines) == 1 and lines[0].isdecimal():
            return int(lines[0])
        raise UnrecognisedOutput("\n".join(lines), command="docker wait", expected="an exit code")

    async def _stream(
        self,
        args: Sequence[str],
        session: SessionId,
        role: ContainerRole,
        on_line: Callable[[str], None],
    ) -> None:
        try:
            async with aclosing(self._cli.stream(args)) as lines:
                async for line in lines:
                    on_line(line)
        except CommandFailed as failed:
            if any(text in failed.stderr for text in _UNREACHABLE):
                raise EngineUnavailable(failed.stderr.strip()) from failed
            if _ABSENT in failed.stderr:
                raise NoSuchContainer(session, role) from failed
            raise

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
