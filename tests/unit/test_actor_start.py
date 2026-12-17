import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.errors import (
    AnswerLost,
    TransitionUnconfirmed,
    UnexpectedAnswer,
)
from orchestrator.config.model import Maintenance
from orchestrator.core.model.attempts import (
    TRANSITION_ACCEPTED_PENDING,
    TRANSITION_CONFIRMATION_PENDING,
    AttemptState,
    PublishingAttempt,
    Situation,
    StopCause,
    TicketAttempt,
)
from orchestrator.core.model.decision import Decision, StartSession, StopSession
from orchestrator.core.model.metrics import AttemptMetrics
from orchestrator.core.model.tracker_actions import (
    CommentKind,
    IssueState,
    Moved,
    MoveTicket,
    PostComment,
    Posted,
    Refused,
)
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.ports.engine import (
    Container,
    ContainerRole,
    ContainerSpec,
    EngineUnavailable,
    MaintenanceRun,
)
from orchestrator.core.ports.store import AttemptRefused, AttemptTransition
from orchestrator.execution.actor import Actor
from orchestrator.execution.confirmation import confirm_transitions
from orchestrator.execution.sessions import SessionSteps, UnknownTicket
from orchestrator.sessions.specs import runner_spec
from support.fakes import (
    CommentMade,
    FakeEngine,
    FakeStore,
    FakeTracker,
    ManualTime,
    MoveMade,
)
from support.records import ALPHA, ALPHA_10, ALPHA_11, NOW, SESSION, record
from support.sessions import a_profile, a_request, a_runner, a_start, with_sidecar
from support.steps import a_steps

ENTERED = NOW - timedelta(days=1)
START = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.START)
PICKED_UP = PostComment(issue=ALPHA_10, kind=CommentKind.PICKED_UP, text="Picked up")
LOG_DIRECTORY = "sessions/ALPHA-10-a1"


@dataclass
class HeldFollow(FakeEngine):
    """The runner's output never ends until `release` is set, so a started attempt stays
    `running`."""

    release: asyncio.Event = field(default_factory=asyncio.Event)
    on_maintenance: Callable[[], None] = lambda: None

    async def follow(
        self,
        session: SessionId,
        role: ContainerRole,
        on_line: Callable[[str], None],
        since: datetime | None = None,
    ) -> None:
        await self.release.wait()
        await super().follow(session, role, on_line, since)

    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun:
        self.on_maintenance()
        return await super().run_maintenance(spec)


@dataclass
class FailingEngine(HeldFollow):
    """`failing` is raised by the call of this name."""

    failing: str = "start"

    async def start(self, spec: ContainerSpec) -> None:
        if self.failing == "start":
            raise EngineUnavailable("the engine went away")
        if self.failing == "start_cancelled":
            raise asyncio.CancelledError
        await super().start(spec)

    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun:
        if self.failing == "run_maintenance":
            raise EngineUnavailable("the engine went away")
        if self.failing == "run_maintenance_cancelled":
            raise asyncio.CancelledError
        return await super().run_maintenance(spec)

    async def follow(
        self,
        session: SessionId,
        role: ContainerRole,
        on_line: Callable[[str], None],
        since: datetime | None = None,
    ) -> None:
        if self.failing == "follow":
            raise EngineUnavailable("the engine went away")
        await super().follow(session, role, on_line, since)


@dataclass
class ScriptedTracker(FakeTracker):
    """`lose_move` makes a move apply (or not, per `move_applies`) and answer nothing, and
    `forget_ticket` makes the tracker not know the ticket afterwards;
    `refuse_comments` refuses every comment; `comments_fail` raises on a comment and
    `read_fails` on the reads after the first `reads_allowed`."""

    lose_move: bool = False
    move_applies: bool = True
    forget_ticket: bool = False
    refuse_comments: bool = False
    comments_fail: Exception | None = None
    read_fails: Exception | None = None
    reads_allowed: int = 1000
    reads: list[TicketKey] = field(default_factory=list)

    async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused:
        if not self.lose_move:
            return await super().move(ticket, transition)
        if self.move_applies:
            await super().move(ticket, transition)
        if self.forget_ticket:
            del self._issues[ticket]
        raise AnswerLost("move", "timeout")

    async def comment(self, issue: TicketKey, text: str) -> Posted | Refused:
        if self.comments_fail is not None:
            raise self.comments_fail
        if self.refuse_comments:
            return Refused()
        return await super().comment(issue, text)

    async def state_of(self, ticket: TicketKey) -> IssueState | Refused:
        self.reads.append(ticket)
        if self.read_fails is not None and len(self.reads) > self.reads_allowed:
            raise self.read_fails
        return await super().state_of(ticket)


