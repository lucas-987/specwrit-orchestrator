"""Adopting at start the containers and the attempts a stopped daemon left."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.core.model.attempts import (
    TRANSITION_ACCEPTED_PENDING,
    TRANSITION_CONFIRMATION_PENDING,
    AttemptState,
    PublishingAttempt,
    Situation,
    TicketAttempt,
)
from orchestrator.core.model.decision import RecordOutcome, StartSession
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import Snapshot
from orchestrator.core.model.tracker_actions import MoveTicket
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.ports.engine import (
    Container,
    ContainerRole,
    EngineUnavailable,
)
from orchestrator.core.ports.store import AttemptTransition
from orchestrator.core.ports.tracker import TrackedMilestone, Tracker
from orchestrator.core.rules.decide import decide
from orchestrator.execution.adoption import Adopter
from orchestrator.execution.confirmation import confirm_transitions
from orchestrator.execution.followers import SessionFollowers
from orchestrator.parsers import ParserSettings
from orchestrator.sessions.collector import SessionCollector
from orchestrator.sessions.files import SessionFiles
from support.collecting import GRACE, NO_REDACTION, PLAIN, THREE_LINES
from support.configs import a_project_config, with_situation
from support.daemon import events
from support.fakes import FakeClock, FakeEngine, FakeStore, FakeTracker, Stopped
from support.reconcile_once import READY_SINCE, a_ticket
from support.records import ALPHA, ALPHA_10, NOW, SESSION, SUBMIT, record
from support.snapshots import given

LATER = NOW + timedelta(minutes=5)
PUBLISH = SessionId("alpha-m3-publish")
CONFIG = with_situation(
    with_situation(
        a_project_config(),
        Situation.START_TICKET,
        profile="implement",
        argv=(
            "/implement-ticket",
            "{ticket}",
            "{milestone}",
            "{milestone_lower}",
            "{project}-{session}-{attempt}",
        ),
    ),
    Situation.PUBLISH_MILESTONE,
    profile="publish",
    argv=("/publish", "{milestone}"),
)
RESUME_AND_REVIEW = with_situation(
    with_situation(
        CONFIG, Situation.RESUME_TICKET, profile="resume", argv=("/resume-ticket", "{ticket}")
    ),
    Situation.ADDRESS_REVIEW,
    profile="review",
    argv=("/address-review", "{ticket}", "{milestone}"),
)


@dataclass
class HeldEngine(FakeEngine):
    """The runner's output never ends until `release` is set."""

    release: asyncio.Event = field(default_factory=asyncio.Event)

    async def follow(
        self,
        session: SessionId,
        role: ContainerRole,
        on_line: Callable[[str], None],
        since: datetime | None = None,
    ) -> None:
        await self.release.wait()
        await super().follow(session, role, on_line, since)


@dataclass
class RemovalFails(FakeEngine):
    async def remove(self, session: SessionId, role: ContainerRole) -> None:
        raise EngineUnavailable("the engine went away")


@dataclass
class StopFails(FakeEngine):
    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None:
        raise EngineUnavailable("the engine went away")


@dataclass
class CountingTracker(FakeTracker):
    asked: int = 0

    async def milestones(self, project_key: str) -> list[TrackedMilestone]:
        self.asked += 1
        return list(await super().milestones(project_key))


@dataclass
class DownTracker(FakeTracker):
    async def milestones(self, project_key: str) -> list[TrackedMilestone]:
        raise PeerUnavailable("jira", "timeout")


@dataclass
class Rig:
    adopter: Adopter
    engine: FakeEngine
    store: FakeStore
    clock: FakeClock
    followers: SessionFollowers
    tracker: FakeTracker
    state_dir: Path

    def output(self, session: str = "ALPHA-10", attempt: int = 1) -> str:
        return (self.state_dir / "sessions" / f"{session}-a{attempt}" / "output.log").read_text()


