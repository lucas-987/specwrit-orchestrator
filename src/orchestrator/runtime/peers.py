"""The peers the orchestrator talks to, connected for a project."""

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from orchestrator.adapters.codehost_github.codehost import open_codehost
from orchestrator.adapters.engine_docker.cli import DockerCli
from orchestrator.adapters.engine_docker.engine import DockerEngine
from orchestrator.adapters.tracker_jira.scopes import project_scopes
from orchestrator.adapters.tracker_jira.tracker import open_tracker
from orchestrator.config import Config
from orchestrator.config.effective import effective
from orchestrator.core.ports.codehost import CodeHost
from orchestrator.core.ports.engine import ContainerEngine
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.tracker import Tracker


@dataclass(frozen=True, kw_only=True)
class Peers:
    tracker: Tracker
    code_host: CodeHost
    engine: ContainerEngine


type Connect = Callable[[Config, str, Mapping[str, str], Clock], AbstractAsyncContextManager[Peers]]


@asynccontextmanager
async def open_peers(
    config: Config, project: str, environ: Mapping[str, str], clock: Clock
) -> AsyncIterator[Peers]:
    """The tracker, the code host and the container engine of `project`, opened for as
    long as the caller keeps the context. Credentials come from `environ`; the container
    engine is reached the way the `docker` command line reaches it."""
    owner = effective(config, project).settings[("codehost", "owner")].value
    async with AsyncExitStack() as stack:
        tracker = await stack.enter_async_context(
            open_tracker(config.tracker, environ, clock=clock, scopes=project_scopes(config))
        )
        code_host = await stack.enter_async_context(
            open_codehost(
                config.codehost,
                environ,
                owner=owner,
                retries=config.tracker.retries,
                breaker=config.tracker.breaker,
                clock=clock,
            )
        )
        yield Peers(tracker=tracker, code_host=code_host, engine=open_engine())


def open_engine() -> ContainerEngine:
    """The container engine, reached the way the `docker` command line reaches it."""
    return DockerEngine(DockerCli())