@dataclass
class Rig:
    engine: HeldFollow
    store: FakeStore
    tracker: ScriptedTracker
    time: ManualTime
    steps: SessionSteps
    actor: Actor
    directory: Path

    async def start(self, start: StartSession | None = None) -> None:
        await self.actor.act(ALPHA, Decision(actions=(start or ticket_start(),), phases={}))

    async def finish(self) -> None:
        self.engine.release.set()
        await self.steps.wait_until_collected()

    def transitions(self) -> tuple[AttemptTransition, ...]:
        return self.store.transitions(SESSION, Attempt(1))

    def attempt(self) -> TicketAttempt | PublishingAttempt:
        [stored] = self.store.attempts(ALPHA)
        assert isinstance(stored, TicketAttempt | PublishingAttempt)
        return stored


def ticket_start(**changes: object) -> StartSession:
    defaults: dict[str, object] = {"tracker_actions": (START, PICKED_UP)}
    return a_start(**(defaults | changes))


def a_rig(
    tmp_path: Path,
    *,
    engine: HeldFollow | None = None,
    tracker: ScriptedTracker | None = None,
    status: str | None = "Ready",
    required_containers: tuple[str, ...] = (),
    maintenance: dict[str, Maintenance] | None = None,
    sidecar: bool = False,
    eligible_since: dict[TicketKey, datetime] | None = None,
) -> Rig:
    engine = engine or HeldFollow()
    store = FakeStore()
    tracker = tracker or ScriptedTracker()
    if status is not None:
        tracker.add_issue(ALPHA_10, status, ENTERED)
    time = ManualTime()
    request = a_request(profile=a_profile(sidecar=sidecar))
    runner = a_runner(profiles={"implement": request.profile}, maintenance=maintenance or {})
    if sidecar:
        runner = with_sidecar(replace(request, runner=runner)).runner
    steps = a_steps(
        engine=engine,
        store=store,
        clock=time,
        tracker=tracker,
        runner=runner,
        required_containers=required_containers,
        state_dir=tmp_path,
        eligible_since=eligible_since,
    )
    return Rig(
        engine=engine,
        store=store,
        tracker=tracker,
        time=time,
        steps=steps,
        actor=Actor(tracker=tracker, store=store, clock=time, sessions=steps),
        directory=tmp_path / LOG_DIRECTORY,
    )


def fields(entry: logging.LogRecord, *names: str) -> tuple[object, ...]:
    return tuple(getattr(entry, name) for name in names)


def logged(caplog: pytest.LogCaptureFixture, event: str) -> list[logging.LogRecord]:
    found = [r for r in caplog.records if r.getMessage() == event]
    assert [getattr(r, "event", None) for r in found] == [event] * len(found)
    return found


@pytest.fixture(autouse=True)
def capture_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="orchestrator.execution")


def transition(
    seq: int, before: AttemptState | None, after: AttemptState, reason: str
) -> AttemptTransition:
    return AttemptTransition(
        attempt_id="ALPHA-10-a1",
        seq=seq,
        from_state=before,
        to_state=after,
        at=NOW,
        reason=reason,
    )


# --- a start that succeeds


async def test_a_started_attempt_has_every_transition_from_requested_to_running_in_order(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path)

    await rig.start()

    assert rig.transitions() == (
        transition(1, None, AttemptState.REQUESTED, "ALPHA-10 is ready"),
        transition(2, AttemptState.REQUESTED, AttemptState.PREPARING, "preparing"),
        transition(3, AttemptState.PREPARING, AttemptState.STARTING, "preparation succeeded"),
        transition(4, AttemptState.STARTING, AttemptState.RUNNING, "runner started"),
    )
    await rig.finish()


async def test_a_started_attempt_records_the_entry_of_the_state_its_move_created(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path)

    await rig.start()

    attempt = rig.attempt()
    assert (attempt.state, attempt.moved_state_entered_at) == (AttemptState.RUNNING, NOW)
    assert rig.tracker.status_of(ALPHA_10) == "In Progress"
    await rig.finish()


async def test_the_request_records_the_entry_of_the_state_the_ticket_was_in_before_the_move(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path)

    await rig.start()

    assert rig.attempt().request_state_entered_at == ENTERED
    await rig.finish()


