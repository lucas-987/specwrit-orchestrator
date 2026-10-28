"""The containers of the orchestrator, as the core sees them."""

from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId


class ContainerRole(StrEnum):
    RUNNER = "runner"
    SIDECAR = "sidecar"
    MAINTENANCE = "maintenance"


@dataclass(frozen=True, kw_only=True)
class Container:
    """What the labels of an orchestrator container say."""

    session: SessionId
    attempt: Attempt
    project: ProjectId
    situation: Situation
    role: ContainerRole


@dataclass(frozen=True, kw_only=True)
class ListedContainer:
    """A container the engine lists: what its labels say, and the image it was created from."""

    container: Container
    image: str


@dataclass(frozen=True, kw_only=True)
class RunnerExit:
    """A runner container ended: whose it was."""

    session: SessionId
    attempt: Attempt
    project: ProjectId


def container_name(session: SessionId, role: ContainerRole) -> str:
    """The engine refuses a second container of this name: the last guard of one container per
    session and role."""
    return f"{role}-{session}"


@dataclass(frozen=True, kw_only=True)
class Mount:
    source: str
    target: str
    read_only: bool = False


@dataclass(frozen=True, kw_only=True)
class ContainerSpec:
    """The container is named after its session and role (`container_name`). Secrets reach it
    through `env_file`, never through `env`. A sidecar is started to be removed when it stops."""

    container: Container
    image: str
    argv: tuple[str, ...]
    mounts: tuple[Mount, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    env_file: Path | None = None
    user: str | None = None
    network: str | None = None
    cpus: str | None = None
    memory: str | None = None
    entrypoint: str | None = None
    workdir: str | None = None
    privileged: bool = False


@dataclass(frozen=True)
class MaintenanceRun:
    """What a maintenance container did: its exit code, and its output (standard output, then
    standard error)."""

    code: int
    output: str = ""


class ContainerExists(Exception):
    """A container of this session and role already exists."""

    def __init__(self, session: SessionId, role: ContainerRole) -> None:
        super().__init__(f"a {role} container of the session {session} already exists")
        self.session = session
        self.role = role


class NoSuchContainer(Exception):
    """No container of this session and role exists."""

    def __init__(self, session: SessionId, role: ContainerRole) -> None:
        super().__init__(f"no {role} container of the session {session}")
        self.session = session
        self.role = role


class EngineUnavailable(Exception):
    """The engine did not answer: unreachable, or too slow."""


class ContainerEngine(Protocol):
    """At most one container per session and role. `start` raises `ContainerExists` for a
    second one; `stop` and `remove` raise `NoSuchContainer` for an absent one; every call raises
    `EngineUnavailable` when the engine does not answer. `running` answers which of the named
    containers, whoever started them, are running. A maintenance container runs to its end and
    is removed: `run_maintenance` answers its exit code and its output. `follow` hands each line
    of a container's output, prefixed with the engine's timestamp, to `on_line` until the
    container ends, whatever stream the line came from, and with `since` only the lines written
    after that instant, to the microsecond (the timestamp of the last line already kept); `wait`
    answers the exit code once it has ended.
    Both raise `NoSuchContainer` for an absent container and run with no time limit: the caller
    cancels them. `exits` hands on one `RunnerExit` per runner container that ends, none for a
    sidecar or a maintenance container, with no time limit; it never ends by itself: it raises
    `EngineUnavailable` when the engine stops answering, and the caller subscribes again.
    A runner that ends while no one is subscribed is not reported. `containers` lists every
    container that carries the session label, exited ones included; `inventory` lists the same
    containers with their image."""

    async def containers(self) -> Sequence[Container]: ...

    async def inventory(self) -> Sequence[ListedContainer]: ...

    async def start(self, spec: ContainerSpec) -> None: ...

    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None: ...

    async def remove(self, session: SessionId, role: ContainerRole) -> None: ...

    async def running(self, names: Sequence[str]) -> frozenset[str]: ...

    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun: ...

    async def follow(
        self,
        session: SessionId,
        role: ContainerRole,
        on_line: Callable[[str], None],
        since: datetime | None = None,
    ) -> None: ...

    async def wait(self, session: SessionId, role: ContainerRole) -> int: ...

    def exits(self) -> AsyncGenerator[RunnerExit]: ...
