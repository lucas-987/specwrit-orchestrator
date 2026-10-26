"""The values the store tests write: one project, one ticket, and builders of attempt records."""

from datetime import UTC, datetime

from orchestrator.core.model.attempts import (
    AttemptState,
    PublishingAttempt,
    Situation,
    TicketAttempt,
    TicketSituation,
)
from orchestrator.core.model.tracker_actions import (
    CommentKind,
    MoveTicket,
    PostComment,
    TrackerAction,
)
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey

NOW = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
ALPHA = ProjectId("alpha")
BETA = ProjectId("beta")
ALPHA_10 = TicketKey("ALPHA-10")
ALPHA_11 = TicketKey("ALPHA-11")
SESSION = SessionId("ALPHA-10")
M1 = Milestone("M1")
SUBMIT = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.SUBMIT)
COMMENT = PostComment(issue=ALPHA_10, kind=CommentKind.REVIEW_REPLIES, text="Changes addressed")
BLOCK = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.BLOCK)


def record(
    number: int = 1,
    session: SessionId = SESSION,
    state: AttemptState = AttemptState.RUNNING,
    pending: tuple[TrackerAction, ...] = (),
    ticket: TicketKey = ALPHA_10,
    milestone: Milestone = M1,
    situation: TicketSituation = Situation.START_TICKET,
    outcome_reason: str | None = None,
    profile: str = "work",
) -> TicketAttempt:
    """A ticket attempt; a terminal state comes with the end time the table requires."""
    return TicketAttempt(
        session=session,
        attempt=Attempt(number),
        ticket=ticket,
        milestone=milestone,
        situation=situation,
        state=state,
        requested_at=NOW,
        profile=profile,
        image="agent-runner",
        argv=("claude", "-p"),
        outcome_reason=outcome_reason,
        request_state_entered_at=NOW,
        pending_tracker_actions=pending,
        ended_at=NOW if state.is_terminal else None,
    )


def publishing(number: int = 1, state: AttemptState = AttemptState.RUNNING) -> PublishingAttempt:
    return PublishingAttempt(
        session=SessionId("alpha-m1-publish"),
        attempt=Attempt(number),
        milestone=M1,
        state=state,
        requested_at=NOW,
        profile="publish",
        image="agent-runner",
        argv=("claude", "-p", "publish"),
        ended_at=NOW if state.is_terminal else None,
    )