async def test_the_attempt_record_carries_what_it_was_started_with(tmp_path: Path) -> None:
    rig = a_rig(tmp_path)

    await rig.start(ticket_start(argv=("/implement-ticket", "ALPHA-10"), prepare=()))

    assert rig.attempt() == TicketAttempt(
        session=SESSION,
        attempt=Attempt(1),
        ticket=ALPHA_10,
        milestone=Milestone("M2"),
        situation=Situation.START_TICKET,
        state=AttemptState.RUNNING,
        requested_at=NOW,
        profile="implement",
        image="agent-runner",
        argv=("/implement-ticket", "ALPHA-10"),
        request_state_entered_at=ENTERED,
        moved_state_entered_at=NOW,
        counts_against_budget=True,
        started_at=NOW,
        container_id="runner-ALPHA-10",
    )
    await rig.finish()


async def test_the_record_of_a_profile_with_a_sidecar_carries_both_container_ids(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, sidecar=True)

    await rig.start()

    attempt = rig.attempt()
    assert (attempt.container_id, attempt.sidecar_id) == ("runner-ALPHA-10", "sidecar-ALPHA-10")
    await rig.finish()


async def test_a_resumption_after_a_usage_limit_does_not_count_against_the_budget(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, status="In Progress")
    start = ticket_start(
        situation=Situation.RESUME_TICKET,
        tracker_actions=(PostComment(issue=ALPHA_10, kind=CommentKind.RESUMED, text="Resumed"),),
        counts_against_budget=False,
    )

    await rig.start(start)

    attempt = rig.attempt()
    assert (attempt.situation, attempt.counts_against_budget, attempt.moved_state_entered_at) == (
        Situation.RESUME_TICKET,
        False,
        None,
    )
    assert rig.tracker.written == [CommentMade(ALPHA_10, "Resumed")]
    await rig.finish()


async def test_the_containers_carry_the_labels_of_the_attempt(tmp_path: Path) -> None:
    rig = a_rig(tmp_path, maintenance=steps_of("save"))
    resume = ticket_start(
        situation=Situation.RESUME_TICKET,
        attempt=Attempt(1),
        prepare=("save",),
        tracker_actions=(),
    )

    await rig.start(resume)

    assert [spec.container for spec in (*rig.engine.maintenance, *rig.engine.started)] == [
        Container(
            session=SESSION,
            attempt=Attempt(1),
            project=ALPHA,
            situation=Situation.RESUME_TICKET,
            role=role,
        )
        for role in (ContainerRole.MAINTENANCE, ContainerRole.RUNNER)
    ]
    await rig.finish()


async def test_the_runner_is_started_after_the_tracker_actions_with_the_rendered_argv(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path)

    await rig.start(ticket_start(argv=("/implement-ticket", "ALPHA-10")))

    assert rig.tracker.written == [
        MoveMade(ALPHA_10, TransitionKey.START, sent=True),
        CommentMade(ALPHA_10, "Picked up"),
    ]
    assert [(spec.image, spec.argv, spec.container.role) for spec in rig.engine.started] == [
        ("agent-runner", ("/implement-ticket", "ALPHA-10"), ContainerRole.RUNNER)
    ]
    await rig.finish()


async def test_each_transition_is_logged_with_its_states_and_its_reason(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path)

    await rig.start()

    assert [
        fields(r, "project", "session", "attempt", "from", "to", "reason")
        for r in logged(caplog, "session.transition")
    ] == [
        ("alpha", "ALPHA-10", "1", None, "requested", "ALPHA-10 is ready"),
        ("alpha", "ALPHA-10", "1", "requested", "preparing", "preparing"),
        ("alpha", "ALPHA-10", "1", "preparing", "starting", "preparation succeeded"),
        ("alpha", "ALPHA-10", "1", "starting", "running", "runner started"),
    ]
    await rig.finish()


async def test_a_move_made_before_the_session_is_logged_as_a_transition(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path)

    await rig.start()

    assert [
        fields(r, "project", "ticket", "transition", "from", "to")
        for r in logged(caplog, "ticket.transitioned")
    ] == [("alpha", "ALPHA-10", "start", "ready_to_pick", "being_worked")]
    await rig.finish()


