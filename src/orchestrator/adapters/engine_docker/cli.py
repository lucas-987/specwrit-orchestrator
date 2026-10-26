"""One call of the `docker` command line: an argument list, a timeout, the captured output."""

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

from orchestrator.adapters.engine_docker.errors import CommandFailed
from orchestrator.core.ports.engine import EngineUnavailable

logger = logging.getLogger(__name__)

_READ_SIZE = 65536
_TAIL_LINES = 10


@dataclass(frozen=True)
class Completed:
    code: int
    stdout: str
    stderr: str


class Cli(Protocol):
    async def run(self, args: Sequence[str], timeout: timedelta) -> Completed: ...

    def stream(self, args: Sequence[str]) -> AsyncGenerator[str]: ...


class DockerCli(Cli):
    """Runs `binary` with an argument list, never through a shell. Without `environ` the
    process environment is inherited, `DOCKER_HOST` included. The argument list is logged with
    the value of each `-e NAME=VALUE` hidden, so a secret handed over by mistake in `env` is
    not written; secrets go through an env file."""

    def __init__(self, binary: str = "docker", environ: Mapping[str, str] | None = None) -> None:
        self._binary = binary
        self._environ = None if environ is None else dict(environ)

    async def run(self, args: Sequence[str], timeout: timedelta) -> Completed:
        process = await self._spawn(args, asyncio.subprocess.PIPE)
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout.total_seconds())
        except TimeoutError:
            await _kill(process)
            raise EngineUnavailable(
                f"docker {args[0]} did not answer within {timeout.total_seconds():g} s"
            ) from None
        except asyncio.CancelledError:
            await _kill(process)
            raise
        return Completed(
            await process.wait(),
            stdout.decode(errors="replace"),
            stderr.decode(errors="replace"),
        )

    async def stream(self, args: Sequence[str]) -> AsyncGenerator[str]:
        """The lines of both outputs as they come, with no time limit: the caller ends the call
        by cancelling or closing it, which kills the program. A program that ends with a
        non-zero code raises `CommandFailed`, whose message holds the last lines it wrote."""
        process = await self._spawn(args, asyncio.subprocess.STDOUT)
        assert process.stdout is not None
        tail: deque[str] = deque(maxlen=_TAIL_LINES)
        try:
            async for line in _lines(process.stdout):
                tail.append(line)
                yield line
            code = await process.wait()
        except BaseException:
            await _kill(process)
            raise
        if code != 0:
            raise CommandFailed(args[0], code, "\n".join(tail))

    async def _spawn(self, args: Sequence[str], stderr: int) -> asyncio.subprocess.Process:
        command = [self._binary, *args]
        logger.info("docker call: %s", _without_env_values(command))
        try:
            return await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=stderr,
                env=self._environ,
            )
        except OSError as error:
            raise EngineUnavailable(
                f"cannot run {self._binary}: {(error.strerror or type(error).__name__).lower()}"
            ) from error


async def _lines(reader: asyncio.StreamReader) -> AsyncIterator[str]:
    pending = b""
    while chunk := await reader.read(_READ_SIZE):
        *complete, pending = (pending + chunk).split(b"\n")
        for line in complete:
            yield line.decode(errors="replace")
    if pending:
        yield pending.decode(errors="replace")


async def _kill(process: asyncio.subprocess.Process) -> None:
    """Kills the program, unless it is already gone: the error that led here must not be
    replaced by a failure to kill."""
    with contextlib.suppress(ProcessLookupError):
        process.kill()
    await process.wait()


def _without_env_values(command: Sequence[str]) -> list[str]:
    shown = list(command)
    for index, argument in enumerate(shown[:-1]):
        if argument == "-e" and "=" in shown[index + 1]:
            shown[index + 1] = shown[index + 1].partition("=")[0] + "=<hidden>"
    return shown