def tracking(ticket: str = "ALPHA-10") -> dict[str, list[TrackedMilestone]]:
    return {
        "ALPHA": [
            TrackedMilestone(
                key=Milestone("M2"),
                issue=TicketKey("ALPHA-900"),
                tickets=(a_ticket(ticket, WorkflowState.BEING_WORKED, "In Progress"),),
            )
        ]
    }


def a_rig(
    tmp_path: Path,
    engine: FakeEngine | None = None,
    tracker: FakeTracker | None = None,
    config: ProjectConfig = CONFIG,
) -> Rig:
    engine = engine or FakeEngine(output=THREE_LINES)
    tracker = tracker or FakeTracker(milestones_of=tracking())
    store = FakeStore()
    clock = FakeClock(LATER)
    followers = SessionFollowers(
        SessionCollector(
            engine,
            store,
            clock,
            SessionFiles(tmp_path, NO_REDACTION),
            stop_grace=GRACE,
            profiles=PLAIN,
            parser_settings=ParserSettings(),
        )
    )

    def connect() -> AbstractAsyncContextManager[Tracker]:
        return nullcontext(tracker)

    adopter = Adopter(
        project=ALPHA,
        config=config,
        tracker_key="ALPHA",
        tracker=connect,
        engine=engine,
        store=store,
        clock=clock,
        followers=followers,
        stop_grace=GRACE,
    )
    return Rig(adopter, engine, store, clock, followers, tracker, tmp_path)


def container(
    session: SessionId = SESSION,
    attempt: int = 1,
    role: ContainerRole = ContainerRole.RUNNER,
    situation: Situation = Situation.START_TICKET,
) -> Container:
    return Container(
        session=session,
        attempt=Attempt(attempt),
        project=ALPHA,
        situation=situation,
        role=role,
    )


def sidecar(attempt: int = 1) -> Container:
    return container(attempt=attempt, role=ContainerRole.SIDECAR)


def rebuilt_ticket_attempt(**changes: object) -> TicketAttempt:
    defaults: dict[str, object] = {
        "session": SESSION,
        "attempt": Attempt(3),
        "ticket": ALPHA_10,
        "milestone": Milestone("M2"),
        "situation": Situation.START_TICKET,
        "state": AttemptState.RUNNING,
        "requested_at": LATER,
        "profile": "implement",
        "image": "agent-runner:2",
        "argv": ("/implement-ticket", "ALPHA-10", "M2", "m2", "alpha-ALPHA-10-3"),
        "request_state_entered_at": READY_SINCE,
        "started_at": LATER,
        "container_id": "runner-ALPHA-10",
    }
    return TicketAttempt(**(defaults | changes))  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def capture_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="orchestrator")


# --- the runners that are there


async def test_a_runner_that_exited_while_down_is_followed_to_its_end_and_collected_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine = FakeEngine(output=THREE_LINES, exit_code=3)
    engine.leave(container())
    rig = a_rig(tmp_path, engine)
    rig.store.save_attempt(ALPHA, record(1, state=AttemptState.RUNNING))

    await rig.adopter.adopt()
    await rig.followers.wait_until_collected()

    [stored] = rig.store.attempts(ALPHA)
    assert (stored.state, stored.exit_code, stored.ended_at) == (AttemptState.COLLECTING, 3, LATER)
    assert rig.output() == "".join(f"{line}\n" for line in THREE_LINES)
    assert engine.calls == ["follow runner", "wait runner", "remove runner", "stop sidecar"]
    assert engine.removed == [(SESSION, ContainerRole.RUNNER)]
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


async def test_the_follow_of_an_adopted_runner_resumes_after_the_last_line_kept(
    tmp_path: Path,
) -> None:
    engine = FakeEngine(output=THREE_LINES)
    engine.leave(container())
    rig = a_rig(tmp_path, engine)
    rig.store.save_attempt(ALPHA, record(1, state=AttemptState.RUNNING))
    directory = tmp_path / "sessions" / "ALPHA-10-a1"
    directory.mkdir(parents=True)
    (directory / "output.log").write_text("".join(f"{line}\n" for line in THREE_LINES[:2]))

    await rig.adopter.adopt()
    await rig.followers.wait_until_collected()

    assert rig.output() == "".join(f"{line}\n" for line in THREE_LINES)