async def test_a_started_session_is_followed_and_collected(tmp_path: Path) -> None:
    rig = a_rig(tmp_path)
    rig.engine.output = ["2026-10-15T12:00:00Z hello"]

    await rig.start()
    assert rig.attempt().state is AttemptState.RUNNING
    await rig.finish()

    attempt = rig.attempt()
    assert (attempt.state, attempt.exit_code) == (AttemptState.COLLECTING, 0)
    assert (rig.directory / "output.log").read_text() == "2026-10-15T12:00:00Z hello\n"
    assert [t.to_state for t in rig.transitions()][-1] is AttemptState.COLLECTING


async def test_the_durations_the_orchestrator_measures_are_stored_when_the_session_is_collected(
    tmp_path: Path,
) -> None:
    engine = HeldFollow(maintenance_exit_codes=[0, 1, 0])
    rig = a_rig(tmp_path, engine=engine, maintenance=steps_of("save"), sidecar=True)
    runs: list[None] = []

    def the_step_takes_two_seconds() -> None:
        runs.append(None)
        if len(runs) == 1:
            rig.time.advance(timedelta(seconds=2))

    engine.on_maintenance = the_step_takes_two_seconds

    await rig.start(ticket_start(prepare=("save",)))
    rig.time.advance(timedelta(minutes=5))
    await rig.finish()

    [found] = rig.store.metrics_of_ticket(ALPHA_10)
    assert found.metrics == AttemptMetrics(
        partial=False,
        prepare_duration_s=2.0,
        sidecar_ready_duration_s=1.0,
        wall_time_s=300.0,
        builds=None,
    )


async def test_the_queue_wait_runs_from_the_first_eligible_reconcile_to_the_request(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, eligible_since={ALPHA_10: NOW - timedelta(minutes=7)})

    await rig.start()
    await rig.finish()

    [found] = rig.store.metrics_of_ticket(ALPHA_10)
    assert found.metrics.queue_wait_s == 420.0


@pytest.mark.parametrize(
    "situation",
    [Situation.RESUME_TICKET, Situation.ADDRESS_REVIEW],
)
async def test_a_resumption_and_a_review_round_have_no_queue_wait(
    tmp_path: Path, situation: Situation
) -> None:
    rig = a_rig(tmp_path, eligible_since={ALPHA_10: NOW - timedelta(minutes=7)})

    await rig.start(ticket_start(situation=situation))
    await rig.finish()

    [found] = rig.store.metrics_of_ticket(ALPHA_10)
    assert found.metrics.queue_wait_s is None


async def test_a_ticket_the_daemon_did_not_see_eligible_has_no_queue_wait(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, eligible_since={ALPHA_11: NOW - timedelta(minutes=7)})

    await rig.start()
    await rig.finish()

    [found] = rig.store.metrics_of_ticket(ALPHA_10)
    assert found.metrics.queue_wait_s is None


async def test_a_session_without_sidecar_has_no_readiness_duration(tmp_path: Path) -> None:
    rig = a_rig(tmp_path)

    await rig.start()
    await rig.finish()

    [found] = rig.store.metrics_of_ticket(ALPHA_10)
    assert found.metrics.sidecar_ready_duration_s is None


async def test_abandoning_the_followers_leaves_the_session_running(tmp_path: Path) -> None:
    rig = a_rig(tmp_path)
    await rig.start()

    assert rig.steps.is_following()
    await rig.steps.abandon_followers()

    assert not rig.steps.is_following()
    assert rig.attempt().state is AttemptState.RUNNING
    assert (rig.engine.stopped, rig.engine.removed) == ([], [])


async def test_a_session_that_cannot_be_followed_is_logged_and_the_attempt_stays_running(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path, engine=FailingEngine(failing="follow"))

    await rig.start()
    await rig.finish()

    assert rig.attempt().state is AttemptState.RUNNING
    [failed] = logged(caplog, "session.follow_failed")
    assert (failed.levelno, fields(failed, "project", "session", "attempt")) == (
        logging.WARNING,
        ("alpha", "ALPHA-10", "1"),
    )
    assert isinstance(failed.exc_info, tuple)
    assert failed.exc_info[0] is EngineUnavailable


# --- the tracker actions before the session


async def test_a_start_whose_move_is_refused_fails_in_preparing_with_no_container_and_no_move(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, status="Blocked")

    await rig.start()

    reason = "preparation failed: the transition start of ALPHA-10 was refused"
    assert rig.attempt() == replace(
        record(profile="implement", state=AttemptState.FAILED, outcome_reason=reason),
        milestone=Milestone("M2"),
        image="agent-runner",
        argv=("/implement-ticket", "ALPHA-10"),
        request_state_entered_at=ENTERED,
    )
    assert rig.transitions() == (
        transition(1, None, AttemptState.REQUESTED, "ALPHA-10 is ready"),
        transition(2, AttemptState.REQUESTED, AttemptState.PREPARING, "preparing"),
        transition(3, AttemptState.PREPARING, AttemptState.FAILED, reason),
    )
    assert rig.engine.calls == []
    assert rig.tracker.status_of(ALPHA_10) == "Blocked"
    assert rig.tracker.written == []


