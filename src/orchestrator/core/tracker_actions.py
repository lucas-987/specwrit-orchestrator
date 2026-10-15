"""The moves and comments the orchestrator owes the tracker around a session."""

from dataclasses import dataclass

from orchestrator.core.values import TicketKey
from orchestrator.core.workflow import TransitionKey


@dataclass(frozen=True, kw_only=True)
class MoveTicket:
    ticket: TicketKey
    transition: TransitionKey


@dataclass(frozen=True, kw_only=True)
class PostComment:
    """A comment with a fixed text on an issue: a ticket or the milestone issue."""

    issue: TicketKey
    text: str


type TrackerAction = MoveTicket | PostComment
