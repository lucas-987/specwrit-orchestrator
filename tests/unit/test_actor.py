import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.errors import AnswerLost, ConflictingUpdate
from orchestrator.core.model.attempts import (
    AttemptRecord,
    AttemptState,
    Situation,
    StopCause,
    TicketSituation,
)
from orchestrator.core.model.decision import (
    Action,
    Decision,
    DropPending,
    EligibilityRule,
    EndPause,
    HoldTicket,
    MilestonePhase,
    Notify,
    PauseProject,
    ReapplyStep,
    RecordOutcome,
    ReleaseHold,
    Severity,
    StopSession,
)
from orchestrator.core.model.output import ParsedOutput
from orchestrator.core.model.snapshot import (
    Hold,
    HoldReason,
    Pause,
    PauseCause,
    Ticket,
)
from orchestrator.core.model.tracker_actions import (
    CommentKind,
    Moved,
    MoveTicket,
    PostComment,
    Posted,
    Refused,
    TrackerAction,
)
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.ports.store import (
    AttemptTransition,
    NoSuchAttempt,
    NotificationPayload,
    OutboxEntry,
)
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.core.rules.decide import decide
from orchestrator.execution.actor import Actor
from orchestrator.observation.observer import ObservedProject, Observer
from support.configs import a_project_config
from support.fakes import (
    CommentMade,
    FakeCodeHost,
    FakeEngine,
    FakeStore,
    FakeTracker,
    ManualTime,
    MoveMade,
)
from support.fakes.tracker import STATE_OF_STATUS
from support.records import (
    ALPHA,
    ALPHA_10,
    ALPHA_11,
    BLOCK,
    COMMENT,
    NOW,
    SESSION,
    SUBMIT,
    record,
)
from support.steps import a_steps

LATER = NOW + timedelta(hours=2)
LATEST = NOW + timedelta(hours=5)
ENTERED = NOW - timedelta(days=1)
ELEVEN = SessionId("ALPHA-11")
M1 = Milestone("M1")
M2 = Milestone("M2")
SUBMIT_ELEVEN = MoveTicket(ticket=ALPHA_11, transition=TransitionKey.SUBMIT)

type Failure = Exception | Refused


@dataclass
class ScriptedTracker(FakeTracker):
    """`move_fails` and `comment_fails` make a move or a comment fail the way they say;
    `before_call` runs when a call arrives, before it is answered; `comment_calls` lists every
    comment asked, answered or not."""

    move_fails: dict[TicketKey, Failure] = field(default_factory=dict)
    comment_fails: dict[TicketKey, Failure] = field(default_factory=dict)
    before_call: Callable[[], None] = lambda: None
    comment_calls: list[tuple[TicketKey, str]] = field(default_factory=list)

    async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused:
        self.before_call()
        failure = self.move_fails.get(ticket)
        if failure is None:
            return await super().move(ticket, transition)
        if isinstance(failure, Exception):
            raise failure
        return failure

    async def comment(self, issue: TicketKey, text: str) -> Posted | Refused:
        self.before_call()
        self.comment_calls.append((issue, text))
        failure = self.comment_fails.get(issue)
        if failure is None:
            return await super().comment(issue, text)
        if isinstance(failure, Exception):
            raise failure
        return failure


FAILURES = [
    pytest.param(PeerUnavailable("jira", "HTTP 5xx"), "jira did not answer: HTTP 5xx", id="down"),
    pytest.param(
        AnswerLost("move", "timeout"),
        "the answer of Jira to move was lost (timeout): it may have been applied",
        id="answer lost",
    ),
    pytest.param(
        ConflictingUpdate("the move"),
        "Jira answered 409 to the move: the update conflicts with another",
        id="conflict",
    ),
]


COMMENT_FAILURES = [
    *FAILURES,
    pytest.param(
        PeerUnavailable("jira", "HTTP 401"),
        "jira did not answer: HTTP 401",
        id="authentication error",
    ),
]


def tracker_with(
    *issues: tuple[TicketKey, str],
    move_fails: dict[TicketKey, Failure] | None = None,
    comment_fails: dict[TicketKey, Failure] | None = None,
    before_call: Callable[[], None] = lambda: None,
    milestones_of: dict[str, list[TrackedMilestone]] | None = None,
) -> ScriptedTracker:
    tracker = ScriptedTracker(
        move_fails=move_fails or {},
        comment_fails=comment_fails or {},
        before_call=before_call,
        milestones_of=milestones_of or {},
    )
    for key, status in issues:
        tracker.add_issue(key, status, ENTERED)
    return tracker


def collecting(
    session: SessionId = SESSION,
    number: int = 1,
    ticket: TicketKey = ALPHA_10,
    milestone: Milestone = M1,
    situation: TicketSituation = Situation.START_TICKET,
) -> AttemptRecord:
    return replace(
        record(
            number=number,
            session=session,
            ticket=ticket,
            milestone=milestone,
            situation=situation,
            state=AttemptState.COLLECTING,
        ),
        ended_at=NOW,
    )


def delivered(
    pending: tuple[TrackerAction, ...],
    session: SessionId = SESSION,
    number: int = 1,
    ticket: TicketKey = ALPHA_10,
    milestone: Milestone = M1,
) -> AttemptRecord:
    return replace(
        collecting(session, number, ticket, milestone),
        state=AttemptState.DELIVERED,
        outcome_reason="ALPHA-10-a1 ended delivered",
        pending_tracker_actions=pending,
    )


def stored(*records: AttemptRecord) -> FakeStore:
    store = FakeStore()
    for one in records:
        store.save_attempt(ALPHA, one)
    return store


def an_actor(
    tracker: FakeTracker | None = None,
    store: FakeStore | None = None,
    clock: ManualTime | None = None,
) -> Actor:
    store = store or FakeStore()
    clock = clock or ManualTime()
    return Actor(
        tracker=tracker or FakeTracker(),
        store=store,
        clock=clock,
        sessions=a_steps(store=store, clock=clock),
    )


async def act(actor: Actor, *actions: Action) -> None:
    await actor.act(ALPHA, Decision(actions=actions, phases={}))


def outcome(
    pending: tuple[TrackerAction, ...],
    state: AttemptState = AttemptState.DELIVERED,
    reason: str = "ALPHA-10-a1 ended delivered",
    session: SessionId = SESSION,
    ticket: TicketKey = ALPHA_10,
) -> RecordOutcome:
    return RecordOutcome(
        rule="attempt.collect",
        reason=reason,
        ticket=ticket,
        session=session,
        attempt=Attempt(1),
        outcome=state,
        tracker_actions=pending,
    )


def reapply(
    action: TrackerAction,
    session: SessionId = SESSION,
    reason: str = "still owed",
    attempt: int = 1,
) -> ReapplyStep:
    return ReapplyStep(
        rule="tracker.reapply",
        reason=reason,
        action=action,
        session=session,
        attempt=Attempt(attempt),
    )


