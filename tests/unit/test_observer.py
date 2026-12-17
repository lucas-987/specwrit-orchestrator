from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import Notify, Severity
from orchestrator.core.model.snapshot import (
    Hold,
    HoldReason,
    MilestoneSnapshot,
    Pause,
    PauseCause,
    Preconditions,
    PullRequest,
    PullRequestState,
    Ticket,
)
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey
from orchestrator.core.model.workflow import WorkflowState
from orchestrator.core.ports.engine import (
    Container,
    ContainerRole,
    ContainerSpec,
    EngineUnavailable,
)
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.core.rules.decide import decide
from orchestrator.observation.observer import ObservationFailed, ObservedProject, Observer
from support.configs import a_project_config
from support.fakes import FakeClock, FakeCodeHost, FakeEngine, FakeStore, FakeTracker
from support.records import ALPHA, BETA, record

ENTERED = datetime(2026, 10, 14, 9, 0, tzinfo=UTC)
M1 = Milestone("M1")
M2 = Milestone("M2")
TEN = TicketKey("ALPHA-10")
TWENTY = TicketKey("ALPHA-20")


def ticket(key: TicketKey, state: WorkflowState = WorkflowState.READY_TO_PICK) -> Ticket:
    return Ticket(
        key=key,
        state=state,
        status="Ready",
        dependencies=(),
        rank="0|a",
        state_entered_at=ENTERED,
    )


def tracked(key: Milestone, issue: str, *tickets: Ticket) -> TrackedMilestone:
    return TrackedMilestone(key=key, issue=TicketKey(issue), tickets=tickets)


def pull(repository: str, state: PullRequestState, url: str | None = None) -> PullRequest:
    return PullRequest(repository=repository, state=state, url=url)


@dataclass
class RecordingCodeHost(FakeCodeHost):
    asked: list[tuple[str, str]] = field(default_factory=list)

    async def pull_request(self, repository: str, branch: str) -> PullRequest:
        self.asked.append((repository, branch))
        return await super().pull_request(repository, branch)


class DownTracker(FakeTracker):
    async def milestones(self, project_key: str) -> list[TrackedMilestone]:
        raise PeerUnavailable("jira", "timeout")


class BrokenTracker(FakeTracker):
    async def milestones(self, project_key: str) -> list[TrackedMilestone]:
        raise RuntimeError("unexpected tracker bug")


class DownCodeHost(FakeCodeHost):
    async def pull_request(self, repository: str, branch: str) -> PullRequest:
        raise PeerUnavailable("github", "network error")


@dataclass
class FailingOnceCodeHost(FakeCodeHost):
    """Answers `known` for the calls before the `fail_on`-th, then fails; counts the calls."""

    fail_on: int = 0
    known: dict[tuple[str, str], PullRequest] = field(default_factory=dict)
    asked: list[tuple[str, str]] = field(default_factory=list)

    async def pull_request(self, repository: str, branch: str) -> PullRequest:
        if len(self.asked) == self.fail_on:
            self.asked.append((repository, branch))
            raise PeerUnavailable("github", "network error")
        self.asked.append((repository, branch))
        return self.known[(repository, branch)]


class RunningDownEngine(FakeEngine):
    async def running(self, names: Sequence[str]) -> frozenset[str]:
        raise EngineUnavailable("the running check does not answer")


def project(
    *, repositories: tuple[str, ...] = ("alpha",), required: tuple[str, ...] = (), **changes: str
) -> ObservedProject:
    return ObservedProject(
        config=a_project_config(repositories=repositories, **changes),
        tracker_key="ALPHA",
        required_containers=required,
    )


def observer(
    *,
    tracker: FakeTracker | None = None,
    code_host: FakeCodeHost | None = None,
    engine: FakeEngine | None = None,
    store: FakeStore | None = None,
    clock: FakeClock | None = None,
) -> Observer:
    return Observer(
        tracker=tracker or FakeTracker(),
        code_host=code_host or FakeCodeHost(),
        engine=engine or FakeEngine(),
        store=store or FakeStore(),
        clock=clock or FakeClock(),
    )


def a_container(session: str, project_id: ProjectId = ALPHA) -> Container:
    return Container(
        session=SessionId(session),
        attempt=Attempt(1),
        project=project_id,
        situation=Situation.START_TICKET,
        role=ContainerRole.RUNNER,
    )


async def start(engine: FakeEngine, *containers: Container) -> None:
    for container in containers:
        await engine.start(
            ContainerSpec(container=container, image="agent-runner", argv=("claude",))
        )


