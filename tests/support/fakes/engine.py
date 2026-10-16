"""A container engine keeping its containers in memory."""

from dataclasses import dataclass, field
from datetime import timedelta

from orchestrator.core.engine import (
    Container,
    ContainerExists,
    ContainerRole,
    ContainerSpec,
    NoSuchContainer,
)
from orchestrator.core.values import SessionId


@dataclass(frozen=True)
class Stopped:
    session: SessionId
    role: ContainerRole
    grace: timedelta


@dataclass
class FakeEngine:
    """`started`, `stopped`, `removed` and `maintenance` record the calls in order.

    `maintenance_exit_codes` are answered in order by the maintenance runs, then zero.
    """

    maintenance_exit_codes: list[int] = field(default_factory=list)
    started: list[ContainerSpec] = field(default_factory=list)
    stopped: list[Stopped] = field(default_factory=list)
    removed: list[tuple[SessionId, ContainerRole]] = field(default_factory=list)
    maintenance: list[ContainerSpec] = field(default_factory=list)
    _present: dict[tuple[SessionId, ContainerRole], Container] = field(default_factory=dict)

    async def containers(self) -> list[Container]:
        return list(self._present.values())

    async def start(self, spec: ContainerSpec) -> None:
        identity = (spec.container.session, spec.container.role)
        if identity in self._present:
            raise ContainerExists(
                f"a {spec.container.role} container of the session "
                f"{spec.container.session} already exists"
            )
        self._present[identity] = spec.container
        self.started.append(spec)

    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None:
        self._require(session, role)
        self.stopped.append(Stopped(session, role, grace))

    async def remove(self, session: SessionId, role: ContainerRole) -> None:
        self._require(session, role)
        del self._present[(session, role)]
        self.removed.append((session, role))

    async def run_maintenance(self, spec: ContainerSpec) -> int:
        self.maintenance.append(spec)
        return self.maintenance_exit_codes.pop(0) if self.maintenance_exit_codes else 0

    def _require(self, session: SessionId, role: ContainerRole) -> None:
        if (session, role) not in self._present:
            raise NoSuchContainer(f"no {role} container of the session {session}")
