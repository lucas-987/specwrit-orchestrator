"""The daemon adopts at start the sessions a stopped daemon left, before it says it is ready."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from orchestrator.core.model.attempts import AttemptRecord, AttemptState, Situation
from orchestrator.core.model.output import ParsedOutput
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey
from orchestrator.core.model.workflow import WorkflowState
from orchestrator.core.ports.engine import Container, ContainerRole, EngineUnavailable
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.reconcile.adoption import AdoptionFailed
from support.collecting import THREE_LINES
from support.daemon import (
    INTERVAL,
    FakeService,
    HeldEngine,
    LiveExits,
    Rig,
    a_rig,
    actions_of,
    events,
    json_log,
    until,
)
from support.fakes import FakeTracker, MoveMade, Stopped
from support.reconcile_once import ALPHA, READY_SINCE, a_ticket
from support.records import ALPHA_10, NOW, SESSION, SUBMIT, record

BETA = ProjectId("beta")
BEFORE_START = READY_SINCE - timedelta(days=1)
BACKOFF = timedelta(minutes=10)


@pytest.fixture(autouse=True)
def capture_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="orchestrator")


def worked_tracker() -> FakeTracker:
    """ALPHA-10, being worked since READY_SINCE, in the milestone M1 of ALPHA."""
    tracker = FakeTracker()
    tracker.add_issue(ALPHA_10, "In Progress", READY_SINCE)
    tracker.milestones_of = {
        "ALPHA": [
            TrackedMilestone(
                key=Milestone("M1"),
                issue=TicketKey("ALPHA-900"),
                tickets=(a_ticket("ALPHA-10", WorkflowState.BEING_WORKED, "In Progress"),),
            )
        ]
    }
    return tracker


def attempt(state: AttemptState, **changes: Any) -> AttemptRecord:
    """The first attempt of ALPHA-10, which started the state entry it is worked in."""
    return replace(
        record(1, state=state),
        request_state_entered_at=BEFORE_START,
        moved_state_entered_at=READY_SINCE,
        **changes,
    )


def given_attempt(rig: Rig, stored: AttemptRecord, project: ProjectId = ALPHA) -> None:
    with rig.store() as store:
        store.save_attempt(project, stored)


def stored(rig: Rig, project: ProjectId = ALPHA) -> tuple[AttemptRecord, ...]:
    with rig.store() as store:
        return store.attempts(project)


def runner_of(session: str = "ALPHA-10", project: ProjectId = ALPHA) -> Container:
    return Container(
        session=SessionId(session),
        attempt=Attempt(1),
        project=project,
        situation=Situation.START_TICKET,
        role=ContainerRole.RUNNER,
    )


@pytest.mark.scenario("M3-S01")
async def test_a_restart_adopts_the_running_session_instead_of_starting_it_again(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A restart adopts the running session instead of starting it again."""
    engine = HeldEngine(output=THREE_LINES)
    engine.leave(runner_of())
    rig = a_rig(tmp_path, minimal_toml, tracker=worked_tracker(), engine=engine)
    given_attempt(rig, attempt(AttemptState.RUNNING))
    directory = tmp_path / "state" / "sessions" / "ALPHA-10-a1"
    directory.mkdir(parents=True)
    (directory / "output.log").write_text("".join(f"{line}\n" for line in THREE_LINES[:2]))

    rig.run()
    await until(engine.follow_entered.is_set)
    await until(lambda: rig.decided() == 1)

    assert events(caplog, "session.adopted") == [
        {
            "level": "info",
            "event": "session.adopted",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "rebuilt": False,
        }
    ]
    assert (engine.started, [a.state for a in stored(rig)]) == ([], [AttemptState.RUNNING])
    engine.release.set()
    await until(lambda: stored(rig)[0].state is AttemptState.COLLECTING)
    await rig.stop()

    assert (directory / "output.log").read_text() == "".join(f"{line}\n" for line in THREE_LINES)
    assert (directory / "exit").read_text() == "0\n"
    assert (engine.started, engine.removed) == ([], [(SESSION, ContainerRole.RUNNER)])


