"""The adoption of the sessions at start, for every project of the configuration."""

from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from orchestrator.adapters.engine_docker.errors import CommandFailed, UnrecognisedOutput
from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.credentials import MissingCredential
from orchestrator.adapters.tracker_jira.errors import JiraError
from orchestrator.config import Config
from orchestrator.config.core_view import project_config
from orchestrator.core.model.values import ProjectId
from orchestrator.core.ports.engine import EngineUnavailable
from orchestrator.core.ports.store import Store
from orchestrator.core.ports.tracker import Tracker
from orchestrator.execution.adoption import Adopter
from orchestrator.execution.followers import Following, SessionFollowers
from orchestrator.reconcile.steps import session_collector
from orchestrator.runtime.shell import Shell

ADOPTION_ERRORS = (
    EngineUnavailable,
    CommandFailed,
    UnrecognisedOutput,
    PeerUnavailable,
    JiraError,
    MissingCredential,
)


class AdoptionFailed(Exception):
    """A peer the adoption needs did not answer: the daemon does not start, since a session it
    did not follow again would be forgotten."""

    def __init__(self, error: Exception) -> None:
        super().__init__(f"adoption failed: {error}")


async def adopt_sessions(
    config: Config, shell: Shell, store: Store, followers: list[Following]
) -> None:
    """Adopts the sessions of every project of `config`, enabled or not. Whoever follows a
    session is added to `followers` as soon as it exists, so that the caller lets go of them
    whatever happens. Raises `AdoptionFailed`."""
    engine = shell.engine()
    try:
        for name, project in config.projects.items():
            following = SessionFollowers(session_collector(config, name, shell, engine, store))
            followers.append(following)
            await Adopter(
                project=ProjectId(name),
                config=project_config(config, name),
                tracker_key=project.tracker_key,
                tracker=_opening_tracker(config, name, shell),
                engine=engine,
                store=store,
                clock=shell.clock,
                followers=following,
                stop_grace=config.sessions.stop_grace,
            ).adopt()
    except ADOPTION_ERRORS as error:
        raise AdoptionFailed(error) from error


def _opening_tracker(
    config: Config, project: str, shell: Shell
) -> Callable[[], AbstractAsyncContextManager[Tracker]]:
    def open_tracker() -> AbstractAsyncContextManager[Tracker]:
        return _tracker_of(config, project, shell)

    return open_tracker


@asynccontextmanager
async def _tracker_of(config: Config, project: str, shell: Shell) -> AsyncIterator[Tracker]:
    async with shell.connect(config, project, shell.environ, shell.clock) as peers:
        yield peers.tracker
