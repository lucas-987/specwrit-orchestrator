"""A container engine keeping its containers in memory."""

from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from orchestrator.core.model.values import SessionId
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
    container_name,
)
from orchestrator.parsers.timestamps import split_timestamp


@dataclass(frozen=True)
class Stopped:
    session: SessionId
    role: ContainerRole
    grace: timedelta


@dataclass
class FakeEngine:
    """`started`, `stopped`, `removed` and `maintenance` record the calls in order.

    `calls` names every call in the order made ("start runner", "run maintenance").
    `maintenance_exit_codes` are answered in order by the maintenance runs, then zero, each with
    `maintenance_output`.
    `output` is what `follow` hands over, line by line, and `exit_code` what `wait` answers,
    for any container present. With a start, `follow` hands over the lines written after it,
    which therefore all begin with a timestamp.
    `exit_events` are what `exits` hands over, then it raises `EngineUnavailable`, as the real
    stream does when the engine stops answering.
    `unreachable` makes `containers`, `inventory`, `running` and `exits` raise `EngineUnavailable`.
    `running_names` are the containers running whatever their session: started containers join
    them and stopped ones leave. A stopped sidecar is gone: the engine starts it with `--rm`.
    """

    maintenance_exit_codes: list[int] = field(default_factory=list)
    output: list[str] = field(default_factory=list)
    exit_code: int = 0
    exit_events: list[RunnerExit] = field(default_factory=list)
    unreachable: bool = False
    maintenance_output: str = ""
    started: list[ContainerSpec] = field(default_factory=list)
    stopped: list[Stopped] = field(default_factory=list)
    removed: list[tuple[SessionId, ContainerRole]] = field(default_factory=list)
    maintenance: list[ContainerSpec] = field(default_factory=list)
    running_names: set[str] = field(default_factory=set)
    calls: list[str] = field(default_factory=list)
    _present: dict[tuple[SessionId, ContainerRole], ListedContainer] = field(default_factory=dict)

    def leave(self, container: Container, image: str = "agent-runner") -> None:
        """A running container started before the test, by an earlier daemon: no call is
        recorded."""
        identity = (container.session, container.role)
        self._present[identity] = ListedContainer(container=container, image=image)
        self.running_names.add(container_name(*identity))

    async def containers(self) -> list[Container]:
        return [listed.container for listed in await self.inventory()]

    async def inventory(self) -> list[ListedContainer]:
        self._reach()
        return list(self._present.values())

    async def start(self, spec: ContainerSpec) -> None:
        self.calls.append(f"start {spec.container.role}")
        identity = (spec.container.session, spec.container.role)
        if identity in self._present:
            raise ContainerExists(spec.container.session, spec.container.role)
        self._present[identity] = ListedContainer(container=spec.container, image=spec.image)
        self.running_names.add(container_name(*identity))
        self.started.append(spec)

    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None:
        self.calls.append(f"stop {role}")
        self._require(session, role)
        self.running_names.discard(container_name(session, role))
        self.stopped.append(Stopped(session, role, grace))
        if role is ContainerRole.SIDECAR:
            del self._present[(session, role)]

    async def remove(self, session: SessionId, role: ContainerRole) -> None:
        self.calls.append(f"remove {role}")
        self._require(session, role)
        del self._present[(session, role)]
        self.running_names.discard(container_name(session, role))
        self.removed.append((session, role))

    async def running(self, names: Sequence[str]) -> frozenset[str]:
        self._reach()
        return frozenset(names) & self.running_names

    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun:
        self.calls.append("run maintenance")
        self.maintenance.append(spec)
        code = self.maintenance_exit_codes.pop(0) if self.maintenance_exit_codes else 0
        return MaintenanceRun(code, self.maintenance_output)

    async def follow(
        self,
        session: SessionId,
        role: ContainerRole,
        on_line: Callable[[str], None],
        since: datetime | None = None,
    ) -> None:
        self.calls.append(f"follow {role}")
        self._require(session, role)
        for line in self.output:
            if since is None or _written_at(line) > since:
                on_line(line)

    async def exits(self) -> AsyncGenerator[RunnerExit]:
        self._reach()
        for found in self.exit_events:
            yield found
        raise EngineUnavailable("the fake engine does not answer")

    async def wait(self, session: SessionId, role: ContainerRole) -> int:
        self.calls.append(f"wait {role}")
        self._require(session, role)
        return self.exit_code

    def _require(self, session: SessionId, role: ContainerRole) -> None:
        if (session, role) not in self._present:
            raise NoSuchContainer(session, role)

    def _reach(self) -> None:
        if self.unreachable:
            raise EngineUnavailable("the fake engine does not answer")


def _written_at(line: str) -> datetime:
    split = split_timestamp(line)
    if split is None:
        raise ValueError(f"the output line {line!r} has no timestamp")
    return split[0]
