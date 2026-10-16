"""The containers of the orchestrator, as the core sees them."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Protocol

from orchestrator.core.attempts import Situation
from orchestrator.core.values import Attempt, ProjectId, SessionId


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
class ContainerSpec:
    container: Container
    image: str
    argv: tuple[str, ...]


class ContainerExists(Exception):
    """A container of this session and role already exists."""


class NoSuchContainer(Exception):
    """No container of this session and role exists."""


class ContainerEngine(Protocol):
    """At most one container per session and role. `start` raises `ContainerExists` for a
    second one; `stop` and `remove` raise `NoSuchContainer` for an absent one. A maintenance
    container runs to its end and is removed: `run_maintenance` answers its exit code."""

    async def containers(self) -> Sequence[Container]: ...

    async def start(self, spec: ContainerSpec) -> None: ...

    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None: ...

    async def remove(self, session: SessionId, role: ContainerRole) -> None: ...

    async def run_maintenance(self, spec: ContainerSpec) -> int: ...