async def test_a_comment_refused_after_a_successful_move_does_not_stop_the_session(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, tracker=ScriptedTracker(refuse_comments=True))

    await rig.start()

    assert rig.attempt().state is AttemptState.RUNNING
    assert rig.engine.calls == ["start runner"]
    assert rig.tracker.status_of(ALPHA_10) == "In Progress"
    await rig.finish()


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (PeerUnavailable("jira", "HTTP 5xx"), "jira did not answer: HTTP 5xx"),
        (UnexpectedAnswer(500, []), str(UnexpectedAnswer(500, []))),
    ],
    ids=["tracker down", "unexpected answer"],
)
async def test_a_comment_that_cannot_be_posted_does_not_stop_the_session_and_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, failure: Exception, error: str
) -> None:
    rig = a_rig(tmp_path, tracker=ScriptedTracker(comments_fail=failure))

    await rig.start()

    assert rig.attempt().state is AttemptState.RUNNING
    [failed] = logged(caplog, "session.tracker_action_failed")
    assert (failed.levelno, fields(failed, "project", "session", "attempt", "ticket", "error")) == (
        logging.WARNING,
        ("alpha", "ALPHA-10", "1", "ALPHA-10", error),
    )
    await rig.finish()


async def test_a_move_whose_answer_is_lost_remains_uncertain_on_reconcile(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, tracker=ScriptedTracker(lose_move=True))

    await rig.start()

    attempt = rig.attempt()
    assert (attempt.state, attempt.outcome_reason) == (
        AttemptState.PREPARING, TRANSITION_CONFIRMATION_PENDING
    )
    assert rig.tracker.reads == [ALPHA_10]
    await confirm_transitions(ALPHA, rig.tracker, rig.store, rig.time)
    assert rig.attempt().outcome_reason == TRANSITION_CONFIRMATION_PENDING


async def test_a_move_with_the_previous_entry_time_stays_unconfirmed(tmp_path: Path) -> None:
    class Stale(ScriptedTracker):
        async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused:
            return Moved(entered_at=ENTERED)

    rig = a_rig(tmp_path, tracker=Stale())
    await rig.start()

    assert (rig.attempt().state, rig.attempt().outcome_reason, rig.engine.calls) == (
        AttemptState.PREPARING, TRANSITION_CONFIRMATION_PENDING, []
    )


async def test_a_move_whose_answer_is_lost_and_whose_ticket_is_read_back_ready_waits(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, tracker=ScriptedTracker(lose_move=True, move_applies=False))

    await rig.start()

    attempt = rig.attempt()
    assert (attempt.state, attempt.outcome_reason, attempt.moved_state_entered_at) == (
        AttemptState.PREPARING,
        TRANSITION_CONFIRMATION_PENDING,
        None,
    )
    assert rig.engine.calls == []
    assert rig.tracker.status_of(ALPHA_10) == "Ready"


async def test_a_lost_move_whose_ticket_the_tracker_no_longer_knows_waits(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, tracker=ScriptedTracker(lose_move=True, forget_ticket=True))

    await rig.start()

    attempt = rig.attempt()
    assert (attempt.state, attempt.outcome_reason) == (
        AttemptState.PREPARING,
        TRANSITION_CONFIRMATION_PENDING,
    )
    assert rig.engine.calls == []