@pytest.mark.scenario("M3-S23")
async def test_a_daemon_stopped_between_a_tickets_move_and_its_container_resumes_the_ticket(
    tmp_path: Path, minimal_toml: str
) -> None:
    """A daemon stopped between a ticket's move and its container resumes the ticket."""
    engine = HeldEngine()
    rig = a_rig(tmp_path, minimal_toml, tracker=worked_tracker(), engine=engine)
    given_attempt(rig, attempt(AttemptState.PREPARING))

    rig.run()
    await until(lambda: rig.decided() == 1)

    [first] = stored(rig)
    assert (first.state, first.outcome_reason) == (AttemptState.FAILED, "interrupted")
    [entry] = rig.journal()
    assert actions_of(entry.decision) == []
    with rig.store() as store:
        assert store.holds(ALPHA) == ()

    assert engine.started == []
    rig.clock.advance(BACKOFF)
    rig.daemon.request_reconcile("alpha")
    await until(lambda: len(engine.started) == 1)
    await rig.stop()

    [resumed] = engine.started
    assert (resumed.container.session, resumed.container.attempt, resumed.container.situation) == (
        SESSION,
        Attempt(2),
        Situation.RESUME_TICKET,
    )
    assert [(a.attempt.number, a.situation, a.state) for a in stored(rig)] == [
        (1, Situation.START_TICKET, AttemptState.FAILED),
        (2, Situation.RESUME_TICKET, AttemptState.RUNNING),
    ]


@pytest.mark.scenario("M3-S24")
async def test_a_daemon_stopped_after_a_session_ended_makes_the_sessions_moves_after_its_restart(
    tmp_path: Path, minimal_toml: str
) -> None:
    """A daemon stopped after a session ended makes the session's moves after its restart."""
    tracker = worked_tracker()
    engine = HeldEngine()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, engine=engine)
    given_attempt(
        rig,
        attempt(
            AttemptState.DELIVERED,
            pending_tracker_actions=(SUBMIT,),
            output=ParsedOutput(final_message="DONE: ALPHA-10 In Review"),
        ),
    )

    rig.run()
    await until(lambda: rig.decided() == 1)
    await until(lambda: stored(rig)[0].pending_tracker_actions == ())
    rig.clock.advance(INTERVAL)
    rig.daemon.request_reconcile("alpha")
    await until(lambda: rig.decided() == 2)
    await rig.stop()

    assert tracker.written == [MoveMade(ALPHA_10, SUBMIT.transition, sent=True)]
    assert tracker.status_of(ALPHA_10) == "In Review"
    assert engine.started == []


# --- the order of the start


@dataclass
class ReadyAfterAdoption(FakeService):
    """Notes whether the adoption of a session was logged when `READY=1` was sent."""

    adopted_when_ready: Callable[[], bool] = lambda: False
    was_adopted: list[bool] = field(default_factory=list)

    def ready(self) -> None:
        self.was_adopted.append(self.adopted_when_ready())
        super().ready()