async def test_the_snapshot_holds_the_active_milestones_with_their_tickets_and_pull_requests() -> (
    None
):
    tracker = FakeTracker(
        milestones_of={
            "ALPHA": [tracked(M1, "ALPHA-1", ticket(TEN)), tracked(M2, "ALPHA-2", ticket(TWENTY))]
        }
    )
    code_host = FakeCodeHost()
    code_host.put("milestone-m1", pull("alpha", PullRequestState.OPEN, "https://host/alpha/1"))
    code_host.put("milestone-m2", pull("alpha", PullRequestState.MERGED, "https://host/alpha/2"))

    snapshot = await observer(tracker=tracker, code_host=code_host).observe(
        project(branch_pattern="milestone-{milestone_lower}")
    )

    assert snapshot.milestones == (
        MilestoneSnapshot(
            key=M1,
            issue=TicketKey("ALPHA-1"),
            tickets=(ticket(TEN),),
            pull_requests=(pull("alpha", PullRequestState.OPEN, "https://host/alpha/1"),),
        ),
        MilestoneSnapshot(
            key=M2,
            issue=TicketKey("ALPHA-2"),
            tickets=(ticket(TWENTY),),
            pull_requests=(pull("alpha", PullRequestState.MERGED, "https://host/alpha/2"),),
        ),
    )


async def test_one_pull_request_is_read_per_milestone_and_required_repository() -> None:
    tracker = FakeTracker(milestones_of={"ALPHA": [tracked(M1, "ALPHA-1"), tracked(M2, "ALPHA-2")]})
    code_host = RecordingCodeHost()

    snapshot = await observer(tracker=tracker, code_host=code_host).observe(
        project(repositories=("alpha", "alpha-spec"), branch_pattern="milestone-{milestone_lower}")
    )

    assert code_host.asked == [
        ("alpha", "milestone-m1"),
        ("alpha-spec", "milestone-m1"),
        ("alpha", "milestone-m2"),
        ("alpha-spec", "milestone-m2"),
    ]
    assert [m.pull_requests for m in snapshot.milestones] == [
        (pull("alpha", PullRequestState.NONE), pull("alpha-spec", PullRequestState.NONE)),
        (pull("alpha", PullRequestState.NONE), pull("alpha-spec", PullRequestState.NONE)),
    ]


async def test_the_branch_is_rendered_from_the_branch_pattern_of_the_project() -> None:
    tracker = FakeTracker(milestones_of={"ALPHA": [tracked(M1, "ALPHA-1"), tracked(M2, "ALPHA-2")]})
    code_host = RecordingCodeHost()
    code_host.put("release/m2-x", pull("alpha", PullRequestState.OPEN, "https://host/alpha/9"))

    snapshot = await observer(tracker=tracker, code_host=code_host).observe(
        project(branch_pattern="release/{milestone_lower}-x")
    )

    assert code_host.asked == [("alpha", "release/m1-x"), ("alpha", "release/m2-x")]
    assert [m.pull_requests for m in snapshot.milestones] == [
        (pull("alpha", PullRequestState.NONE),),
        (pull("alpha", PullRequestState.OPEN, "https://host/alpha/9"),),
    ]


async def test_a_project_without_active_milestone_reads_no_pull_request() -> None:
    code_host = RecordingCodeHost()

    snapshot = await observer(code_host=code_host).observe(project())

    assert (snapshot.milestones, code_host.asked) == ((), [])


async def test_the_milestones_are_those_of_the_tracker_project_of_the_project() -> None:
    tracker = FakeTracker(
        milestones_of={"ALPHA": [tracked(M1, "ALPHA-1")], "BETA": [tracked(M2, "BETA-2")]}
    )

    snapshot = await observer(tracker=tracker).observe(project())

    assert [m.key for m in snapshot.milestones] == [M1]


async def test_no_precondition_configured_gives_no_failure() -> None:
    snapshot = await observer().observe(project())

    assert snapshot.preconditions == Preconditions(failures=())


async def test_required_containers_that_run_give_no_failure() -> None:
    engine = FakeEngine(running_names={"egress-proxy", "dns"})

    snapshot = await observer(engine=engine).observe(project(required=("egress-proxy", "dns")))

    assert snapshot.preconditions == Preconditions(failures=())


async def test_a_required_container_that_is_down_is_a_failure_named_after_it() -> None:
    engine = FakeEngine(running_names={"dns"})

    snapshot = await observer(engine=engine).observe(project(required=("egress-proxy", "dns")))

    assert snapshot.preconditions == Preconditions(failures=("egress-proxy",))


async def test_two_required_containers_down_give_two_failures_both_named() -> None:
    snapshot = await observer().observe(project(required=("egress-proxy", "dns")))

    assert snapshot.preconditions == Preconditions(failures=("egress-proxy", "dns"))


