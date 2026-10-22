"""One call of the `docker` command line: an argument list, a timeout, the captured output."""

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

from orchestrator.core.ports.engine import EngineUnavailable

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Completed:
    code: int
    stdout: str
    stderr: str


class Cli(Protocol):
    async def run(self, args: Sequence[str], timeout: timedelta) -> Completed: ...


class DockerCli:
    """Runs `binary` with an argument list, never through a shell. Without `environ` the
    process environment is inherited, `DOCKER_HOST` included. The argument list is logged:
    secrets never reach it, they go through an env file."""

    def __init__(self, binary: str = "docker", environ: Mapping[str, str] | None = None) -> None:
        self._binary = binary
        self._environ = None if environ is None else dict(environ)

    async def run(self, args: Sequence[str], timeout: timedelta) -> Completed:
        command = [self._binary, *args]
        logger.info("docker call: %s", command)
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._environ,
            )
        except OSError as error:
            raise EngineUnavailable(
                f"cannot run {self._binary}: {(error.strerror or type(error).__name__).lower()}"
            ) from error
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
        assert process.returncode is not None
        return Completed(
            process.returncode,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )


async def _kill(process: asyncio.subprocess.Process) -> None:
    process.kill()
    await process.wait()
