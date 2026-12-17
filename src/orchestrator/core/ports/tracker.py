"""What the core reads from the issue tracker and asks it to do, in the core's vocabulary."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from orchestrator.core.model.snapshot import Ticket
from orchestrator.core.model.tracker_actions import (
    IssueState,
    Moved,
    Posted,
    Refused,
    StatusEntry,
)
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TransitionKey


@dataclass(frozen=True)
class Transition:
    name: str
    source: str
    target: str


@dataclass(frozen=True, kw_only=True)
class Workflow:
    """What one tracker project defines, read once; names are the tracker's own. `transitions`
    is `None` when the tracker does not let the service account read the workflow definition."""

    statuses: Sequence[str]
    transitions: Sequence[Transition] | None
    issue_types: Sequence[str]
    link_types: Sequence[str]


@dataclass(frozen=True, kw_only=True)
class TrackedMilestone:
    """An active milestone as the tracker holds it: its issue and its tickets, already mapped."""

    key: Milestone
    issue: TicketKey
    tickets: tuple[Ticket, ...]


class Tracker(Protocol):
    """The tracker project `project_key`: what it defines (names are the tracker's own), the
    active milestones read for a reconcile, and the two writes the orchestrator makes.

    `move` makes the transition configured under `transition` among those the issue offers,
    and sends nothing when the issue is already in a status of the target state; either way it
    answers `Moved` with the entry time of the issue's current state. `Refused` is a definitive
    answer about the issue: it does not offer the transition, the tracker does not know it, or
    it rejected the write (a 4xx other than a 401 or a 409). A tracker that does not answer, a
    401 included, raises `PeerUnavailable`; a conflicting update (409) raises `ConflictingUpdate`.
    Neither is a refusal.

    `state_of` reads one issue again, for the caller whose write got no answer: the issue's
    mapped state and the entry time of its current status, or `Refused` when the tracker does
    not know it.

    `history_of` reads every status one issue entered, mapped to its state, with the time it
    entered it, oldest first: the first is the status the issue was created in, at its creation.
    It answers `Refused` when the tracker does not know the issue. A status change without
    target, or a first one without source, is an answer the adapter cannot use: it raises
    `UnrecognisedAnswer`.
    """

    async def statuses(self, project_key: str) -> Sequence[str]: ...

    async def transitions(self, project_key: str) -> Sequence[Transition] | None: ...

    async def issue_types(self, project_key: str) -> Sequence[str]: ...

    async def link_types(self, project_key: str) -> Sequence[str]: ...

    async def milestones(self, project_key: str) -> Sequence[TrackedMilestone]: ...

    async def milestone(
        self, project_key: str, milestone: Milestone
    ) -> TrackedMilestone | None: ...

    async def state_of(self, ticket: TicketKey) -> IssueState | Refused: ...

    async def history_of(self, ticket: TicketKey) -> Sequence[StatusEntry] | Refused: ...

    async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused: ...

    async def comment(self, issue: TicketKey, text: str) -> Posted | Refused: ...
