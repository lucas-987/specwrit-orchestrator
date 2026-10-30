"""Assembles what the peers and the store say about one project into its snapshot."""

from collections.abc import Sequence
from dataclasses import dataclass

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import (
    MilestoneSnapshot,
    Preconditions,
    PullRequest,
    PullRequestState,
    Snapshot,
)
from orchestrator.core.model.values import ProjectId, SessionId
from orchestrator.core.ports.codehost import CodeHost
from orchestrator.core.ports.engine import ContainerEngine, EngineUnavailable
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import Store
from orchestrator.core.ports.tracker import TrackedMilestone, Tracker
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
    """The tracker did not answer: no decision is made for the project."""

    def __init__(self, project: ProjectId, peer: str, reason: str) -> None:
        super().__init__(f"observation of {project} failed: {peer} did not answer: {reason}")
        self.project = project
        self.peer = peer


class Observer:
    """`observe` raises `ObservationFailed` when the tracker does not answer. A code host that
    does not answer is no failure of the observation: the snapshot says the code host is unknown
    and carries no pull request it could not read, so that `decide` publishes and finishes
    nothing. Neither is an engine that does not answer: it is the failed precondition
    `engine_unreachable`, with no container known, so that `decide` degrades the project and
    starts nothing."""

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
            tracked = await self._tracker.milestones(project.tracker_key)
        except PeerUnavailable as unavailable:
            raise ObservationFailed(
                config.project, unavailable.peer, unavailable.reason
            ) from unavailable
        milestones, code_host_known = await self._milestones(project, tracked)
        containers, preconditions = await self._engine_facts(project)
        return Snapshot(
            project=config.project,
            now=self._clock.now(),
            milestones=milestones,
            containers=containers,
            attempts=self._store.attempts(config.project),
            holds={hold.ticket: hold for hold in self._store.holds(config.project)},
            releases=self._store.releases(config.project),
            pause=self._store.pause(config.project),
            kill_switch=self._store.kill_switch(),
            preconditions=preconditions,
            code_host_known=code_host_known,
        )

    async def _milestones(
        self, project: ObservedProject, tracked: Sequence[TrackedMilestone]
    ) -> tuple[tuple[MilestoneSnapshot, ...], bool]:
        config = project.config
        observed = []
        code_host_known = True
        for milestone in tracked:
            # A `Milestone` value ("M1"): `render_text` derives `milestone_lower` from it.
            branch = render_text(config.branch_pattern, {"milestone": milestone.key})
            pull_requests: list[PullRequest] = []
            for repository in config.repositories:
                pull_request = PullRequest(repository=repository, state=PullRequestState.NONE)
                if code_host_known:
                    try:
                        pull_request = await self._code_host.pull_request(repository, branch)
                    except PeerUnavailable:
                        code_host_known = False
                pull_requests.append(pull_request)
            observed.append(
                MilestoneSnapshot(
                    key=milestone.key,
                    issue=milestone.issue,
                    tickets=milestone.tickets,
                    pull_requests=tuple(pull_requests),
                )
            )
        return tuple(observed), code_host_known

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
