"""`orchestrator run`: a project degrades while a peer is down and recovers on its own."""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.credentials import MissingCredential
from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import Severity, StartSession
from orchestrator.core.model.snapshot import PullRequest, PullRequestState
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.ports.engine import Container, ContainerRole
from orchestrator.core.ports.tracker import TrackedMilestone
from support.daemon import (
    INTERVAL,
    HeldEngine,
    Rig,
    a_rig,
    actions_of,
    events,
    until,
    with_max_duration,
)
from support.fakes import FakeCodeHost, FakeTracker
from support.fakes.tracker import CommentMade, MoveMade, workflow
from support.reconcile_once import ALPHA, READY_SINCE, a_ticket, with_ready_ticket
from support.records import ALPHA_10, publishing
from support.stream_lines import result

TIMES = READY_SINCE
BETA = ProjectId("beta")
BETA_TOML = """
[projects.beta]
tracker_key = "BETA"
repositories = ["beta"]

[projects.beta.runner.profiles.work]
image = "agent-runner"

[projects.beta.runner.situations]
start_ticket = "work"
resume_ticket = "work"
address_review = "work"
publish_milestone = "work"
"""
ALPHA_20 = TicketKey("ALPHA-20")
STATUSES_WITHOUT_READY = ("Backlog", "In Progress", "Blocked", "In Review", "Done")


@pytest.fixture(autouse=True)
def capture_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="orchestrator")


@dataclass
class Outage(FakeTracker):
    """A tracker that answers nothing while `down`, and never answers an observation while
    `hanging`."""

    down: bool = False
    hanging: bool = False
    hanging_checks: bool = False
    failing_checks: Exception | None = None
    checks: int = 0
    move_entered: asyncio.Event = field(default_factory=asyncio.Event)
    move_gate: asyncio.Event | None = None

    async def milestones(self, project_key: str) -> list[TrackedMilestone]:
        if self.hanging:
            await asyncio.Event().wait()
        if self.down:
            raise PeerUnavailable("jira", "timeout")
        return list(await super().milestones(project_key))

    async def move(self, ticket, transition):  # type: ignore[no-untyped-def]
        self.move_entered.set()
        if self.move_gate is not None:
            await self.move_gate.wait()
        return await super().move(ticket, transition)

    async def statuses(self, project_key: str) -> list[str]:
        self.checks += 1
        if self.hanging_checks:
            await asyncio.Event().wait()
        if self.failing_checks is not None:
            raise self.failing_checks
        if self.down:
            raise PeerUnavailable("jira", "timeout")
        return list(await super().statuses(project_key))


@dataclass
class CodeHostOutage(FakeCodeHost):
    down: bool = False

    async def pull_request(self, repository: str, branch: str) -> PullRequest:
        if self.down:
            raise PeerUnavailable("github", "network error")
        return await super().pull_request(repository, branch)


def outbox(rig: Rig) -> list[tuple[str, str, Severity, str]]:
    with rig.store() as store:
        return [(e.event, e.subject, e.severity, e.payload.message) for e in store.unsent()]


async def failed_reconciles(caplog: pytest.LogCaptureFixture, count: int) -> None:
    await until(lambda: len(events(caplog, "reconcile.failed")) == count)


def started(rig: Rig, index: int) -> list[StartSession]:
    return [a for a in rig.journal()[index].decision.actions if isinstance(a, StartSession)]


DEGRADED_BY_TRACKER = (
    "project.degraded",
    "alpha:tracker_unreachable",
    Severity.CRITICAL,
    "alpha is degraded (tracker_unreachable): observation of alpha failed: jira did not answer: "
    "timeout",
)
RECOVERED_FROM_TRACKER = (
    "project.recovered",
    "alpha:tracker_unreachable",
    Severity.INFO,
    "alpha recovered",
)