@pytest.mark.parametrize(
    "failure",
    [PeerUnavailable("jira", "HTTP 5xx"), UnexpectedAnswer(500, [])],
    ids=["tracker down", "unexpected answer"],
)
async def test_a_lost_move_that_cannot_be_read_back_waits_and_logs_why(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, failure: Exception
) -> None:
    tracker = ScriptedTracker(lose_move=True, read_fails=failure, reads_allowed=1)
    rig = a_rig(tmp_path, tracker=tracker)

    await rig.start()
    with pytest.raises(type(failure)):
        await confirm_transitions(ALPHA, rig.tracker, rig.store, rig.time)

    assert (rig.attempt().state, rig.attempt().outcome_reason) == (
        AttemptState.PREPARING, TRANSITION_CONFIRMATION_PENDING
    )
    assert rig.engine.calls == []
    [failed] = logged(caplog, "session.tracker_action_failed")
    assert fields(failed, "project", "session", "attempt", "ticket", "error") == (
        "alpha",
        "ALPHA-10",
        "1",
        "ALPHA-10",
        str(AnswerLost("move", "timeout")),
    )


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (PeerUnavailable("jira", "HTTP 5xx"), "jira did not answer: HTTP 5xx"),
        (UnexpectedAnswer(500, []), str(UnexpectedAnswer(500, []))),
    ],
    ids=["tracker down", "unexpected answer"],
)
async def test_a_move_the_tracker_cannot_answer_waits_and_logs_why(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, failure: Exception, error: str
) -> None:
    class Down(ScriptedTracker):
        async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused:
            raise failure

    rig = a_rig(tmp_path, tracker=Down())

    await rig.start()

    assert (rig.attempt().state, rig.attempt().outcome_reason) == (
        AttemptState.PREPARING, TRANSITION_CONFIRMATION_PENDING
    )
    assert rig.engine.calls == []
    [failed] = logged(caplog, "session.tracker_action_failed")
    assert fields(failed, "project", "session", "attempt", "ticket", "error") == (
        "alpha",
        "ALPHA-10",
        "1",
        "ALPHA-10",
        error,
    )


async def test_pending_transition_is_confirmed_from_history_without_sending_it_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    class Unconfirmed(ScriptedTracker):
        async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused:
            raise TransitionUnconfirmed(str(ticket), transition.value)

    rig = a_rig(tmp_path, tracker=Unconfirmed())
    await rig.start()
    [warning] = logged(caplog, "session.tracker_action_failed")
    assert fields(warning, "project", "session", "attempt", "ticket", "error") == (
        "alpha", "ALPHA-10", "1", "ALPHA-10",
        'the transition "start" of "ALPHA-10" is not yet visible in Jira',
    )
    await confirm_transitions(ALPHA, rig.tracker, rig.store, rig.time)
    assert rig.attempt().outcome_reason == TRANSITION_ACCEPTED_PENDING
    assert rig.engine.calls == []

    await FakeTracker.move(rig.tracker, ALPHA_10, TransitionKey.START)
    writes = list(rig.tracker.written)
    await confirm_transitions(ALPHA, rig.tracker, rig.store, rig.time)

    attempt = rig.attempt()
    assert (attempt.state, attempt.outcome_reason, attempt.moved_state_entered_at) == (
        AttemptState.FAILED, "interrupted", NOW
    )
    assert attempt.pending_tracker_actions == ()
    assert rig.tracker.written == writes
    transitions = logged(caplog, "session.transition")
    assert fields(transitions[-1], "from", "to", "reason") == (
        "preparing", "failed", "interrupted"
    )
    assert rig.transitions()[-1].reason == "interrupted"


async def test_a_human_move_supersedes_an_uncertain_transition(tmp_path: Path) -> None:
    rig = a_rig(tmp_path, tracker=ScriptedTracker(lose_move=True))
    await rig.start()
    rig.tracker.now = NOW + timedelta(seconds=1)
    await FakeTracker.move(rig.tracker, ALPHA_10, TransitionKey.BLOCK)

    await confirm_transitions(ALPHA, rig.tracker, rig.store, rig.time)

    attempt = rig.attempt()
    assert (attempt.state, attempt.moved_state_entered_at, attempt.pending_tracker_actions) == (
        AttemptState.FAILED, None, ()
    )


async def test_a_ticket_the_tracker_does_not_know_is_not_requested(tmp_path: Path) -> None:
    rig = a_rig(tmp_path, status=None)

    with pytest.raises(UnknownTicket) as refused:
        await rig.start()

    assert (str(refused.value), refused.value.ticket) == (
        "the tracker does not know ALPHA-10",
        ALPHA_10,
    )
    assert (rig.store.attempts(ALPHA), rig.engine.calls) == ((), [])


async def test_a_second_active_attempt_of_the_milestone_is_refused_before_any_move(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path)
    rig.store.save_attempt(
        ALPHA, record(session=SessionId("ALPHA-11"), ticket=ALPHA_11, milestone=Milestone("M2"))
    )

    with pytest.raises(AttemptRefused):
        await rig.start()

    assert (rig.tracker.written, rig.engine.calls) == ([], [])


# --- the preconditions, checked again