async def test_an_engine_that_does_not_answer_is_the_failure_engine_unreachable_alone() -> None:
    engine = FakeEngine(unreachable=True)

    snapshot = await observer(engine=engine).observe(project(required=("egress-proxy", "dns")))

    assert snapshot.preconditions == Preconditions(failures=("engine_unreachable",))
    assert snapshot.containers == frozenset()


async def test_a_failing_running_check_alone_is_engine_unreachable_with_no_container() -> None:
    engine = RunningDownEngine()
    await start(engine, a_container("ALPHA-10"))

    snapshot = await observer(engine=engine).observe(project(required=("egress-proxy",)))

    assert snapshot.preconditions == Preconditions(failures=("engine_unreachable",))
    assert snapshot.containers == frozenset()


async def test_the_containers_are_the_sessions_of_the_project_that_have_one() -> None:
    engine = FakeEngine()
    await start(
        engine, a_container("ALPHA-10"), a_container("ALPHA-20"), a_container("BETA-5", BETA)
    )

    snapshot = await observer(engine=engine).observe(project())

    assert snapshot.containers == frozenset({SessionId("ALPHA-10"), SessionId("ALPHA-20")})


async def test_a_session_with_a_runner_and_a_sidecar_counts_once() -> None:
    engine = FakeEngine()
    sidecar = a_container("ALPHA-10")
    await start(
        engine,
        a_container("ALPHA-10"),
        Container(
            session=sidecar.session,
            attempt=sidecar.attempt,
            project=sidecar.project,
            situation=sidecar.situation,
            role=ContainerRole.SIDECAR,
        ),
    )

    snapshot = await observer(engine=engine).observe(project())

    assert snapshot.containers == frozenset({SessionId("ALPHA-10")})


async def test_the_store_facts_of_the_project_are_copied_into_the_snapshot() -> None:
    store = FakeStore()
    attempts = (
        record(state=AttemptState.FAILED),
        record(session=SessionId("ALPHA-20"), ticket=TWENTY),
    )
    hold = Hold(
        ticket=TEN, reason=HoldReason.TIMED_OUT, held_at=ENTERED, held_state_entered_at=ENTERED
    )
    other_hold = Hold(
        ticket=TWENTY, reason=HoldReason.ORPHAN, held_at=ENTERED, held_state_entered_at=ENTERED
    )
    pause = Pause(cause=PauseCause.MANUAL, since=ENTERED, reason="deploy freeze")
    for attempt in attempts:
        store.save_attempt(ALPHA, attempt)
    store.put_hold(ALPHA, hold)
    store.put_hold(ALPHA, other_hold)
    store.set_pause(ALPHA, pause)
    store.set_kill_switch(True)

    snapshot = await observer(store=store).observe(project())

    assert snapshot.project == ALPHA
    assert snapshot.attempts == attempts
    assert dict(snapshot.holds) == {TEN: hold, TWENTY: other_hold}
    assert snapshot.pause == pause
    assert snapshot.kill_switch is True


async def test_the_facts_of_another_project_are_left_out() -> None:
    store = FakeStore()
    store.save_attempt(BETA, record(session=SessionId("BETA-5"), ticket=TicketKey("BETA-5")))
    store.put_hold(
        BETA,
        Hold(
            ticket=TicketKey("BETA-5"),
            reason=HoldReason.ORPHAN,
            held_at=ENTERED,
            held_state_entered_at=ENTERED,
        ),
    )
    store.set_pause(BETA, Pause(cause=PauseCause.MANUAL, since=ENTERED))

    snapshot = await observer(store=store).observe(project())

    assert (snapshot.attempts, dict(snapshot.holds), snapshot.pause, snapshot.kill_switch) == (
        (),
        {},
        None,
        False,
    )


async def test_the_releases_of_the_project_are_copied_into_the_snapshot() -> None:
    store = FakeStore()
    store.put_release(ALPHA, TEN, ENTERED)
    store.put_release(BETA, TicketKey("BETA-5"), ENTERED)

    snapshot = await observer(store=store).observe(project())

    assert dict(snapshot.releases) == {TEN: ENTERED}


async def test_the_time_of_the_snapshot_is_the_clock_s() -> None:
    clock = FakeClock(current=datetime(2026, 11, 2, 8, 30, tzinfo=UTC))

    snapshot = await observer(clock=clock).observe(project())

    assert snapshot.now == datetime(2026, 11, 2, 8, 30, tzinfo=UTC)


async def test_a_tracker_that_does_not_answer_fails_the_observation_naming_it() -> None:
    with pytest.raises(ObservationFailed) as failure:
        await observer(tracker=DownTracker()).observe(project())

    assert str(failure.value) == "observation of alpha failed: jira did not answer: timeout"
    assert (failure.value.project, failure.value.peer) == (ALPHA, "jira")