@pytest.mark.scenario("M3-S04")
async def test_a_tracker_outage_degrades_the_project_and_alerts_once(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A tracker outage degrades the project and alerts once."""
    tracker = Outage()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    tracker.down = True

    notified = []
    for failed in range(1, 6):
        rig.clock.advance(INTERVAL)
        await failed_reconciles(caplog, failed)
        notified.append(outbox(rig))

    assert notified == [[], [], [DEGRADED_BY_TRACKER]] + [[DEGRADED_BY_TRACKER]] * 2
    assert (rig.decided(ALPHA), rig.engine.calls) == (1, [])
    degraded = events(caplog, "project.degraded")
    assert degraded == [
        {
            "level": "warning",
            "event": "project.degraded",
            "project": "alpha",
            "reason": "tracker_unreachable",
        }
    ]

    with_ready_ticket(tracker)
    tracker.down = False
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 2)
    await until(lambda: len(outbox(rig)) == 2)

    assert outbox(rig) == [DEGRADED_BY_TRACKER, RECOVERED_FROM_TRACKER]
    assert (started(rig, 1), rig.engine.calls) == ([], [])
    assert events(caplog, "project.recovered") == [
        {
            "level": "info",
            "event": "project.recovered",
            "project": "alpha",
            "reason": "tracker_unreachable",
        }
    ]

    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 3)
    await rig.stop()

    assert [action.ticket for action in started(rig, 2)] == [ALPHA_10]
    assert len(rig.engine.started) == 1


@pytest.mark.scenario("M3-S22")
async def test_nothing_starts_before_the_tracker_mapping_is_validated(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Nothing starts before the tracker mapping is validated."""
    tracker = Outage(down=True)
    with_ready_ticket(tracker)
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await failed_reconciles(caplog, 1)

    assert rig.service.calls[:2] == ["READY=1", "STATUS=running"]
    assert outbox(rig) == [
        (
            "project.degraded",
            "alpha:tracker_unreachable",
            Severity.CRITICAL,
            "alpha is degraded (tracker_unreachable): jira did not answer: timeout",
        )
    ]
    assert (rig.decided(ALPHA), rig.engine.calls, tracker.read) == (0, [], [])

    tracker.down = False
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 1)

    assert tracker.read == ["ALPHA"]
    assert started(rig, 0) == []
    assert [event for event, *_ in outbox(rig)] == ["project.degraded", "project.recovered"]

    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 2)
    await rig.stop()

    assert [action.ticket for action in started(rig, 1)] == [ALPHA_10]
    assert tracker.read == ["ALPHA"]
    assert tracker.checks == 3


@pytest.mark.scenario("M3-S41")
async def test_a_mapping_the_tracker_refuses_keeps_the_project_degraded_and_logs_its_problems(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A refused tracker mapping degrades the project at startup."""
    tracker = Outage()
    tracker.projects["ALPHA"] = workflow(statuses=STATUSES_WITHOUT_READY)
    with_ready_ticket(tracker)
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await failed_reconciles(caplog, 2)
    rig.clock.advance(INTERVAL)
    await failed_reconciles(caplog, 3)

    problems = (
        'tracker.states.ready_to_pick: unknown reference: "Ready" does not exist in "ALPHA"; '
        'tracker.states.changes_to_address: unknown reference: "Changes Requested" does not exist '
        'in "ALPHA"'
    )
    assert (
        events(caplog, "reconcile.failed")
        == [{"level": "error", "event": "reconcile.failed", "project": "alpha", "error": problems}]
        * 3
    )
    assert outbox(rig) == [
        (
            "project.degraded",
            "alpha:mapping_invalid",
            Severity.CRITICAL,
            f"alpha is degraded (mapping_invalid): {problems}",
        )
    ]
    assert (rig.decided(ALPHA), rig.engine.calls) == (0, [])

    tracker.projects["ALPHA"] = workflow()
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 1)
    await until(lambda: len(outbox(rig)) == 2)
    assert outbox(rig)[1] == (
        "project.recovered",
        "alpha:mapping_invalid",
        Severity.INFO,
        "alpha recovered",
    )
    assert started(rig, 0) == []
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 2)
    await rig.stop()

    assert [action.ticket for action in started(rig, 1)] == [ALPHA_10]
    assert len(rig.engine.started) == 1


@pytest.mark.scenario("M3-S05")
async def test_a_code_host_outage_only_stops_publishing_and_finishing(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A code host outage only stops publishing and finishing."""
    tracker = Outage()
    tracker.add_issue(ALPHA_10, "In Review", TIMES)
    tracker.add_issue(ALPHA_20, "Ready", TIMES)
    tracker.milestones_of = {
        "ALPHA": [
            TrackedMilestone(
                key=Milestone("M3"),
                issue=TicketKey("ALPHA-903"),
                tickets=(a_ticket("ALPHA-10", WorkflowState.AWAITING_REVIEW, "In Review"),),
            ),
            TrackedMilestone(
                key=Milestone("M4"),
                issue=TicketKey("ALPHA-904"),
                tickets=(a_ticket("ALPHA-20", WorkflowState.READY_TO_PICK, "Ready"),),
            ),
        ]
    }
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, code_host=CodeHostOutage(down=True))
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    await rig.stop()

    [entry] = rig.journal()
    assert actions_of(entry.decision) == ["ticket.start", "milestone.started"]
    assert [(a.milestone, a.ticket) for a in started(rig, 0)] == [(Milestone("M4"), ALPHA_20)]
    assert tracker.written == [
        MoveMade(ALPHA_20, TransitionKey.START, sent=True),
        CommentMade(ALPHA_20, "Picked up"),
    ]
    assert outbox(rig)[0][:2] == ("milestone.started", "alpha:M4")


