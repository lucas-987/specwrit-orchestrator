"""The moves and comments the orchestrator owes the tracker around a session, and what the
tracker answered."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from orchestrator.core.model.values import TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState


@dataclass(frozen=True, kw_only=True)
class MoveTicket:
    """`refusals` counts the reconciles at which the tracker refused this move while it was
    pending."""

    ticket: TicketKey
    transition: TransitionKey
    refusals: int = 0


class CommentKind(StrEnum):
    """What a comment owed to the tracker says, whatever its text."""

    PICKED_UP = "picked_up"
    RESUMED = "resumed"
    ADDRESSING_REVIEW = "addressing_review"
    REVIEW_REPLIES = "review_replies"
    PULL_REQUEST_LINKS = "pull_request_links"


@dataclass(frozen=True, kw_only=True)
class PostComment:
    """A comment with a fixed text on an issue: a ticket or the milestone issue.

    `refusals` counts the reconciles at which the tracker refused it while it was pending;
    `last_refusal` is the status of the last refusal, none when the tracker gave none."""

    issue: TicketKey
    kind: CommentKind
    text: str
    refusals: int = 0
    last_refusal: int | None = None


type TrackerAction = MoveTicket | PostComment


@dataclass(frozen=True, kw_only=True)
class Moved:
    """The move was made: the entry time of the state it created."""

    entered_at: datetime


@dataclass(frozen=True)
class Posted:
    """The comment was posted."""


@dataclass(frozen=True, kw_only=True)
class Refused:
    """The tracker refused the call; `status` is the status of its answer to a comment, none
    for any other call."""

    status: int | None = None


@dataclass(frozen=True, kw_only=True)
class IssueState:
    """What the tracker holds of one issue: its mapped state and the entry time of its current
    status."""

    state: WorkflowState
    entered_at: datetime


@dataclass(frozen=True, kw_only=True)
class StatusEntry:
    """A state an issue entered, and when."""

    state: WorkflowState
    entered_at: datetime


@dataclass(frozen=True, kw_only=True)
class ResultLost:
    """The call gave no answer; the ticket was read again: its state and its current entry."""

    state: WorkflowState
    entered_at: datetime


type ActionResult = Moved | Posted | Refused | ResultLost