async def test_a_runner_without_sidecar_moves_an_attempt_to_running_with_no_sidecar_id(
    tmp_path: Path,
) -> None:
    engine = HeldEngine()
    engine.leave(container())
    rig = a_rig(tmp_path, engine)
    rig.store.save_attempt(ALPHA, record(1, state=AttemptState.STARTING))

    await rig.adopter.adopt()

    [moved] = rig.store.attempts(ALPHA)
    assert (moved.container_id, moved.sidecar_id) == ("runner-ALPHA-10", None)
    engine.release.set()
    await rig.followers.wait_until_collected()


@pytest.mark.parametrize(
    "state", [AttemptState.REQUESTED, AttemptState.PREPARING, AttemptState.STARTING]
)
async def test_a_runner_whose_attempt_was_not_yet_running_moves_it_to_running_and_is_followed(
    tmp_path: Path, state: AttemptState, caplog: pytest.LogCaptureFixture
) -> None:
    engine = HeldEngine(output=THREE_LINES)
    engine.leave(container())
    engine.leave(sidecar())
    rig = a_rig(tmp_path, engine)
    started = record(1, state=state)
    rig.store.save_attempt(ALPHA, started)

    await rig.adopter.adopt()

    expected = replace(
        started,
        state=AttemptState.RUNNING,
        started_at=LATER,
        container_id="runner-ALPHA-10",
        sidecar_id="sidecar-ALPHA-10",
    )
    assert rig.store.attempts(ALPHA) == (expected,)
    assert rig.store.transitions(SESSION, Attempt(1)) == (
        AttemptTransition(
            attempt_id="ALPHA-10-a1",
            seq=1,
            from_state=None,
            to_state=AttemptState.RUNNING,
            at=LATER,
            reason="runner found at start",
        ),
    )
    assert events(caplog, "session.transition") == [
        {
            "level": "info",
            "event": "session.transition",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "from": state.value,
            "to": "running",
            "reason": "runner found at start",
        }
    ]
    assert rig.followers.is_following()
    engine.release.set()
    await rig.followers.wait_until_collected()
    assert rig.store.attempts(ALPHA)[0].state is AttemptState.COLLECTING


# --- the runners with no record