def notify(
    event: str = "ticket.held", subject: str = "alpha:ALPHA-10", **changes: object
) -> Notify:
    fields: dict[str, object] = {
        "rule": event,
        "reason": "because",
        "event": event,
        "severity": Severity.WARNING,
        "subject": subject,
        "one_time": False,
    }
    return Notify(**(fields | changes))  # type: ignore[arg-type]


def logged(caplog: pytest.LogCaptureFixture, event: str) -> list[logging.LogRecord]:
    """The records of `event`, each of which carries its name in its `event` field too."""
    found = [r for r in caplog.records if r.getMessage() == event]
    assert [getattr(r, "event", None) for r in found] == [event] * len(found)
    return found


def fields(record_: logging.LogRecord, *names: str) -> tuple[object, ...]:
    return tuple(getattr(record_, name) for name in names)


@pytest.fixture(autouse=True)
def capture_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="orchestrator.execution")


# --- an outcome and its tracker actions


async def test_a_delivered_outcome_makes_its_actions_in_order_and_leaves_nothing_pending() -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"))
    started = collecting(situation=Situation.ADDRESS_REVIEW)
    store = stored(started)

    await act(an_actor(tracker, store), outcome((SUBMIT, COMMENT)))

    assert tracker.written == [
        MoveMade(ALPHA_10, TransitionKey.SUBMIT, sent=True),
        CommentMade(ALPHA_10, "Changes addressed"),
    ]
    assert store.attempts(ALPHA) == (
        replace(
            started, state=AttemptState.DELIVERED, outcome_reason="ALPHA-10-a1 ended delivered"
        ),
    )


async def test_an_outcome_and_its_actions_are_stored_before_the_first_is_sent() -> None:
    store = stored(collecting())
    seen: list[tuple[AttemptState, tuple[TrackerAction, ...]]] = []

    def look() -> None:
        [attempt] = store.attempts(ALPHA)
        seen.append((attempt.state, attempt.pending_tracker_actions))

    tracker = tracker_with((ALPHA_10, "In Progress"), before_call=look)

    await act(an_actor(tracker, store), outcome((SUBMIT, COMMENT)))

    assert seen == [
        (AttemptState.DELIVERED, (SUBMIT, COMMENT)),
        (AttemptState.DELIVERED, (COMMENT,)),
    ]


@pytest.mark.parametrize("state", [AttemptState.HANDED_TO_HUMAN, AttemptState.FAILED])
async def test_an_outcome_is_stored_whatever_its_state(state: AttemptState) -> None:
    started = collecting()
    store = stored(started)

    await act(an_actor(store=store), outcome((), state=state))

    assert store.attempts(ALPHA) == (
        replace(started, state=state, outcome_reason="ALPHA-10-a1 ended delivered"),
    )


async def test_an_outcome_is_recorded_as_a_transition_of_the_attempt() -> None:
    clock = ManualTime()
    store = stored(collecting())
    store.record_transition(
        SESSION, Attempt(1), AttemptState.COLLECTING, clock.now(), "container exited"
    )
    clock.advance(timedelta(minutes=3))

    await act(an_actor(store=store, clock=clock), outcome((), reason="ALPHA-10-a1 ended failed"))

    assert store.transitions(SESSION, Attempt(1))[1:] == (
        AttemptTransition(
            attempt_id="ALPHA-10-a1",
            seq=2,
            from_state=AttemptState.COLLECTING,
            to_state=AttemptState.DELIVERED,
            at=clock.now(),
            reason="ALPHA-10-a1 ended failed",
        ),
    )


