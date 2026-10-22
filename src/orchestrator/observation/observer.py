"""Assembles what the peers and the store say about one project into its snapshot."""

from dataclasses import dataclass

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import MilestoneSnapshot, Preconditions, PullRequest, Snapshot
from orchestrator.core.model.values import ProjectId, SessionId
from orchestrator.core.ports.codehost import CodeHost
from orchestrator.core.ports.engine import ContainerEngine, EngineUnavailable
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import Store
from orchestrator.core.ports.tracker import Tracker
from orchestrator.core.session.profiles import render_text

ENGINE_UNREACHABLE = "engine_unreachable"


@dataclass(frozen=True, kw_only=True)
class ObservedProject:
    """`tracker_key` is the project's key in the tracker, `required_containers` the names of
    the containers that must be running before anything starts."""

    config: ProjectConfig
    tracker_key: str
    required_containers: tuple[str, ...] = ()


class ObservationFailed(Exception):
    """A peer needed for the snapshot did not answer: no decision is made for the project."""

    def __init__(self, project: ProjectId, peer: str, reason: str) -> None:
        super().__init__(f"observation of {project} failed: {peer} did not answer: {reason}")
        self.project = project
        self.peer = peer
        self.reason = reason


class Observer:
    """`observe` raises `ObservationFailed` when the tracker or the code host does not answer.
    An engine that does not answer is no failure of the observation: it is the failed
    precondition `engine_unreachable`, with no container known, so that `decide` degrades the
    project and starts nothing."""

    def __init__(
        self,
        *,
        tracker: Tracker,
        code_host: CodeHost,
        engine: ContainerEngine,
        store: Store,
        clock: Clock,
    ) -> None:
        self._tracker = tracker
        self._code_host = code_host
        self._engine = engine
        self._store = store
        self._clock = clock

    async def observe(self, project: ObservedProject) -> Snapshot:
        config = project.config
        try:
            milestones = await self._milestones(project)
        except PeerUnavailable as unavailable:
            raise ObservationFailed(
                config.project, unavailable.peer, unavailable.reason
            ) from unavailable
        containers, preconditions = await self._engine_facts(project)
        return Snapshot(
            project=config.project,
            now=self._clock.now(),
            milestones=milestones,
            containers=containers,
            attempts=self._store.attempts(config.project),
            holds={hold.ticket: hold for hold in self._store.holds(config.project)},
            pause=self._store.pause(config.project),
            kill_switch=self._store.kill_switch(),
            preconditions=preconditions,
        )

    async def _milestones(self, project: ObservedProject) -> tuple[MilestoneSnapshot, ...]:
        config = project.config
        observed = []
        for tracked in await self._tracker.milestones(project.tracker_key):
            # `tracked.key` is a `Milestone` value ("M1"): `render_text` derives `milestone_lower`.
            branch = render_text(config.branch_pattern, {"milestone": tracked.key})
            pull_requests: list[PullRequest] = []
            for repository in config.repositories:
                pull_requests.append(await self._code_host.pull_request(repository, branch))
            observed.append(
                MilestoneSnapshot(
                    key=tracked.key,
                    issue=tracked.issue,
                    tickets=tracked.tickets,
                    pull_requests=tuple(pull_requests),
                )
            )
        return tuple(observed)

    async def _engine_facts(
        self, project: ObservedProject
    ) -> tuple[frozenset[SessionId], Preconditions]:
        names = project.required_containers
        try:
            present = await self._engine.containers()
            running = await self._engine.running(names)
        except EngineUnavailable:
            return frozenset(), Preconditions(failures=(ENGINE_UNREACHABLE,))
        sessions = frozenset(
            container.session
            for container in present
            if container.project == project.config.project
        )
        return sessions, Preconditions(failures=tuple(n for n in names if n not in running))