async def test_a_precondition_failing_at_the_second_check_fails_the_attempt_naming_it(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, required_containers=("egress-proxy",))

    await rig.start()

    attempt = rig.attempt()
    assert (attempt.state, attempt.outcome_reason) == (
        AttemptState.FAILED,
        "preparation failed: precondition failed: egress-proxy",
    )
    assert rig.transitions()[-1] == transition(
        3,
        AttemptState.PREPARING,
        AttemptState.FAILED,
        "preparation failed: precondition failed: egress-proxy",
    )
    assert (rig.engine.calls, rig.tracker.written) == ([], [])


async def test_an_engine_that_stops_answering_fails_the_attempt_on_its_precondition(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, engine=HeldFollow(unreachable=True))

    await rig.start()

    assert rig.attempt().outcome_reason == (
        "preparation failed: precondition failed: engine_unreachable"
    )
    assert rig.tracker.written == []


async def test_the_required_containers_running_let_the_start_go_on(tmp_path: Path) -> None:
    engine = HeldFollow(running_names={"egress-proxy"})
    rig = a_rig(tmp_path, engine=engine, required_containers=("egress-proxy",))

    await rig.start()

    assert rig.attempt().state is AttemptState.RUNNING
    await rig.finish()


# --- the maintenance steps


def steps_of(*names: str) -> dict[str, Maintenance]:
    return {name: Maintenance(image=f"{name}-image", argv=(name, "{ticket}")) for name in names}


async def test_two_maintenance_steps_run_in_order_in_their_own_containers(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, maintenance=steps_of("save", "reset"))

    await rig.start(ticket_start(prepare=("save", "reset")))

    assert [(spec.image, spec.argv, spec.container.role) for spec in rig.engine.maintenance] == [
        ("save-image", ("save", "ALPHA-10"), ContainerRole.MAINTENANCE),
        ("reset-image", ("reset", "ALPHA-10"), ContainerRole.MAINTENANCE),
    ]
    assert rig.engine.calls == ["run maintenance", "run maintenance", "start runner"]
    assert rig.attempt().state is AttemptState.RUNNING
    await rig.finish()


async def test_a_failing_first_maintenance_step_stops_the_others_and_keeps_its_log(
    tmp_path: Path,
) -> None:
    engine = HeldFollow(maintenance_exit_codes=[1], maintenance_output="git: not a repository\n")
    rig = a_rig(tmp_path, engine=engine, maintenance=steps_of("save", "reset"))

    await rig.start(ticket_start(prepare=("save", "reset")))

    attempt = rig.attempt()
    assert (attempt.state, attempt.outcome_reason, attempt.moved_state_entered_at) == (
        AttemptState.FAILED,
        "preparation failed: the maintenance step save exited with code 1",
        NOW,
    )
    assert [spec.image for spec in rig.engine.maintenance] == ["save-image"]
    assert rig.engine.calls == ["run maintenance"]
    assert sorted(path.name for path in rig.directory.iterdir()) == ["save.log"]
    assert (rig.directory / "save.log").read_text() == "git: not a repository\n"


async def test_the_entry_of_the_move_is_stored_before_the_maintenance_steps_run(
    tmp_path: Path,
) -> None:
    engine = HeldFollow()
    rig = a_rig(tmp_path, engine=engine, maintenance=steps_of("save"))
    seen: list[tuple[AttemptState, object]] = []

    def look() -> None:
        stored = rig.attempt()
        seen.append((stored.state, stored.moved_state_entered_at))

    engine.on_maintenance = look

    await rig.start(ticket_start(prepare=("save",)))

    assert seen == [(AttemptState.PREPARING, NOW)]
    await rig.finish()


async def test_a_publishing_start_goes_straight_to_the_maintenance_steps(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, status=None, maintenance={"save": Maintenance(image="save")})
    publishing = a_start(
        rule="milestone.publish",
        reason="M2 is delivered",
        situation=Situation.PUBLISH_MILESTONE,
        ticket=None,
        session=SessionId("alpha-m2-publish"),
        argv=("/publish-milestone", "M2"),
        prepare=("save",),
        tracker_actions=(),
    )

    await rig.start(publishing)

    [stored] = rig.store.attempts(ALPHA)
    assert stored == PublishingAttempt(
        session=SessionId("alpha-m2-publish"),
        attempt=Attempt(1),
        milestone=Milestone("M2"),
        state=AttemptState.RUNNING,
        requested_at=NOW,
        profile="implement",
        image="agent-runner",
        argv=("/publish-milestone", "M2"),
        started_at=NOW,
        container_id="runner-alpha-m2-publish",
    )
    assert (rig.tracker.written, rig.tracker.reads) == ([], [])
    assert rig.engine.calls == ["run maintenance", "start runner"]
    await rig.finish()