async def test_an_outcome_is_logged_as_a_session_transition(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = stored(collecting())

    await act(an_actor(store=store), outcome((), state=AttemptState.HANDED_TO_HUMAN))

    assert [
        fields(r, "project", "session", "attempt", "from", "to", "reason")
        for r in logged(caplog, "session.transition")
    ] == [
        ("alpha", "ALPHA-10", "1", "collecting", "handed_to_human", "ALPHA-10-a1 ended delivered")
    ]


async def test_an_outcome_of_an_attempt_the_store_does_not_hold_is_refused() -> None:
    with pytest.raises(NoSuchAttempt) as refused:
        await act(an_actor(), outcome((SUBMIT,)))

    assert str(refused.value) == "no attempt 1 of the session ALPHA-10"


async def test_the_outcome_is_stored_on_the_attempt_it_names_among_several() -> None:
    first = delivered(())
    second = collecting(session=ELEVEN, ticket=ALPHA_11, milestone=M2)
    store = stored(first, second)

    await act(an_actor(store=store), outcome((), session=ELEVEN, ticket=ALPHA_11))

    assert store.attempts(ALPHA) == (
        first,
        replace(
            second,
            state=AttemptState.DELIVERED,
            outcome_reason="ALPHA-10-a1 ended delivered",
        ),
    )


async def test_a_comment_the_tracker_refuses_stays_pending_alone(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"), comment_fails={ALPHA_10: Refused()})
    store = stored(collecting())

    await act(an_actor(tracker, store), outcome((SUBMIT, COMMENT)))

    assert tracker.written == [MoveMade(ALPHA_10, TransitionKey.SUBMIT, sent=True)]
    assert store.attempts(ALPHA) == (delivered((replace(COMMENT, refusals=1),)),)
    assert [
        (r.levelno, fields(r, "ticket", "error")) for r in logged(caplog, "tracker.action_pending")
    ] == [(logging.WARNING, ("ALPHA-10", "the tracker refused the call"))]


async def test_a_comment_refused_keeps_the_status_of_the_refusal() -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"), comment_fails={ALPHA_10: Refused(status=403)})
    store = stored(collecting())

    await act(an_actor(tracker, store), outcome((SUBMIT, COMMENT)))

    assert store.attempts(ALPHA) == (delivered((replace(COMMENT, refusals=1, last_refusal=403),)),)


async def test_a_reapplied_comment_refused_again_adds_one_refusal_and_takes_the_new_status() -> (
    None
):
    before = replace(COMMENT, refusals=2, last_refusal=403)
    tracker = tracker_with((ALPHA_10, "In Progress"), comment_fails={ALPHA_10: Refused(status=404)})
    store = stored(delivered((before,)))

    await act(an_actor(tracker, store), reapply(before))

    assert store.attempts(ALPHA) == (delivered((replace(COMMENT, refusals=3, last_refusal=404),)),)


@pytest.mark.parametrize(("failure", "error"), FAILURES)
async def test_a_move_that_fails_stays_pending_with_the_comment_after_it(
    failure: Failure, error: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"), move_fails={ALPHA_10: failure})
    store = stored(collecting())

    await act(an_actor(tracker, store), outcome((SUBMIT, COMMENT)))

    assert tracker.written == []
    assert store.attempts(ALPHA) == (delivered((SUBMIT, COMMENT)),)
    assert [
        (r.levelno, fields(r, "project", "session", "attempt", "ticket", "error"))
        for r in logged(caplog, "tracker.action_pending")
    ] == [(logging.WARNING, ("alpha", "ALPHA-10", "1", "ALPHA-10", error))]


async def test_a_move_the_tracker_refuses_stays_pending_with_one_refusal_and_the_comment_after_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"), move_fails={ALPHA_10: Refused()})
    store = stored(collecting())

    await act(an_actor(tracker, store), outcome((SUBMIT, COMMENT)))

    assert tracker.written == []
    assert store.attempts(ALPHA) == (delivered((replace(SUBMIT, refusals=1), COMMENT)),)
    assert [
        (r.levelno, fields(r, "project", "session", "attempt", "ticket", "error"))
        for r in logged(caplog, "tracker.action_pending")
    ] == [(logging.WARNING, ("alpha", "ALPHA-10", "1", "ALPHA-10", "the tracker refused the call"))]


async def test_a_reapplied_move_the_tracker_refuses_again_adds_one_refusal() -> None:
    twice = replace(SUBMIT, refusals=2)
    tracker = tracker_with((ALPHA_10, "In Progress"), move_fails={ALPHA_10: Refused()})
    store = stored(delivered((twice,)))

    await act(an_actor(tracker, store), reapply(twice))

    assert store.attempts(ALPHA) == (delivered((replace(SUBMIT, refusals=3),)),)


async def test_a_move_refused_then_made_leaves_nothing_pending() -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"), move_fails={ALPHA_10: Refused()})
    store = stored(delivered((SUBMIT,)))
    actor = an_actor(tracker, store)
    await act(actor, reapply(SUBMIT))

    tracker.move_fails = {}
    await act(actor, reapply(replace(SUBMIT, refusals=1)))

    assert store.attempts(ALPHA) == (delivered(()),)
    assert tracker.written == [MoveMade(ALPHA_10, TransitionKey.SUBMIT, sent=True)]


@pytest.mark.parametrize(
    ("failure", "before", "after"),
    [
        pytest.param(Refused(), 0, 1, id="refused first"),
        pytest.param(PeerUnavailable("jira", "timeout"), 1, 1, id="did not answer"),
        pytest.param(Refused(), 1, 2, id="refused again"),
        pytest.param(ConflictingUpdate("the move"), 2, 2, id="conflict"),
        pytest.param(AnswerLost("move", "timeout"), 2, 2, id="answer lost"),
        pytest.param(Refused(), 2, 3, id="refused after the others"),
    ],
)
async def test_a_reapplied_move_adds_one_refusal_only_when_the_tracker_refuses_it(
    failure: Failure, before: int, after: int
) -> None:
    move = replace(SUBMIT, refusals=before)
    tracker = tracker_with((ALPHA_10, "In Progress"), move_fails={ALPHA_10: failure})
    store = stored(delivered((move,)))

    await act(an_actor(tracker, store), reapply(move))

    assert store.attempts(ALPHA) == (delivered((replace(SUBMIT, refusals=after),)),)


async def test_the_refusals_of_two_pending_moves_of_two_attempts_are_counted_apart() -> None:
    tracker = tracker_with(
        (ALPHA_10, "In Progress"),
        (ALPHA_11, "In Progress"),
        move_fails={ALPHA_10: Refused(), ALPHA_11: Refused()},
    )
    store = stored(
        delivered((SUBMIT,)),
        delivered((SUBMIT_ELEVEN,), session=ELEVEN, ticket=ALPHA_11, milestone=M2),
    )

    await act(an_actor(tracker, store), reapply(SUBMIT), reapply(SUBMIT_ELEVEN, session=ELEVEN))
    tracker.move_fails = {ALPHA_11: Refused()}
    await act(
        an_actor(tracker, store),
        reapply(replace(SUBMIT, refusals=1)),
        reapply(replace(SUBMIT_ELEVEN, refusals=1), session=ELEVEN),
    )

    assert store.attempts(ALPHA) == (
        delivered(()),
        delivered(
            (replace(SUBMIT_ELEVEN, refusals=2),), session=ELEVEN, ticket=ALPHA_11, milestone=M2
        ),
    )


async def test_a_move_not_sent_because_the_one_before_it_failed_is_not_counted() -> None:
    first = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.BLOCK)
    tracker = tracker_with((ALPHA_10, "In Progress"), move_fails={ALPHA_10: Refused()})
    store = stored(delivered((first, SUBMIT)))

    await act(an_actor(tracker, store), reapply(first), reapply(SUBMIT))

    assert store.attempts(ALPHA) == (delivered((replace(first, refusals=1), SUBMIT)),)


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        pytest.param(
            PeerUnavailable("jira", "HTTP 5xx"), "jira did not answer: HTTP 5xx", id="down"
        ),
        pytest.param(
            AnswerLost("comment", "timeout"),
            "the answer of Jira to comment was lost (timeout): it may have been applied",
            id="answer lost",
        ),
    ],
)
async def test_a_comment_that_fails_by_exception_stays_pending_after_its_move_was_made(
    failure: Failure, error: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"), comment_fails={ALPHA_10: failure})
    store = stored(collecting())

    await act(an_actor(tracker, store), outcome((SUBMIT, COMMENT)))

    assert tracker.written == [MoveMade(ALPHA_10, TransitionKey.SUBMIT, sent=True)]
    assert store.attempts(ALPHA) == (delivered((COMMENT,)),)
    assert [
        (r.levelno, fields(r, "project", "session", "attempt", "ticket", "error"))
        for r in logged(caplog, "tracker.action_pending")
    ] == [(logging.WARNING, ("alpha", "ALPHA-10", "1", "ALPHA-10", error))]


async def test_a_failure_of_the_first_attempt_of_a_session_does_not_block_its_second(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tracker = tracker_with(
        (ALPHA_10, "In Progress"), move_fails={ALPHA_10: PeerUnavailable("jira", "timeout")}
    )
    store = stored(delivered((SUBMIT,)), delivered((COMMENT,), number=2))

    await act(an_actor(tracker, store), reapply(SUBMIT), reapply(COMMENT, attempt=2))

    assert tracker.written == [CommentMade(ALPHA_10, "Changes addressed")]
    assert store.attempts(ALPHA) == (delivered((SUBMIT,)), delivered((), number=2))
    assert [
        (r.levelno, fields(r, "project", "session", "attempt", "ticket", "error"))
        for r in logged(caplog, "tracker.action_pending")
    ] == [(logging.WARNING, ("alpha", "ALPHA-10", "1", "ALPHA-10", "jira did not answer: timeout"))]


async def test_a_comment_posted_on_the_milestone_issue_is_removed_once_made() -> None:
    issue = TicketKey("ALPHA-1")
    links = PostComment(
        issue=issue, kind=CommentKind.PULL_REQUEST_LINKS, text="Pull requests of M1:"
    )
    tracker = tracker_with((issue, "In Progress"))
    store = stored(collecting())

    await act(an_actor(tracker, store), outcome((links,)))

    assert tracker.written == [CommentMade(issue, "Pull requests of M1:")]
    assert store.attempts(ALPHA) == (delivered(()),)


# --- re-applying pending actions


async def test_a_reapplied_action_is_removed_from_its_record_once_made() -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"))
    store = stored(delivered((SUBMIT, COMMENT)))

    await act(an_actor(tracker, store), reapply(SUBMIT))

    assert tracker.written == [MoveMade(ALPHA_10, TransitionKey.SUBMIT, sent=True)]
    assert store.attempts(ALPHA) == (delivered((COMMENT,)),)


async def test_two_reapplied_actions_are_made_in_order_and_leave_nothing_pending() -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"))
    store = stored(delivered((SUBMIT, COMMENT)))

    await act(an_actor(tracker, store), reapply(SUBMIT), reapply(COMMENT))

    assert tracker.written == [
        MoveMade(ALPHA_10, TransitionKey.SUBMIT, sent=True),
        CommentMade(ALPHA_10, "Changes addressed"),
    ]
    assert store.attempts(ALPHA) == (delivered(()),)


async def test_a_reapplied_comment_is_not_sent_after_a_reapplied_move_that_failed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    failure = PeerUnavailable("jira", "timeout")
    tracker = tracker_with((ALPHA_10, "In Progress"), move_fails={ALPHA_10: failure})
    store = stored(delivered((SUBMIT, COMMENT)))

    await act(an_actor(tracker, store), reapply(SUBMIT), reapply(COMMENT))

    assert tracker.written == []
    assert store.attempts(ALPHA) == (delivered((SUBMIT, COMMENT)),)
    assert [
        (r.levelno, fields(r, "project", "session", "attempt", "ticket", "error"))
        for r in logged(caplog, "tracker.action_pending")
    ] == [(logging.WARNING, ("alpha", "ALPHA-10", "1", "ALPHA-10", "jira did not answer: timeout"))]


async def test_a_failed_action_does_not_stop_another_attempt_nor_what_follows_it() -> None:
    other = delivered((SUBMIT_ELEVEN,), session=ELEVEN, ticket=ALPHA_11, milestone=M2)
    tracker = tracker_with(
        (ALPHA_10, "In Progress"),
        (ALPHA_11, "In Progress"),
        move_fails={ALPHA_10: PeerUnavailable("jira", "timeout")},
    )
    store = stored(delivered((SUBMIT, COMMENT)), other)
    hold = HoldTicket(
        rule="ticket.hold",
        reason="out of budget",
        ticket=ALPHA_10,
        hold=HoldReason.BUDGET_EXHAUSTED,
        state_entered_at=ENTERED,
    )

    await act(
        an_actor(tracker, store),
        reapply(SUBMIT),
        reapply(COMMENT),
        reapply(SUBMIT_ELEVEN, session=ELEVEN),
        hold,
        notify("ticket.held"),
    )

    assert tracker.written == [MoveMade(ALPHA_11, TransitionKey.SUBMIT, sent=True)]
    assert store.attempts(ALPHA) == (
        delivered((SUBMIT, COMMENT)),
        delivered((), ELEVEN, 1, ALPHA_11, M2),
    )
    assert store.holds(ALPHA) == (
        Hold(
            ticket=ALPHA_10,
            reason=HoldReason.BUDGET_EXHAUSTED,
            held_at=NOW,
            held_state_entered_at=ENTERED,
        ),
    )
    assert store.unsent() == (
        OutboxEntry(
            id=1,
            event="ticket.held",
            subject="alpha:ALPHA-10",
            severity=Severity.WARNING,
            payload=NotificationPayload("because"),
            created_at=NOW,
        ),
    )


# --- dropping pending actions


async def test_a_dropped_action_made_already_is_removed_alone_without_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tracker = tracker_with((ALPHA_10, "In Review"))
    store = stored(delivered((SUBMIT, COMMENT)))

    await act(
        an_actor(tracker, store),
        DropPending(
            rule="tracker.action_made",
            reason="the transition is already made",
            session=SESSION,
            attempt=Attempt(1),
            dropped=(SUBMIT,),
        ),
    )

    assert tracker.written == []
    assert store.attempts(ALPHA) == (delivered((COMMENT,)),)
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


async def test_a_comment_dropped_for_its_refusals_is_removed_and_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    refused = PostComment(
        issue=ALPHA_10,
        kind=CommentKind.REVIEW_REPLIES,
        text="Changes addressed — see the pull request replies",
        refusals=3,
        last_refusal=403,
    )
    other = PostComment(issue=ALPHA_11, kind=CommentKind.RESUMED, text="Other")
    store = stored(delivered((refused, other)))

    await act(
        an_actor(store=store),
        DropPending(
            rule="tracker.comment_refused",
            reason="the tracker refused the comment",
            session=SESSION,
            attempt=Attempt(1),
            dropped=(refused,),
        ),
    )

    assert store.attempts(ALPHA) == (delivered((other,)),)
    assert [
        (r.levelno, fields(r, "project", "issue", "kind", "refusals", "last_refusal"))
        for r in logged(caplog, "tracker.action_dropped")
    ] == [(logging.WARNING, ("alpha", "ALPHA-10", "review_replies", 3, 403))]


@pytest.mark.parametrize(
    "kind",
    [CommentKind.REVIEW_REPLIES, CommentKind.PULL_REQUEST_LINKS],
    ids=["review replies", "pull request links"],
)
async def test_the_log_of_a_dropped_comment_names_its_kind(
    kind: CommentKind, caplog: pytest.LogCaptureFixture
) -> None:
    refused = PostComment(issue=ALPHA_10, kind=kind, text="Any text", refusals=3)
    store = stored(delivered((refused,)))

    await act(
        an_actor(store=store),
        DropPending(
            rule="tracker.comment_refused",
            reason="the tracker refused the comment",
            session=SESSION,
            attempt=Attempt(1),
            dropped=(refused,),
        ),
    )

    assert [
        fields(r, "kind", "last_refusal") for r in logged(caplog, "tracker.action_dropped")
    ] == [(kind, None)]


async def test_a_superseded_drop_of_nothing_removes_and_warns_of_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = stored(delivered((COMMENT,)))

    await act(
        an_actor(store=store),
        DropPending(
            rule="tracker.action_superseded",
            reason="overtaken",
            session=SESSION,
            attempt=Attempt(1),
            dropped=(),
        ),
    )

    assert store.attempts(ALPHA) == (delivered((COMMENT,)),)
    assert logged(caplog, "tracker.action_superseded") == []


async def test_a_superseded_move_is_dropped_with_the_actions_after_it_and_warned(
    caplog: pytest.LogCaptureFixture,
) -> None:
    other = TicketKey("ALPHA-12")
    kept = PostComment(issue=other, kind=CommentKind.RESUMED, text="Other")
    tracker = tracker_with((ALPHA_10, "Ready"))
    store = stored(delivered((BLOCK, COMMENT, kept)))

    await act(
        an_actor(tracker, store),
        DropPending(
            rule="tracker.action_superseded",
            reason="the transition is overtaken",
            session=SESSION,
            attempt=Attempt(1),
            dropped=(BLOCK, COMMENT),
        ),
    )

    assert tracker.written == []
    assert store.attempts(ALPHA) == (delivered((kept,)),)
    assert [
        (r.levelno, fields(r, "project", "session", "attempt", "ticket", "transition", "reason"))
        for r in logged(caplog, "tracker.action_superseded")
    ] == [
        (
            logging.WARNING,
            ("alpha", "ALPHA-10", "1", "ALPHA-10", "block", "the transition is overtaken"),
        )
    ]


async def test_a_superseded_drop_that_starts_with_a_comment_names_no_transition(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = stored(delivered((COMMENT,)))

    await act(
        an_actor(store=store),
        DropPending(
            rule="tracker.action_superseded",
            reason="overtaken",
            session=SESSION,
            attempt=Attempt(1),
            dropped=(COMMENT,),
        ),
    )

    assert [
        fields(r, "ticket", "transition") for r in logged(caplog, "tracker.action_superseded")
    ] == [("ALPHA-10", None)]


# --- logs


async def test_a_move_made_is_logged_with_the_states_it_leads_from_and_to(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"))

    await act(an_actor(tracker, stored(delivered((SUBMIT,)))), reapply(SUBMIT))

    assert [
        (r.levelno, fields(r, "project", "ticket", "transition", "from", "to"))
        for r in logged(caplog, "ticket.transitioned")
    ] == [
        (
            logging.INFO,
            ("alpha", "ALPHA-10", "submit", "being_worked", "awaiting_review"),
        )
    ]


async def test_a_comment_made_is_not_logged_as_a_transition(
    caplog: pytest.LogCaptureFixture,
) -> None:
    tracker = tracker_with((ALPHA_10, "In Progress"))

    await act(an_actor(tracker, stored(delivered((COMMENT,)))), reapply(COMMENT))

    assert logged(caplog, "ticket.transitioned") == []


async def test_one_decision_made_is_logged_per_action_with_its_rule_and_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stop = StopSession(
        rule="session.timeout",
        reason="ALPHA-10-a1 ran 3h",
        session=SESSION,
        attempt=Attempt(1),
        cause=StopCause.TIMEOUT,
    )
    end = EndPause(rule="project.resume", reason="the pause has passed")
    told = notify("ticket.held", rule="ticket.held", reason="orphan")

    await act(an_actor(store=stored(collecting())), end, stop, told)

    assert [
        (r.levelno, fields(r, "project", "rule", "reason")) for r in logged(caplog, "decision.made")
    ] == [
        (logging.INFO, ("alpha", "project.resume", "the pause has passed")),
        (logging.INFO, ("alpha", "session.timeout", "ALPHA-10-a1 ran 3h")),
        (logging.INFO, ("alpha", "ticket.held", "orphan")),
    ]


# --- holds and pauses


def hold_ticket(ticket: TicketKey = ALPHA_10) -> HoldTicket:
    return HoldTicket(
        rule="ticket.hold",
        reason="out of budget",
        ticket=ticket,
        hold=HoldReason.BUDGET_EXHAUSTED,
        state_entered_at=ENTERED,
    )


def release(ticket: TicketKey = ALPHA_10) -> ReleaseHold:
    return ReleaseHold(
        rule="ticket.release", reason="the ticket moved", ticket=ticket, hold=HoldReason.ORPHAN
    )


async def test_a_hold_records_the_ticket_the_reason_the_time_and_the_state_entry(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = FakeStore()

    await act(an_actor(store=store, clock=ManualTime(current=LATER)), hold_ticket())

    assert store.holds(ALPHA) == (
        Hold(
            ticket=ALPHA_10,
            reason=HoldReason.BUDGET_EXHAUSTED,
            held_at=LATER,
            held_state_entered_at=ENTERED,
        ),
    )
    assert [
        (r.levelno, fields(r, "project", "ticket", "hold")) for r in logged(caplog, "ticket.held")
    ] == [(logging.WARNING, ("alpha", "ALPHA-10", "budget_exhausted"))]


async def test_a_release_lifts_the_hold_of_its_ticket_alone(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = FakeStore()
    await act(an_actor(store=store), hold_ticket(), hold_ticket(ALPHA_11))
    caplog.clear()

    await act(an_actor(store=store), release())

    assert store.holds(ALPHA) == (
        Hold(
            ticket=ALPHA_11,
            reason=HoldReason.BUDGET_EXHAUSTED,
            held_at=NOW,
            held_state_entered_at=ENTERED,
        ),
    )
    assert [
        (r.levelno, fields(r, "project", "ticket")) for r in logged(caplog, "ticket.released")
    ] == [(logging.INFO, ("alpha", "ALPHA-10"))]


async def test_a_hold_then_its_release_in_one_decision_leaves_no_hold() -> None:
    store = FakeStore()

    await act(an_actor(store=store), hold_ticket(), release())

    assert store.holds(ALPHA) == ()


def pause_until(until: datetime, reason: str) -> PauseProject:
    return PauseProject(rule="project.pause", reason=reason, until=until)


@pytest.mark.parametrize(
    ("actions", "expected"),
    [
        pytest.param(
            (pause_until(LATER, "first"), pause_until(LATEST, "second")),
            Pause(cause=PauseCause.USAGE_LIMIT, since=NOW, until=LATEST, reason="second"),
            id="the later one comes second",
        ),
        pytest.param(
            (pause_until(LATEST, "first"), pause_until(LATER, "second")),
            Pause(cause=PauseCause.USAGE_LIMIT, since=NOW, until=LATEST, reason="first"),
            id="the later one comes first",
        ),
        pytest.param(
            (pause_until(LATER, "first"), pause_until(LATER, "second")),
            Pause(cause=PauseCause.USAGE_LIMIT, since=NOW, until=LATER, reason="first"),
            id="the same time twice",
        ),
    ],
)
async def test_two_pauses_in_one_decision_keep_the_later_until(
    actions: tuple[PauseProject, PauseProject], expected: Pause
) -> None:
    store = FakeStore()

    await act(an_actor(store=store), *actions)

    assert store.pause(ALPHA) == expected


async def test_a_pause_is_logged_with_its_end(caplog: pytest.LogCaptureFixture) -> None:
    await act(an_actor(), pause_until(LATER, "usage limit"))

    assert [
        (r.levelno, fields(r, "project", "until")) for r in logged(caplog, "project.paused")
    ] == [(logging.WARNING, ("alpha", LATER.isoformat()))]


async def test_a_pause_that_keeps_the_earlier_one_is_not_logged_twice(
    caplog: pytest.LogCaptureFixture,
) -> None:
    await act(an_actor(), pause_until(LATEST, "first"), pause_until(LATER, "second"))

    assert [
        (r.levelno, fields(r, "project", "until")) for r in logged(caplog, "project.paused")
    ] == [(logging.WARNING, ("alpha", LATEST.isoformat()))]


async def test_a_manual_pause_is_never_replaced_by_a_usage_limit() -> None:
    manual = Pause(cause=PauseCause.MANUAL, since=ENTERED, reason="maintenance")
    store = FakeStore()
    store.set_pause(ALPHA, manual)

    await act(an_actor(store=store), pause_until(LATER, "usage limit"))

    assert store.pause(ALPHA) == manual


async def test_ending_a_pause_clears_it_and_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    store = FakeStore()
    store.set_pause(ALPHA, Pause(cause=PauseCause.USAGE_LIMIT, since=ENTERED, until=NOW))

    await act(an_actor(store=store), EndPause(rule="project.resume", reason="passed"))

    assert store.pause(ALPHA) is None
    assert [(r.levelno, fields(r, "project")) for r in logged(caplog, "project.resumed")] == [
        (logging.INFO, ("alpha",))
    ]


# --- a decision cut short


async def test_actions_after_the_one_that_stops_the_decision_are_not_executed() -> None:
    store = FakeStore()
    allowed = iter([True, False])
    decision = Decision(
        actions=(notify(reason="first"), notify(reason="second"), notify(reason="third")),
        phases={},
    )

    completed = await an_actor(store=store).act(ALPHA, decision, lambda: next(allowed))

    assert [entry.payload.message for entry in store.unsent()] == ["first"]
    assert completed is False


async def test_a_decision_nobody_cuts_short_is_completed() -> None:
    store = FakeStore()

    completed = await an_actor(store=store).act(
        ALPHA, Decision(actions=(notify(reason="only"),), phases={})
    )

    assert [entry.payload.message for entry in store.unsent()] == ["only"]
    assert completed is True


# --- notifications


async def test_a_notification_is_queued_with_its_message() -> None:
    store = FakeStore()

    await act(
        an_actor(store=store),
        notify(
            "milestone.published",
            "alpha:M1",
            severity=Severity.INFO,
            message="Pull requests of M1:",
            one_time=True,
        ),
    )

    assert store.unsent() == (
        OutboxEntry(
            id=1,
            event="milestone.published",
            subject="alpha:M1",
            severity=Severity.INFO,
            payload=NotificationPayload("Pull requests of M1:"),
            created_at=NOW,
        ),
    )


async def test_a_notification_without_message_is_queued_with_its_reason() -> None:
    store = FakeStore()

    await act(an_actor(store=store), notify(reason="orphan", severity=Severity.CRITICAL))

    [queued] = store.unsent()
    assert (queued.severity, queued.payload) == (Severity.CRITICAL, NotificationPayload("orphan"))


async def test_two_notifications_of_one_event_and_subject_are_both_queued() -> None:
    store = FakeStore()

    await act(an_actor(store=store), notify(reason="first"), notify(reason="second"))

    assert store.unsent() == (
        OutboxEntry(
            id=1,
            event="ticket.held",
            subject="alpha:ALPHA-10",
            severity=Severity.WARNING,
            payload=NotificationPayload("first"),
            created_at=NOW,
        ),
        OutboxEntry(
            id=2,
            event="ticket.held",
            subject="alpha:ALPHA-10",
            severity=Severity.WARNING,
            payload=NotificationPayload("second"),
            created_at=NOW + timedelta(microseconds=1),
        ),
    )


# --- the scenario


def tracked_milestone() -> TrackedMilestone:
    return TrackedMilestone(
        key=M1,
        issue=TicketKey("ALPHA-1"),
        tickets=(
            Ticket(
                key=ALPHA_10,
                state=WorkflowState.BEING_WORKED,
                status="In Progress",
                dependencies=(),
                rank="0|a",
                state_entered_at=ENTERED,
            ),
        ),
    )


@pytest.mark.scenario("M2-S09")
async def test_a_move_the_tracker_refuses_after_a_session_is_kept_for_the_next_reconcile(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A move the tracker refuses after a session is kept for the next reconcile."""
    ended = replace(
        collecting(),
        exit_code=0,
        output=ParsedOutput(final_message="DONE: ALPHA-10 In Review"),
    )
    store = stored(ended)
    clock = ManualTime()
    tracker = tracker_with(
        (ALPHA_10, "In Progress"),
        move_fails={ALPHA_10: PeerUnavailable("jira", "HTTP 5xx")},
        milestones_of={"ALPHA": [tracked_milestone()]},
    )
    project = ObservedProject(config=a_project_config(), tracker_key="ALPHA")
    observer = Observer(
        tracker=tracker, code_host=FakeCodeHost(), engine=FakeEngine(), store=store, clock=clock
    )
    actor = an_actor(tracker, store, clock)

    snapshot = await observer.observe(project)
    await actor.act(ALPHA, decide(snapshot, project.config))

    assert tracker.status_of(ALPHA_10) == "In Progress"
    assert store.attempts(ALPHA) == (
        replace(
            ended,
            state=AttemptState.DELIVERED,
            outcome_reason="ALPHA-10-a1 ended delivered",
            pending_tracker_actions=(SUBMIT,),
        ),
    )
    assert [r.levelno for r in logged(caplog, "tracker.action_pending")] == [logging.WARNING]

    tracker.move_fails = {}
    snapshot = await observer.observe(project)
    await actor.act(ALPHA, decide(snapshot, project.config))

    assert tracker.status_of(ALPHA_10) == "In Review"
    assert store.attempts(ALPHA) == (
        replace(ended, state=AttemptState.DELIVERED, outcome_reason="ALPHA-10-a1 ended delivered"),
    )


# --- a pending move the tracker keeps refusing


@dataclass
class Reconciles:
    """Reconciles of project alpha: observe, decide, act, with ALPHA-10 in the state it has in
    the tracker."""

    tracker: ScriptedTracker
    store: FakeStore
    clock: ManualTime
    observer: Observer
    actor: Actor
    project: ObservedProject

    async def once(self) -> None:
        status = self.tracker.status_of(ALPHA_10)
        self.tracker.milestones_of = {
            "ALPHA": [
                replace(
                    tracked_milestone(),
                    tickets=(
                        replace(
                            tracked_milestone().tickets[0],
                            state=STATE_OF_STATUS[status],
                            status=status,
                            state_entered_at=self.tracker.entered_at(ALPHA_10),
                        ),
                    ),
                )
            ]
        }
        snapshot = await self.observer.observe(self.project)
        await self.actor.act(ALPHA, decide(snapshot, self.project.config))

    async def next_decision(self) -> Decision:
        """What the next reconcile would decide, without acting."""
        return decide(await self.observer.observe(self.project), self.project.config)

    async def times(self, count: int) -> None:
        for _ in range(count):
            await self.once()


def reconciles_owing_a_refused_submit(
    failure: Failure | None = None, paused: bool = True
) -> Reconciles:
    ended = replace(
        collecting(),
        exit_code=0,
        request_state_entered_at=ENTERED,
        output=ParsedOutput(final_message="DONE: ALPHA-10 In Review"),
    )
    store = stored(ended)
    if paused:
        # Paused, the project starts no session, so that a ticket in review is not published.
        store.set_pause(ALPHA, Pause(cause=PauseCause.MANUAL, since=NOW))
    clock = ManualTime()
    tracker = tracker_with(
        (ALPHA_10, "In Progress"), move_fails={ALPHA_10: Refused() if failure is None else failure}
    )
    project = ObservedProject(config=a_project_config(), tracker_key="ALPHA")
    observer = Observer(
        tracker=tracker, code_host=FakeCodeHost(), engine=FakeEngine(), store=store, clock=clock
    )
    return Reconciles(tracker, store, clock, observer, an_actor(tracker, store, clock), project)


def reconciles_owing_a_refused_comment(
    issue: TicketKey, kind: CommentKind, text: str, failure: Failure | None = None
) -> Reconciles:
    """ALPHA-10 is in review; its delivered attempt owes a comment on `issue` that the tracker
    refuses (with HTTP 403 unless `failure` says otherwise). The project is paused, so that
    nothing else happens."""
    comment = PostComment(issue=issue, kind=kind, text=text)
    owing = replace(delivered((comment,)), request_state_entered_at=ENTERED)
    store = stored(owing)
    store.set_pause(ALPHA, Pause(cause=PauseCause.MANUAL, since=NOW))
    clock = ManualTime()
    tracker = tracker_with(
        (ALPHA_10, "In Review"),
        (issue, "In Progress"),
        comment_fails={issue: Refused(status=403) if failure is None else failure},
    )
    project = ObservedProject(config=a_project_config(), tracker_key="ALPHA")
    observer = Observer(
        tracker=tracker, code_host=FakeCodeHost(), engine=FakeEngine(), store=store, clock=clock
    )
    return Reconciles(tracker, store, clock, observer, an_actor(tracker, store, clock), project)


def comment_dropped_alert(run: Reconciles, issue: str, kind: str, text: str) -> OutboxEntry:
    return OutboxEntry(
        id=1,
        event="tracker.comment_dropped",
        subject=f"alpha:{issue}",
        severity=Severity.WARNING,
        payload=NotificationPayload(
            f"The {kind} comment on {issue} was dropped: the tracker refused it at 3 "
            "consecutive reconciles, the last refusal being HTTP 403. Text of the comment, to "
            f'post by hand: "{text}". Check the permissions of the service account on the '
            "board: its moves will be refused next."
        ),
        created_at=run.clock.now(),
    )


REPLIES = "Changes addressed — see the pull request replies"
LINKS = "Pull requests of M1:\n- alpha: https://x/pull/1"


async def posted_without_trouble() -> Reconciles:
    """The same ticket, whose comment the tracker accepted at once: nothing is owed."""
    run = reconciles_owing_a_refused_comment(ALPHA_10, CommentKind.REVIEW_REPLIES, REPLIES)
    run.tracker.comment_fails = {}
    await run.once()
    return run


@pytest.mark.scenario("M2-S14")
async def test_a_comment_the_tracker_keeps_refusing_is_dropped_and_the_human_gets_its_text_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A comment the tracker keeps refusing is dropped and the human gets its text once."""
    run = reconciles_owing_a_refused_comment(ALPHA_10, CommentKind.REVIEW_REPLIES, REPLIES)

    await run.times(3)

    [attempt] = run.store.attempts(ALPHA)
    assert attempt.pending_tracker_actions == (
        PostComment(
            issue=ALPHA_10,
            kind=CommentKind.REVIEW_REPLIES,
            text=REPLIES,
            refusals=3,
            last_refusal=403,
        ),
    )

    await run.times(3)

    [attempt] = run.store.attempts(ALPHA)
    assert (attempt.pending_tracker_actions, run.store.unsent(), run.store.holds(ALPHA)) == (
        (),
        (comment_dropped_alert(run, "ALPHA-10", "review replies", REPLIES),),
        (),
    )
    assert [fields(r, "issue", "refusals") for r in logged(caplog, "tracker.action_dropped")] == [
        ("ALPHA-10", 3)
    ]
    assert run.tracker.comment_calls == [(ALPHA_10, REPLIES)] * 3
    assert await run.next_decision() == await (await posted_without_trouble()).next_decision()


@pytest.mark.scenario("M2-S16")
async def test_a_publishing_comment_on_the_milestone_issue_is_dropped_under_its_own_key() -> None:
    """A publishing comment on the milestone issue is dropped under its own key."""
    issue = TicketKey("ALPHA-1")
    run = reconciles_owing_a_refused_comment(issue, CommentKind.PULL_REQUEST_LINKS, LINKS)

    await run.times(3)
    await run.times(3)

    [attempt] = run.store.attempts(ALPHA)
    assert (attempt.pending_tracker_actions, run.store.unsent(), run.store.holds(ALPHA)) == (
        (),
        (comment_dropped_alert(run, "ALPHA-1", "pull request links", LINKS),),
        (),
    )


@pytest.mark.scenario("M2-S15")
@pytest.mark.parametrize("times", [1, 2], ids=["1 refusal", "2 refusals"])
async def test_a_comment_refused_fewer_times_than_the_limit_is_sent_again(times: int) -> None:
    """A comment refused fewer times than the limit is sent again."""
    run = reconciles_owing_a_refused_comment(ALPHA_10, CommentKind.REVIEW_REPLIES, REPLIES)
    await run.times(times)
    run.tracker.comment_fails = {}

    await run.times(2)

    [attempt] = run.store.attempts(ALPHA)
    assert (
        run.tracker.written,
        attempt.pending_tracker_actions,
        run.store.unsent(),
        run.store.holds(ALPHA),
    ) == ([CommentMade(ALPHA_10, REPLIES)], (), (), ())


@pytest.mark.scenario("M2-S17")
@pytest.mark.parametrize(("failure", "error"), COMMENT_FAILURES)
async def test_a_tracker_that_does_not_answer_or_conflicts_never_drops_a_comment(
    failure: Failure, error: str
) -> None:
    """A tracker that does not answer or conflicts never drops a comment."""
    run = reconciles_owing_a_refused_comment(ALPHA_10, CommentKind.REVIEW_REPLIES, REPLIES, failure)

    await run.times(10)

    [attempt] = run.store.attempts(ALPHA)
    assert (attempt.pending_tracker_actions, run.store.unsent(), run.store.holds(ALPHA)) == (
        (PostComment(issue=ALPHA_10, kind=CommentKind.REVIEW_REPLIES, text=REPLIES),),
        (),
        (),
    )


def refusals_of(store: FakeStore) -> list[int]:
    [attempt] = store.attempts(ALPHA)
    return [a.refusals for a in attempt.pending_tracker_actions if isinstance(a, MoveTicket)]


def delivered_alert(run: Reconciles) -> OutboxEntry:
    """The notification of the delivery, queued by the first reconcile and the only one a
    ticket that is never held has."""
    return OutboxEntry(
        id=1,
        event="ticket.delivered",
        subject="alpha:ALPHA-10-a1",
        severity=Severity.INFO,
        payload=NotificationPayload("ALPHA-10 is in review"),
        created_at=run.clock.now(),
    )


def held_alert(run: Reconciles) -> OutboxEntry:
    """The notification the hold of ALPHA-10 queues, after the one of the delivery."""
    return OutboxEntry(
        id=2,
        event="ticket.held",
        subject="alpha:ALPHA-10",
        severity=Severity.WARNING,
        payload=NotificationPayload(HELD_MESSAGE.format(times=3)),
        created_at=run.clock.now(),
    )


def held_by_refusals(run: Reconciles) -> tuple[Hold, ...]:
    return (
        Hold(
            ticket=ALPHA_10,
            reason=HoldReason.ACTION_REFUSED,
            held_at=run.clock.now(),
            held_state_entered_at=ENTERED,
        ),
    )


def reapplying_the_submit(refusals: int) -> Decision:
    """The decision of a reconcile where the submit of ALPHA-10 is owed and refused `refusals`
    times: it is made again, and the ticket stays out of the milestone's way."""
    return Decision(
        actions=(
            ReapplyStep(
                rule="tracker.reapply",
                reason='ALPHA-10-a1 still owes the transition "submit" of ALPHA-10',
                action=replace(SUBMIT, refusals=refusals),
                session=SESSION,
                attempt=Attempt(1),
            ),
        ),
        phases={M1: MilestonePhase.IMPLEMENTING},
        failing_rules={
            ALPHA_10: (
                EligibilityRule.STATE,
                EligibilityRule.MILESTONE_FREE,
                EligibilityRule.NOT_HELD,
            )
        },
    )


HELD_MESSAGE = (
    'ALPHA-10 is held: the tracker refused the transition "submit" at {times} consecutive '
    "reconciles. Check the permissions of the service account and the workflow of the board, "
    "which must offer this transition from the status of the ticket."
)


@pytest.mark.scenario("M2-S10")
async def test_a_move_the_tracker_keeps_refusing_holds_its_ticket_and_tells_the_human_once() -> (
    None
):
    """A move the tracker keeps refusing holds its ticket and tells the human once."""
    run = reconciles_owing_a_refused_submit(paused=False)

    await run.times(3)

    assert (refusals_of(run.store), run.store.holds(ALPHA), run.store.unsent()) == (
        [3],
        (),
        (delivered_alert(run),),
    )

    await run.once()

    held = held_by_refusals(run)
    told = (delivered_alert(run), held_alert(run))
    assert (run.store.holds(ALPHA), run.store.unsent()) == (held, told)

    await run.times(2)

    assert (refusals_of(run.store), run.store.holds(ALPHA), run.store.unsent()) == (
        [6],
        held,
        told,
    )
    assert run.tracker.status_of(ALPHA_10) == "In Progress"
    assert await run.next_decision() == reapplying_the_submit(refusals=6)
    [attempt] = run.store.attempts(ALPHA)
    assert attempt.pending_tracker_actions == (replace(SUBMIT, refusals=6),)


@pytest.mark.scenario("M2-S11")
async def test_a_held_ticket_is_released_when_its_refused_move_is_finally_made(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A held ticket is released when its refused move is finally made."""
    run = reconciles_owing_a_refused_submit()
    await run.times(5)
    held = held_by_refusals(run)
    assert run.store.holds(ALPHA) == held
    run.tracker.move_fails = {}

    await run.once()

    assert run.tracker.written == [MoveMade(ALPHA_10, TransitionKey.SUBMIT, sent=True)]
    assert (run.tracker.status_of(ALPHA_10), refusals_of(run.store)) == ("In Review", [])
    assert run.store.holds(ALPHA) == held

    caplog.clear()
    await run.once()

    assert run.store.holds(ALPHA) == ()
    assert [fields(r, "ticket") for r in logged(caplog, "ticket.released")] == [("ALPHA-10",)]
    assert run.tracker.status_of(ALPHA_10) == "In Review"
    [attempt] = run.store.attempts(ALPHA)
    assert attempt.pending_tracker_actions == ()


@pytest.mark.scenario("M2-S12")
async def test_a_held_ticket_is_released_when_a_human_moves_it() -> None:
    """A held ticket is released when a human moves it."""
    run = reconciles_owing_a_refused_submit()
    await run.times(4)
    assert run.store.holds(ALPHA) == held_by_refusals(run)
    run.tracker.add_issue(ALPHA_10, "Blocked", LATER)

    await run.times(2)

    assert run.tracker.written == []
    assert run.tracker.status_of(ALPHA_10) == "Blocked"
    assert run.store.holds(ALPHA) == ()
    [attempt] = run.store.attempts(ALPHA)
    assert attempt.pending_tracker_actions == ()


@pytest.mark.scenario("M2-S13")
@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(PeerUnavailable("jira", "HTTP 401"), id="an authentication error"),
        pytest.param(PeerUnavailable("jira", "timeout"), id="no answer within the time limit"),
        pytest.param(ConflictingUpdate("the move"), id="a conflicting update"),
    ],
)
async def test_a_tracker_that_does_not_answer_or_conflicts_never_holds_the_ticket(
    failure: Failure,
) -> None:
    """A tracker that does not answer or conflicts never holds the ticket."""
    run = reconciles_owing_a_refused_submit(failure)

    await run.times(10)

    assert (run.store.holds(ALPHA), run.store.unsent(), refusals_of(run.store)) == (
        (),
        (delivered_alert(run),),
        [0],
    )
    [attempt] = run.store.attempts(ALPHA)
    assert attempt.pending_tracker_actions == (SUBMIT,)


async def test_a_crash_after_recording_an_outcome_leaves_the_move_for_replay() -> None:
    class Crash(BaseException):
        pass

    def crash() -> None:
        raise Crash()

    tracker = tracker_with((ALPHA_10, "In Progress"), before_call=crash)
    store = stored(collecting())
    with pytest.raises(Crash):
        await act(an_actor(tracker, store), outcome((SUBMIT,)))

    assert store.attempts(ALPHA) == (delivered((SUBMIT,)),)
    assert tracker.status_of(ALPHA_10) == "In Progress"
    assert tracker.written == []

    tracker.before_call = lambda: None
    await act(an_actor(tracker, store), reapply(SUBMIT))

    assert store.attempts(ALPHA) == (delivered(()),)
    assert tracker.status_of(ALPHA_10) == "In Review"
    assert tracker.written == [MoveMade(ALPHA_10, TransitionKey.SUBMIT, sent=True)]