@pytest.mark.scenario("M3-S40")
async def test_code_host_outages_lasting_the_threshold_degrade_the_project(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A sustained code host outage degrades the project and recovery resumes starts."""
    tracker = Outage()
    code_host = CodeHostOutage(down=True)
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        code_host=code_host,
        extra="[health]\ndegraded_after = 3\n",
    )
    tracker.milestones_of = {
        "ALPHA": [TrackedMilestone(key=Milestone("M1"), issue=TicketKey("ALPHA-900"), tickets=())]
    }
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    notifications = [outbox(rig)]
    for _ in range(2, 6):
        rig.clock.advance(INTERVAL)
        await until(lambda: rig.decided(ALPHA) == len(notifications) + 1)
        notifications.append(outbox(rig))
    degraded = (
        "project.degraded",
        "alpha:codehost_unreachable",
        Severity.CRITICAL,
        "alpha is degraded (codehost_unreachable): the code host did not answer",
    )
    assert notifications == [[], [], [degraded], [degraded], [degraded]]
    with_ready_ticket(tracker)
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 6)
    assert started(rig, 5) == []
    assert rig.engine.calls == []
    code_host.down = False
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 7)
    await until(lambda: len(outbox(rig)) == 2)
    assert outbox(rig) == [
        degraded,
        ("project.recovered", "alpha:codehost_unreachable", Severity.INFO, "alpha recovered"),
    ]
    assert started(rig, 6) == []
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 8)
    await rig.stop()
    assert [action.ticket for action in started(rig, 7)] == [ALPHA_10]
    assert len(rig.engine.started) == 1


async def test_a_mapping_check_that_takes_longer_than_a_reconcile_degrades_the_project_at_once(
    tmp_path: Path,
    minimal_toml: str,
    caplog: pytest.LogCaptureFixture,
    advance_deadline: Callable[[], None],
) -> None:
    tracker = Outage(hanging_checks=True)
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        configure=with_max_duration(timedelta(seconds=50)),
    )
    rig.run()
    await until(lambda: tracker.checks == 1)
    advance_deadline()
    await until(lambda: len(outbox(rig)) == 1)
    await rig.stop()

    assert outbox(rig) == [
        (
            "project.degraded",
            "alpha:tracker_unreachable",
            Severity.CRITICAL,
            "alpha is degraded (tracker_unreachable): the check took 0:00:50",
        )
    ]


async def test_a_tracker_that_cannot_be_used_at_start_is_logged_and_checked_again_at_the_reconcile(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = Outage(failing_checks=MissingCredential(("JIRA_TOKEN",)))
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await failed_reconciles(caplog, 2)
    await rig.stop()

    message = "tracker credentials missing from the environment: JIRA_TOKEN"
    assert (
        events(caplog, "reconcile.failed")
        == [{"level": "error", "event": "reconcile.failed", "project": "alpha", "error": message}]
        * 2
    )
    assert (outbox(rig), rig.decided(ALPHA)) == ([], 0)


async def test_a_good_reconcile_between_failures_lets_the_project_degrade_again_and_alert_again(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = Outage()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, extra="[health]\ndegraded_after = 1\n")
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)

    tracker.down = True
    rig.clock.advance(INTERVAL)
    await failed_reconciles(caplog, 1)
    tracker.down = False
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 2)
    tracker.down = True
    rig.clock.advance(INTERVAL)
    await failed_reconciles(caplog, 2)
    await rig.stop()

    assert [(event, subject) for event, subject, *_ in outbox(rig)] == [
        ("project.degraded", "alpha:tracker_unreachable"),
        ("project.recovered", "alpha:tracker_unreachable"),
        ("project.degraded", "alpha:tracker_unreachable"),
    ]


async def test_failures_below_the_threshold_do_not_degrade_the_project(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = Outage()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)

    tracker.down = True
    for failed in (1, 2):
        rig.clock.advance(INTERVAL)
        await failed_reconciles(caplog, failed)
    tracker.down = False
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 2)
    tracker.down = True
    for failed in (3, 4):
        rig.clock.advance(INTERVAL)
        await failed_reconciles(caplog, failed)
    await rig.stop()

    assert outbox(rig) == []
    assert events(caplog, "project.degraded") == []


async def test_abandoned_reconciles_count_toward_the_threshold(
    tmp_path: Path,
    minimal_toml: str,
    caplog: pytest.LogCaptureFixture,
    advance_deadline: Callable[[], None],
) -> None:
    tracker = Outage(hanging=True)
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        extra="[health]\ndegraded_after = 2\n",
        configure=with_max_duration(timedelta(seconds=50)),
    )
    rig.run()
    await until(lambda: rig.service.calls.count("READY=1") == 1)
    advance_deadline()
    await until(lambda: len(events(caplog, "reconcile.abandoned")) == 1)
    assert outbox(rig) == []
    rig.clock.advance(INTERVAL)
    await until(lambda: len(events(caplog, "reconcile.started")) == 2)
    advance_deadline()
    await until(lambda: len(events(caplog, "reconcile.abandoned")) == 2)
    await rig.stop()

    assert outbox(rig) == [
        (
            "project.degraded",
            "alpha:reconcile_abandoned",
            Severity.CRITICAL,
            "alpha is degraded (reconcile_abandoned): abandoned while observing",
        )
    ]


async def test_the_session_of_a_project_degraded_by_the_tracker_is_followed_to_its_end(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = Outage()
    with_ready_ticket(tracker)
    engine = HeldEngine()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, engine=engine)
    rig.run()
    await until(engine.follow_entered.is_set)
    tracker.down = True
    for failed in (1, 2, 3):
        rig.clock.advance(INTERVAL)
        await failed_reconciles(caplog, failed)
    assert [event for event, *_ in outbox(rig)] == ["milestone.started", "project.degraded"]

    engine.release.set()
    await until(lambda: _attempt_states(rig) != [AttemptState.RUNNING])
    await rig.stop()

    assert _attempt_states(rig) == [AttemptState.COLLECTING]


async def test_the_session_of_a_project_degraded_by_the_code_host_is_still_collected(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = Outage()
    with_ready_ticket(tracker)
    engine = HeldEngine()
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        engine=engine,
        code_host=CodeHostOutage(down=True),
        extra="[health]\ndegraded_after = 1\n",
    )
    rig.run()
    await until(engine.follow_entered.is_set)
    await until(lambda: len(outbox(rig)) == 2)
    assert outbox(rig)[1][:2] == ("project.degraded", "alpha:codehost_unreachable")

    engine.release.set()
    await until(lambda: _attempt_states(rig) == [AttemptState.COLLECTING])
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 2)
    await until(lambda: _attempt_states(rig) != [AttemptState.COLLECTING])
    await rig.stop()

    assert _attempt_states(rig) == [AttemptState.AGENT_STOPPED]
    assert len(engine.started) == 1


def _attempt_states(rig: Rig) -> list[AttemptState]:
    with rig.store() as store:
        return [attempt.state for attempt in store.attempts(ALPHA)]


async def test_the_mapping_is_checked_once_for_the_project_against_its_own_workflow(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = Outage()
    tracker.projects["BETA"] = workflow(statuses=STATUSES_WITHOUT_READY)
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, extra=BETA_TOML)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 2)
    await rig.stop()

    assert tracker.read.count("ALPHA") == 1
    assert [(event, subject) for event, subject, *_ in outbox(rig)] == [
        ("project.degraded", "beta:mapping_invalid")
    ]
    assert rig.decided(BETA) == 0
    assert [project for _, project, _, _ in rig.connects[:2]] == ["alpha", "beta"]
    assert rig.connects[0][0] is rig.daemon.config
    assert rig.connects[0][2] is rig.shell.environ
    assert rig.connects[0][3] is rig.clock


async def test_a_mapping_found_invalid_at_a_reconcile_degrades_the_project_at_the_threshold(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = Outage(failing_checks=MissingCredential(("JIRA_TOKEN",)))
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, extra="[health]\ndegraded_after = 1\n")
    rig.run()
    await failed_reconciles(caplog, 2)
    tracker.failing_checks = None
    tracker.projects["ALPHA"] = workflow(statuses=STATUSES_WITHOUT_READY)
    rig.clock.advance(INTERVAL)
    await failed_reconciles(caplog, 3)
    await rig.stop()

    problems = (
        'tracker.states.ready_to_pick: unknown reference: "Ready" does not exist in "ALPHA"; '
        'tracker.states.changes_to_address: unknown reference: "Changes Requested" does not exist '
        'in "ALPHA"'
    )
    assert outbox(rig) == [
        (
            "project.degraded",
            "alpha:mapping_invalid",
            Severity.CRITICAL,
            f"alpha is degraded (mapping_invalid): {problems}",
        )
    ]
    assert events(caplog, "reconcile.failed")[2] == {
        "level": "error",
        "event": "reconcile.failed",
        "project": "alpha",
        "error": problems,
    }


async def test_a_reconcile_abandoned_while_acting_counts_as_a_failed_reconcile(
    tmp_path: Path,
    minimal_toml: str,
    caplog: pytest.LogCaptureFixture,
    advance_deadline: Callable[[], None],
) -> None:
    tracker = Outage(move_gate=asyncio.Event())
    with_ready_ticket(tracker)
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        extra="[health]\ndegraded_after = 1\n",
        configure=with_max_duration(timedelta(seconds=50)),
    )
    rig.run()
    await until(tracker.move_entered.is_set)
    advance_deadline()
    assert tracker.move_gate is not None
    tracker.move_gate.set()
    await until(lambda: len(events(caplog, "reconcile.abandoned")) == 1)
    await rig.stop()

    assert outbox(rig)[-1] == (
        "project.degraded",
        "alpha:reconcile_abandoned",
        Severity.CRITICAL,
        "alpha is degraded (reconcile_abandoned): abandoned while acting",
    )


@pytest.mark.scenario("M3-S42")
@pytest.mark.parametrize("unavailable", ["mapping", "code_host"])
async def test_publishing_result_waits_for_dependencies_and_is_applied_after_recovery(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture, unavailable: str
) -> None:
    """A publishing result waits for its dependencies."""
    tracker = Outage()
    if unavailable == "mapping":
        tracker.projects["ALPHA"] = workflow(statuses=STATUSES_WITHOUT_READY)
    issue = TicketKey("ALPHA-900")
    tracker.add_issue(issue, "In Progress", READY_SINCE)
    tracker.milestones_of = {
        "ALPHA": [TrackedMilestone(key=Milestone("M1"), issue=issue, tickets=())]
    }
    host = CodeHostOutage(down=unavailable == "code_host")
    host.put(
        "milestone-m1",
        PullRequest(
            repository="alpha", state=PullRequestState.OPEN, url="https://example.com/alpha/pull/1"
        ),
    )
    engine = HeldEngine(output=[result(result="DONE: 1 pull requests")])
    attempt = publishing()
    engine.leave(
        Container(
            session=attempt.session,
            attempt=Attempt(1),
            project=ALPHA,
            situation=Situation.PUBLISH_MILESTONE,
            role=ContainerRole.RUNNER,
        )
    )
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        engine=engine,
        code_host=host,
        extra=(
            '[projects.alpha.runner.profiles.publish]\nimage = "agent-runner"\n'
            'output_format = "claude-stream-json"\n'
        ),
    )
    with rig.store() as store:
        store.save_attempt(ALPHA, attempt)
    rig.run()
    await until(engine.follow_entered.is_set)
    if unavailable == "mapping":
        await failed_reconciles(caplog, 2)
    else:
        await until(lambda: rig.decided(ALPHA) == 1)
    engine.release.set()
    await until(lambda: _attempt_states(rig) == [AttemptState.COLLECTING])
    rig.clock.advance(INTERVAL)
    if unavailable == "mapping":
        await failed_reconciles(caplog, 3)
    else:
        await until(lambda: rig.decided(ALPHA) == 2)
    assert _attempt_states(rig) == [AttemptState.COLLECTING]
    assert tracker.written == []
    with rig.store() as store:
        [saved] = store.attempts(ALPHA)
        assert saved.exit_code == 0
        assert saved.output is not None
        assert saved.output.final_message == "DONE: 1 pull requests"
    tracker.projects["ALPHA"] = workflow()
    host.down = False
    rig.clock.advance(INTERVAL)
    await until(lambda: _attempt_states(rig) == [AttemptState.DELIVERED])
    await until(lambda: len(tracker.written) == 1)
    await rig.stop()
    assert tracker.written == [
        CommentMade(issue, "Pull requests of M1:\n- alpha: https://example.com/alpha/pull/1")
    ]
    assert engine.started == []