async def test_a_maintenance_step_that_cannot_run_fails_the_attempt_and_logs_why(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(
        tmp_path,
        engine=FailingEngine(failing="run_maintenance"),
        maintenance=steps_of("save"),
    )

    await rig.start(ticket_start(prepare=("save",)))

    attempt = rig.attempt()
    assert (attempt.state, attempt.outcome_reason) == (
        AttemptState.FAILED,
        "preparation failed: the maintenance step save could not run: the engine went away",
    )
    [failed] = logged(caplog, "session.step_failed")
    assert (failed.levelno, fields(failed, "project", "session", "attempt", "step", "error")) == (
        logging.WARNING,
        ("alpha", "ALPHA-10", "1", "save", "the engine went away"),
    )


# --- the containers


async def test_a_runner_the_engine_refuses_fails_the_attempt_and_leaves_the_existing_one_alone(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path)
    await rig.engine.start(runner_spec(a_request()))
    existing = list(rig.engine.started)

    await rig.start()

    reason = "start refused: a runner container of the session ALPHA-10 already exists"
    attempt = rig.attempt()
    assert (attempt.state, attempt.outcome_reason, attempt.container_id) == (
        AttemptState.FAILED,
        reason,
        None,
    )
    assert rig.transitions()[-2:] == (
        transition(3, AttemptState.PREPARING, AttemptState.STARTING, "preparation succeeded"),
        transition(4, AttemptState.STARTING, AttemptState.FAILED, reason),
    )
    assert (rig.engine.started, rig.engine.stopped, rig.engine.removed) == (existing, [], [])


async def test_an_engine_that_fails_to_start_the_runner_fails_the_attempt_and_logs_why(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path, engine=FailingEngine(failing="start"))

    await rig.start()

    attempt = rig.attempt()
    assert (attempt.state, attempt.outcome_reason) == (
        AttemptState.FAILED,
        "start failed: the engine went away",
    )
    [failed] = logged(caplog, "session.start_failed")
    assert (failed.levelno, fields(failed, "project", "session", "attempt", "error")) == (
        logging.WARNING,
        ("alpha", "ALPHA-10", "1", "the engine went away"),
    )


async def test_a_cancelled_start_of_the_runner_is_not_caught_and_leaves_the_attempt_starting(
    tmp_path: Path,
) -> None:
    rig = a_rig(tmp_path, engine=FailingEngine(failing="start_cancelled"))

    with pytest.raises(asyncio.CancelledError):
        await rig.start()

    assert rig.attempt().state is AttemptState.STARTING


async def test_a_maintenance_step_cancelled_is_not_caught_and_leaves_the_attempt_preparing(
    tmp_path: Path,
) -> None:
    rig = a_rig(
        tmp_path,
        engine=FailingEngine(failing="run_maintenance_cancelled"),
        maintenance=steps_of("save"),
    )

    with pytest.raises(asyncio.CancelledError):
        await rig.start(ticket_start(prepare=("save",)))

    assert rig.attempt().state is AttemptState.PREPARING


@pytest.mark.parametrize("cause", [StopCause.TIMEOUT, StopCause.OPERATOR])
async def test_a_stop_during_the_follow_survives_the_collection_of_the_attempt(
    tmp_path: Path, cause: StopCause
) -> None:
    rig = a_rig(tmp_path)
    await rig.start()

    await rig.steps.stop(
        ALPHA,
        StopSession(
            rule="session.stop",
            reason="ALPHA-10-a1 ran 3h",
            session=SESSION,
            attempt=Attempt(1),
            cause=cause,
        ),
    )
    await rig.finish()

    attempt = rig.attempt()
    assert (attempt.state, attempt.stop_cause) == (AttemptState.COLLECTING, cause)


async def test_the_attempt_records_the_time_each_change_was_made(tmp_path: Path) -> None:
    rig = a_rig(tmp_path, status="Blocked")
    rig.time.set(NOW + timedelta(minutes=5))

    await rig.start()

    attempt = rig.attempt()
    assert (attempt.requested_at, attempt.ended_at) == (NOW + timedelta(minutes=5),) * 2
    assert {t.at for t in rig.transitions()} == {NOW + timedelta(minutes=5)}