async def test_ready_is_sent_after_the_adoption_not_before(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    engine = HeldEngine()
    engine.leave(runner_of())
    service = ReadyAfterAdoption(adopted_when_ready=lambda: bool(events(caplog, "session.adopted")))
    rig = a_rig(tmp_path, minimal_toml, tracker=worked_tracker(), engine=engine, service=service)
    given_attempt(rig, attempt(AttemptState.RUNNING))

    rig.run()
    await until(lambda: rig.decided() == 1)
    await rig.stop()

    assert service.was_adopted == [True]
    assert service.calls[0] == "READY=1"


async def test_a_runner_whose_store_was_lost_is_rebuilt_from_the_tracker_and_the_configuration(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = HeldEngine()
    engine.leave(runner_of(), image="agent-runner:7")
    engine.leave(replace(runner_of("ALPHA-12"), role=ContainerRole.SIDECAR))
    extra = """
[sessions]
stop_grace = "90s"

[projects.alpha.runner.profiles.work]
argv = ["run", "{ticket}"]
"""
    rig = a_rig(tmp_path, minimal_toml, tracker=worked_tracker(), engine=engine, extra=extra)

    rig.run()
    await until(engine.follow_entered.is_set)
    await rig.stop()

    [rebuilt] = stored(rig)
    assert (
        rebuilt.attempt,
        rebuilt.milestone,
        rebuilt.profile,
        rebuilt.image,
        rebuilt.argv,
        rebuilt.request_state_entered_at,
    ) == (Attempt(1), Milestone("M1"), "work", "agent-runner:7", ("run", "ALPHA-10"), READY_SINCE)
    assert engine.stopped == [
        Stopped(SessionId("ALPHA-12"), ContainerRole.SIDECAR, timedelta(seconds=90))
    ]
    assert [
        (config.sessions.stop_grace, project) for config, project, _, _ in rig.connects[:1]
    ] == [(timedelta(seconds=90), "alpha")]


async def test_a_dry_run_adopts_nothing_and_cleans_nothing(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    engine = HeldEngine()
    engine.leave(runner_of())
    engine.leave(runner_of("ALPHA-11"))
    engine.leave(replace(runner_of("ALPHA-12"), role=ContainerRole.SIDECAR))
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=worked_tracker(),
        engine=engine,
        extra="[orchestrator]\ndry_run = true\n",
    )
    given_attempt(rig, attempt(AttemptState.RUNNING))
    finished = record(1, session=SessionId("ALPHA-11"), ticket=TicketKey("ALPHA-11"))
    given_attempt(rig, replace(finished, state=AttemptState.FAILED, ended_at=NOW))

    rig.run()
    await until(lambda: rig.decided() == 1)
    await rig.stop()

    assert [(a.session, a.state) for a in stored(rig)] == [
        (SESSION, AttemptState.RUNNING),
        (SessionId("ALPHA-11"), AttemptState.FAILED),
    ]
    assert (engine.removed, engine.stopped, engine.started) == ([], [], [])
    assert events(caplog, "session.adopted", "session.leftover_removed") == []
    assert not engine.follow_entered.is_set()


BETA_TOML = """
[projects.beta]
tracker_key = "BETA"
repositories = ["beta"]
enabled = false

[projects.beta.runner.profiles.work]
image = "agent-runner"

[projects.beta.runner.situations]
start_ticket = "work"
resume_ticket = "work"
address_review = "work"
publish_milestone = "work"
"""


async def test_the_sessions_of_a_disabled_project_are_adopted_too(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    engine = HeldEngine()
    engine.leave(runner_of("BETA-1", BETA))
    rig = a_rig(tmp_path, minimal_toml, extra=BETA_TOML, engine=engine)
    running = record(
        1, session=SessionId("BETA-1"), ticket=TicketKey("BETA-1"), state=AttemptState.RUNNING
    )
    given_attempt(rig, running, BETA)

    rig.run()
    await until(engine.follow_entered.is_set)
    await rig.stop()

    assert events(caplog, "session.adopted") == [
        {
            "level": "info",
            "event": "session.adopted",
            "project": "beta",
            "session": "BETA-1",
            "attempt": "1",
            "rebuilt": False,
        }
    ]


async def test_an_engine_that_does_not_answer_at_start_fails_the_daemon_before_it_is_ready(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml, engine=LiveExits(unreachable=True))
    expected = str(EngineUnavailable("the fake engine does not answer"))

    rig.run()
    assert rig.task is not None
    with pytest.raises(AdoptionFailed) as caught:
        await rig.task

    assert str(caught.value) == f"adoption failed: {expected}"
    assert rig.service.calls == ["STOPPING=1"]
    assert rig.decided() == 0


async def test_every_event_of_the_adoption_validates_against_the_log_schema(
    tmp_path: Path, minimal_toml: str
) -> None:
    """The log schema is checked on every line the logger writes during the run (`json_log`);
    the assertion names the adoption events that were produced, not their fields, which the
    unit tests of the adopter assert."""
    engine = HeldEngine()
    engine.leave(runner_of())
    engine.leave(runner_of("ALPHA-99"))
    engine.leave(runner_of("ALPHA-11"))
    rig = a_rig(tmp_path, minimal_toml, tracker=worked_tracker(), engine=engine)
    finished = record(1, session=SessionId("ALPHA-11"), ticket=TicketKey("ALPHA-11"))
    given_attempt(rig, replace(finished, state=AttemptState.FAILED, ended_at=NOW))
    given_attempt(rig, attempt(AttemptState.STARTING), ALPHA)

    with json_log(rig.daemon.config) as lines:
        rig.run()
        await until(lambda: rig.decided() == 1)
        await rig.stop()

    adoption = {
        line["event"]
        for line in lines()
        if line["event"].startswith(("session.adopt", "session.leftover"))
    }
    assert adoption == {
        "session.adopted",
        "session.adoption_skipped",
        "session.leftover_removed",
    }