@pytest.mark.parametrize(
    ("with_sidecar", "sidecar_id"),
    [(False, None), (True, "sidecar-ALPHA-10")],
    ids=["no sidecar", "a sidecar"],
)
async def test_a_runner_with_no_record_gets_one_rebuilt_from_its_labels_and_is_followed(
    tmp_path: Path,
    with_sidecar: bool,
    sidecar_id: str | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = HeldEngine(output=THREE_LINES)
    engine.leave(container(attempt=3), image="agent-runner:2")
    if with_sidecar:
        engine.leave(sidecar(attempt=3))
    rig = a_rig(tmp_path, engine)

    await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == (rebuilt_ticket_attempt(sidecar_id=sidecar_id),)
    assert rig.store.transitions(SESSION, Attempt(3)) == (
        AttemptTransition(
            attempt_id="ALPHA-10-a3",
            seq=1,
            from_state=None,
            to_state=AttemptState.RUNNING,
            at=LATER,
            reason="record rebuilt from the labels of the runner",
        ),
    )
    assert events(caplog, "session.adopted", "session.transition") == [
        {
            "level": "info",
            "event": "session.transition",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "3",
            "from": None,
            "to": "running",
            "reason": "record rebuilt from the labels of the runner",
        },
        {
            "level": "info",
            "event": "session.adopted",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "3",
            "rebuilt": True,
        },
    ]
    engine.release.set()
    await rig.followers.wait_until_collected()
    assert rig.store.attempts(ALPHA)[0].state is AttemptState.COLLECTING
    assert rig.output(attempt=3) == "".join(f"{line}\n" for line in THREE_LINES)


@pytest.mark.parametrize(
    ("situation", "profile", "argv"),
    [
        (
            Situation.START_TICKET,
            "implement",
            ("/implement-ticket", "ALPHA-10", "M2", "m2", "alpha-ALPHA-10-3"),
        ),
        (Situation.RESUME_TICKET, "resume", ("/resume-ticket", "ALPHA-10")),
        (Situation.ADDRESS_REVIEW, "review", ("/address-review", "ALPHA-10", "M2")),
    ],
    ids=["start", "resume", "address review"],
)
async def test_a_rebuilt_ticket_record_takes_its_situation_profile_and_arguments_from_the_label(
    tmp_path: Path, situation: Situation, profile: str, argv: tuple[str, ...]
) -> None:
    engine = HeldEngine()
    engine.leave(container(attempt=3, situation=situation), image="agent-runner:2")
    rig = a_rig(tmp_path, engine, config=RESUME_AND_REVIEW)

    await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == (
        rebuilt_ticket_attempt(situation=situation, profile=profile, argv=argv),
    )
    engine.release.set()
    await rig.followers.wait_until_collected()


@pytest.mark.parametrize(
    ("with_sidecar", "sidecar_id"),
    [(False, None), (True, "sidecar-alpha-m3-publish")],
    ids=["no sidecar", "a sidecar"],
)
async def test_a_publishing_session_is_rebuilt_from_its_name_without_asking_the_tracker(
    tmp_path: Path, with_sidecar: bool, sidecar_id: str | None
) -> None:
    engine = HeldEngine()
    publishing = container(PUBLISH, attempt=2, situation=Situation.PUBLISH_MILESTONE)
    engine.leave(publishing, image="publisher:1")
    if with_sidecar:
        engine.leave(replace(publishing, role=ContainerRole.SIDECAR))
    tracker = CountingTracker(milestones_of=tracking())
    rig = a_rig(tmp_path, engine, tracker)

    await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == (
        PublishingAttempt(
            session=PUBLISH,
            attempt=Attempt(2),
            milestone=Milestone("M3"),
            state=AttemptState.RUNNING,
            requested_at=LATER,
            profile="publish",
            image="publisher:1",
            argv=("/publish", "M3"),
            started_at=LATER,
            container_id="runner-alpha-m3-publish",
            sidecar_id=sidecar_id,
        ),
    )
    assert tracker.asked == 0
    engine.release.set()
    await rig.followers.wait_until_collected()


async def test_the_tracker_is_asked_once_for_all_the_ticket_sessions_to_rebuild(
    tmp_path: Path,
) -> None:
    engine = HeldEngine()
    engine.leave(container(attempt=3))
    engine.leave(container(SessionId("ALPHA-11"), attempt=1))
    tracker = CountingTracker(milestones_of=tracking())
    rig = a_rig(tmp_path, engine, tracker)

    await rig.adopter.adopt()

    assert tracker.asked == 1
    assert [a.session for a in rig.store.attempts(ALPHA)] == [SESSION]
    engine.release.set()
    await rig.followers.wait_until_collected()


@pytest.mark.parametrize(
    ("session", "situation", "reason"),
    [
        ("ALPHA-99", Situation.START_TICKET, "the tracker lists no active ticket ALPHA-99"),
        ("not-a-ticket", Situation.RESUME_TICKET, "not-a-ticket is not the session of a ticket"),
        (
            "odd-name",
            Situation.PUBLISH_MILESTONE,
            "odd-name is not the publishing session of alpha",
        ),
    ],
    ids=["unknown ticket", "not a ticket key", "not a publishing session"],
)
async def test_a_runner_that_cannot_be_given_a_record_is_left_alone_with_a_warning(
    tmp_path: Path,
    session: str,
    situation: Situation,
    reason: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = FakeEngine()
    engine.leave(container(SessionId(session), situation=situation))
    rig = a_rig(tmp_path, engine)

    await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == ()
    assert (rig.followers.is_following(), engine.calls, engine.stopped) == (False, [], [])
    assert events(caplog, "session.adopted", "session.adoption_skipped") == [
        {
            "level": "warning",
            "event": "session.adoption_skipped",
            "project": "alpha",
            "session": session,
            "attempt": "1",
            "role": "runner",
            "reason": reason,
        }
    ]


async def test_the_sidecar_of_a_runner_left_alone_is_left_alone_too(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.leave(container(SessionId("ALPHA-99")))
    engine.leave(container(SessionId("ALPHA-99"), role=ContainerRole.SIDECAR))
    rig = a_rig(tmp_path, engine)

    await rig.adopter.adopt()

    assert (engine.stopped, engine.removed, engine.calls) == ([], [], [])


def without_situation(situation: Situation) -> ProjectConfig:
    return replace(
        CONFIG, situations={s: c for s, c in CONFIG.situations.items() if s is not situation}
    )


@pytest.mark.parametrize(
    ("situation", "config", "reason"),
    [
        (
            Situation.RESUME_TICKET,
            without_situation(Situation.RESUME_TICKET),
            "the situation resume_ticket is not configured",
        ),
        (
            Situation.PUBLISH_MILESTONE,
            without_situation(Situation.PUBLISH_MILESTONE),
            "the situation publish_milestone is not configured",
        ),
        (
            Situation.START_TICKET,
            with_situation(CONFIG, Situation.START_TICKET, argv=("{nothing}",)),
            "unknown placeholder {nothing}",
        ),
        (
            Situation.PUBLISH_MILESTONE,
            with_situation(CONFIG, Situation.PUBLISH_MILESTONE, argv=("{ticket}",)),
            "no value for the placeholder {ticket}",
        ),
    ],
    ids=[
        "ticket situation removed",
        "publish situation removed",
        "unknown placeholder",
        "no value",
    ],
)
async def test_a_runner_whose_situation_the_configuration_cannot_serve_is_left_alone(
    tmp_path: Path,
    situation: Situation,
    config: ProjectConfig,
    reason: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    session = PUBLISH if situation is Situation.PUBLISH_MILESTONE else SESSION
    engine = FakeEngine()
    engine.leave(container(session, situation=situation))
    rig = a_rig(tmp_path, engine, config=config)

    await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == ()
    assert rig.followers.is_following() is False
    assert events(caplog, "session.adoption_skipped") == [
        {
            "level": "warning",
            "event": "session.adoption_skipped",
            "project": "alpha",
            "session": str(session),
            "attempt": "1",
            "role": "runner",
            "reason": reason,
        }
    ]


async def test_a_runner_the_store_refuses_is_left_alone_and_the_next_one_is_rebuilt(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine = HeldEngine()
    engine.leave(container(attempt=3))
    engine.leave(container(PUBLISH, attempt=2, situation=Situation.PUBLISH_MILESTONE))
    rig = a_rig(tmp_path, engine)
    other = record(
        1,
        session=SessionId("ALPHA-11"),
        ticket=TicketKey("ALPHA-11"),
        state=AttemptState.COLLECTING,
        milestone=Milestone("M2"),
    )
    rig.store.save_attempt(ALPHA, other)

    await rig.adopter.adopt()

    assert [a.session for a in rig.store.attempts(ALPHA)] == [SessionId("ALPHA-11"), PUBLISH]
    assert events(caplog, "session.adoption_skipped") == [
        {
            "level": "warning",
            "event": "session.adoption_skipped",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "3",
            "role": "runner",
            "reason": (
                "attempt 3 of the session ALPHA-10 cannot be saved: "
                "the attempt ALPHA-11-a1 of the milestone M2 is still active"
            ),
        }
    ]
    engine.release.set()
    await rig.followers.wait_until_collected()


async def test_a_runner_left_alone_does_not_stop_the_rebuild_of_the_ones_after_it(
    tmp_path: Path,
) -> None:
    engine = HeldEngine()
    engine.leave(container(SessionId("ALPHA-99")))
    engine.leave(container(attempt=3))
    rig = a_rig(tmp_path, engine)

    await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == (rebuilt_ticket_attempt(image="agent-runner"),)
    engine.release.set()
    await rig.followers.wait_until_collected()


async def test_a_rebuild_the_tracker_cannot_answer_fails_and_stores_nothing(
    tmp_path: Path,
) -> None:
    engine = FakeEngine()
    engine.leave(container(attempt=3))
    rig = a_rig(tmp_path, engine, DownTracker())

    with pytest.raises(PeerUnavailable):
        await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == ()


async def test_a_failure_of_the_tracker_keeps_the_attempts_already_ended_as_interrupted(
    tmp_path: Path,
) -> None:
    engine = FakeEngine()
    engine.leave(container(SessionId("ALPHA-11"), attempt=3))
    rig = a_rig(tmp_path, engine, DownTracker())
    started = record(1, state=AttemptState.STARTING)
    rig.store.save_attempt(ALPHA, started)

    with pytest.raises(PeerUnavailable):
        await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == (
        replace(started, state=AttemptState.FAILED, ended_at=LATER, outcome_reason="interrupted"),
    )


# --- what a failed removal left


async def test_the_runner_and_the_sidecar_of_a_collected_attempt_are_cleaned_up_and_not_adopted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine = FakeEngine()
    engine.leave(container())
    engine.leave(sidecar())
    rig = a_rig(tmp_path, engine)
    collecting = record(1, state=AttemptState.COLLECTING)
    rig.store.save_attempt(ALPHA, collecting)

    await rig.adopter.adopt()

    assert engine.removed == [(SESSION, ContainerRole.RUNNER)]
    assert engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]
    assert (rig.followers.is_following(), rig.store.attempts(ALPHA)) == (False, (collecting,))
    assert events(
        caplog, "session.adopted", "session.leftover_removed", "session.leftover_stopped"
    ) == [
        {
            "level": "info",
            "event": "session.leftover_removed",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "role": "runner",
        },
        {
            "level": "info",
            "event": "session.leftover_stopped",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "role": "sidecar",
        },
    ]


async def test_a_sidecar_with_no_attempt_running_is_stopped(tmp_path: Path) -> None:
    engine = FakeEngine()
    engine.leave(sidecar())
    rig = a_rig(tmp_path, engine)

    await rig.adopter.adopt()

    assert engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]


async def test_the_sidecar_of_a_running_attempt_is_left_running(tmp_path: Path) -> None:
    engine = HeldEngine()
    engine.leave(container())
    engine.leave(sidecar())
    rig = a_rig(tmp_path, engine)
    rig.store.save_attempt(ALPHA, record(1, state=AttemptState.RUNNING))

    await rig.adopter.adopt()

    assert engine.stopped == []
    engine.release.set()
    await rig.followers.wait_until_collected()


async def test_a_cleanup_the_engine_refuses_is_logged_and_the_others_still_run(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine = RemovalFails()
    engine.leave(container())
    engine.leave(sidecar())
    rig = a_rig(tmp_path, engine)
    rig.store.save_attempt(ALPHA, record(1, state=AttemptState.FAILED))

    await rig.adopter.adopt()

    assert engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]
    assert events(caplog, "session.leftover_failed", "session.leftover_stopped") == [
        {
            "level": "warning",
            "event": "session.leftover_failed",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "role": "runner",
            "error": "EngineUnavailable: the engine went away",
        },
        {
            "level": "info",
            "event": "session.leftover_stopped",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "role": "sidecar",
        },
    ]


async def test_a_stop_the_engine_refuses_keeps_what_the_earlier_steps_moved(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engine = StopFails()
    engine.leave(sidecar())
    rig = a_rig(tmp_path, engine)
    started = record(1, state=AttemptState.STARTING)
    rig.store.save_attempt(ALPHA, started)

    await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == (
        replace(started, state=AttemptState.FAILED, ended_at=LATER, outcome_reason="interrupted"),
    )
    assert events(caplog, "session.leftover_failed") == [
        {
            "level": "warning",
            "event": "session.leftover_failed",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "role": "sidecar",
            "error": "EngineUnavailable: the engine went away",
        }
    ]


# --- the attempts that never reached their runner


@pytest.mark.parametrize(
    "state", [AttemptState.REQUESTED, AttemptState.PREPARING, AttemptState.STARTING]
)
async def test_an_attempt_left_before_running_with_no_container_ends_failed_as_interrupted(
    tmp_path: Path, state: AttemptState, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path)
    started = replace(record(1, state=state), moved_state_entered_at=READY_SINCE)
    rig.store.save_attempt(ALPHA, started)

    await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == (
        replace(started, state=AttemptState.FAILED, ended_at=LATER, outcome_reason="interrupted"),
    )
    assert rig.store.transitions(SESSION, Attempt(1)) == (
        AttemptTransition(
            attempt_id="ALPHA-10-a1",
            seq=1,
            from_state=None,
            to_state=AttemptState.FAILED,
            at=LATER,
            reason="interrupted",
        ),
    )
    assert events(caplog, "session.transition") == [
        {
            "level": "info",
            "event": "session.transition",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "from": state.value,
            "to": "failed",
            "reason": "interrupted",
        }
    ]


async def test_an_interrupted_attempt_keeps_the_actions_it_still_owes(tmp_path: Path) -> None:
    rig = a_rig(tmp_path)
    started = record(1, state=AttemptState.STARTING, pending=(SUBMIT,))
    rig.store.save_attempt(ALPHA, started)

    await rig.adopter.adopt()

    [stored] = rig.store.attempts(ALPHA)
    assert stored.pending_tracker_actions == (SUBMIT,)


async def test_restart_keeps_a_transition_awaiting_confirmation(tmp_path: Path) -> None:
    rig = a_rig(tmp_path)
    pending = replace(
        record(1, state=AttemptState.PREPARING, pending=(SUBMIT,)),
        outcome_reason=TRANSITION_CONFIRMATION_PENDING,
    )
    rig.store.save_attempt(ALPHA, pending)

    await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == (pending,)
    assert rig.store.transitions(SESSION, Attempt(1)) == ()


async def test_restart_confirms_an_accepted_move_then_resumes_the_ticket(tmp_path: Path) -> None:
    rig = a_rig(tmp_path)
    before = READY_SINCE - timedelta(days=1)
    rig.tracker.add_issue(ALPHA_10, "Ready", before)
    rig.tracker.now = READY_SINCE
    await rig.tracker.move(ALPHA_10, TransitionKey.START)
    action = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.START)
    pending = replace(
        record(1, state=AttemptState.PREPARING, milestone=Milestone("M3"), pending=(action,)),
        request_state_entered_at=before,
        outcome_reason=TRANSITION_ACCEPTED_PENDING,
    )
    rig.store.save_attempt(ALPHA, pending)

    await rig.adopter.adopt()
    await confirm_transitions(ALPHA, rig.tracker, rig.store, rig.clock)

    [finished] = rig.store.attempts(ALPHA)
    snapshot = given().milestone("M3").ticket("ALPHA-10").being_worked().build()
    [milestone] = snapshot.milestones
    [ticket] = milestone.tickets
    snapshot = replace(
        snapshot,
        now=LATER + timedelta(minutes=11),
        milestones=(replace(milestone, tickets=(replace(ticket, state_entered_at=READY_SINCE),)),),
        attempts=(finished,),
    )
    [start] = [a for a in decide(snapshot, CONFIG).actions if isinstance(a, StartSession)]
    assert (start.ticket, start.situation, start.attempt) == (
        ALPHA_10, Situation.RESUME_TICKET, Attempt(2)
    )


async def test_the_ticket_of_a_start_whose_move_did_not_happen_is_started_again(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path)
    interrupted = record(1, state=AttemptState.PREPARING, milestone=Milestone("M3"))
    rig.store.save_attempt(ALPHA, interrupted)

    await rig.adopter.adopt()

    [stored] = rig.store.attempts(ALPHA)
    assert (stored.state, stored.moved_state_entered_at) == (AttemptState.FAILED, None)
    later = replace(given().milestone("M3").ticket("ALPHA-10").ready().build(), attempts=(stored,))
    decision = decide(later, CONFIG)
    [start] = [a for a in decision.actions if isinstance(a, StartSession)]
    assert (start.ticket, start.situation, start.attempt) == (
        ALPHA_10,
        Situation.START_TICKET,
        Attempt(2),
    )


# --- the running attempts whose runner is gone


async def test_a_running_attempt_whose_runner_is_gone_moves_to_collecting_with_no_exit_code(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path)
    running = record(1, state=AttemptState.RUNNING)
    rig.store.save_attempt(ALPHA, running)

    await rig.adopter.adopt()

    expected = replace(running, state=AttemptState.COLLECTING, ended_at=LATER)
    assert rig.store.attempts(ALPHA) == (expected,)
    assert rig.store.transitions(SESSION, Attempt(1)) == (
        AttemptTransition(
            attempt_id="ALPHA-10-a1",
            seq=1,
            from_state=None,
            to_state=AttemptState.COLLECTING,
            at=LATER,
            reason="runner container gone",
        ),
    )
    assert events(caplog, "session.transition") == [
        {
            "level": "info",
            "event": "session.transition",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "from": "running",
            "to": "collecting",
            "reason": "runner container gone",
        }
    ]


async def test_the_next_decision_judges_a_running_attempt_whose_runner_is_gone_failed(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path)
    rig.store.save_attempt(ALPHA, record(1, state=AttemptState.RUNNING, milestone=Milestone("M3")))

    await rig.adopter.adopt()

    snapshot: Snapshot = replace(
        given().milestone("M3").ticket("ALPHA-10").being_worked().build(),
        attempts=rig.store.attempts(ALPHA),
    )
    [outcome] = [a for a in decide(snapshot, CONFIG).actions if isinstance(a, RecordOutcome)]
    assert (outcome.session, outcome.attempt, outcome.outcome) == (
        SESSION,
        Attempt(1),
        AttemptState.FAILED,
    )


# --- the engine that does not answer


async def test_an_engine_that_does_not_answer_fails_the_adoption_and_changes_nothing(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, FakeEngine(unreachable=True))
    started = record(1, state=AttemptState.STARTING)
    rig.store.save_attempt(ALPHA, started)

    with pytest.raises(EngineUnavailable):
        await rig.adopter.adopt()

    assert rig.store.attempts(ALPHA) == (started,)


async def test_a_start_interrupted_after_its_tracker_move_is_resumed(tmp_path: Path) -> None:
    rig = a_rig(tmp_path)
    started = replace(
        record(1, state=AttemptState.PREPARING, milestone=Milestone("M3")),
        request_state_entered_at=READY_SINCE - timedelta(days=1),
        moved_state_entered_at=READY_SINCE,
    )
    rig.store.save_attempt(ALPHA, started)

    await rig.adopter.adopt()

    [interrupted] = rig.store.attempts(ALPHA)
    assert (interrupted.state, interrupted.outcome_reason) == (AttemptState.FAILED, "interrupted")
    snapshot = given().milestone("M3").ticket("ALPHA-10").being_worked().build()
    [milestone] = snapshot.milestones
    [ticket] = milestone.tickets
    snapshot = replace(
        snapshot,
        now=LATER + timedelta(minutes=11),
        milestones=(replace(milestone, tickets=(replace(ticket, state_entered_at=READY_SINCE),)),),
        attempts=(interrupted,),
    )
    [start] = [
        action for action in decide(snapshot, CONFIG).actions if isinstance(action, StartSession)
    ]
    assert (start.ticket, start.attempt, start.situation) == (
        ALPHA_10,
        Attempt(2),
        Situation.RESUME_TICKET,
    )