async def test_a_code_host_that_does_not_answer_leaves_the_snapshot_with_an_unknown_code_host() -> (
    None
):
    tracker = FakeTracker(milestones_of={"ALPHA": [tracked(M1, "ALPHA-1", ticket(TEN))]})

    snapshot = await observer(tracker=tracker, code_host=DownCodeHost()).observe(project())

    assert snapshot.code_host_known is False
    assert snapshot.milestones == (
        MilestoneSnapshot(
            key=M1,
            issue=TicketKey("ALPHA-1"),
            tickets=(ticket(TEN),),
            pull_requests=(pull("alpha", PullRequestState.NONE),),
        ),
    )


async def test_a_code_host_that_answers_leaves_the_code_host_known() -> None:
    tracker = FakeTracker(milestones_of={"ALPHA": [tracked(M1, "ALPHA-1")]})

    snapshot = await observer(tracker=tracker).observe(project())

    assert snapshot.code_host_known is True


async def test_a_code_host_that_fails_is_asked_no_more_in_the_observation() -> None:
    tracker = FakeTracker(milestones_of={"ALPHA": [tracked(M1, "ALPHA-1"), tracked(M2, "ALPHA-2")]})
    code_host = FailingOnceCodeHost()

    snapshot = await observer(tracker=tracker, code_host=code_host).observe(
        project(repositories=("alpha", "alpha-spec"))
    )

    assert code_host.asked == [("alpha", "milestone-m1")]
    assert [m.pull_requests for m in snapshot.milestones] == [
        (pull("alpha", PullRequestState.NONE), pull("alpha-spec", PullRequestState.NONE)),
        (pull("alpha", PullRequestState.NONE), pull("alpha-spec", PullRequestState.NONE)),
    ]


async def test_the_pull_requests_answered_before_the_failure_are_kept() -> None:
    tracker = FakeTracker(milestones_of={"ALPHA": [tracked(M1, "ALPHA-1")]})
    code_host = FailingOnceCodeHost(
        fail_on=1, known={("alpha", "milestone-m1"): pull("alpha", PullRequestState.OPEN, "u")}
    )

    snapshot = await observer(tracker=tracker, code_host=code_host).observe(
        project(repositories=("alpha", "alpha-spec"))
    )

    assert snapshot.milestones[0].pull_requests == (
        pull("alpha", PullRequestState.OPEN, "u"),
        pull("alpha-spec", PullRequestState.NONE),
    )


async def test_a_tracker_failure_is_raised_even_when_the_engine_does_not_answer() -> None:
    with pytest.raises(ObservationFailed) as failure:
        await observer(tracker=DownTracker(), engine=FakeEngine(unreachable=True)).observe(
            project()
        )

    assert str(failure.value) == "observation of alpha failed: jira did not answer: timeout"


async def test_an_adapter_error_other_than_a_lost_peer_propagates_unchanged() -> None:
    with pytest.raises(RuntimeError, match=r"^unexpected tracker bug$"):
        await observer(tracker=BrokenTracker()).observe(project())


@pytest.mark.scenario("M2-S04")
async def test_a_missing_required_container_prevents_any_start() -> None:
    """A missing required container prevents any start."""
    tracker = FakeTracker(milestones_of={"ALPHA": [tracked(M1, "ALPHA-1", ticket(TEN))]})
    config = project(required=("egress-proxy",))

    snapshot = await observer(tracker=tracker).observe(config)
    decision = decide(snapshot, config.config)

    assert snapshot.preconditions.failures == ("egress-proxy",)
    assert decision.actions == (
        Notify(
            rule="project.degraded",
            reason="precondition failed: egress-proxy",
            event="project.degraded",
            severity=Severity.CRITICAL,
            subject="alpha:egress-proxy",
            one_time=False,
        ),
    )


@pytest.mark.scenario("M2-S06")
async def test_an_unreachable_engine_degrades_every_project_and_starts_nothing() -> None:
    """An unreachable engine degrades every project and starts nothing."""
    tracker = FakeTracker(milestones_of={"ALPHA": [tracked(M1, "ALPHA-1", ticket(TEN))]})
    engine = FakeEngine(unreachable=True)
    config = project(required=("egress-proxy",))

    snapshot = await observer(tracker=tracker, engine=engine).observe(config)
    decision = decide(snapshot, config.config)

    assert decision.actions == (
        Notify(
            rule="project.degraded",
            reason="precondition failed: engine_unreachable",
            event="project.degraded",
            severity=Severity.CRITICAL,
            subject="alpha:engine_unreachable",
            one_time=False,
        ),
    )
