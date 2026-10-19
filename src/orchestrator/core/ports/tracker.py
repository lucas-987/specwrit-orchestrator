"""What the core reads from the issue tracker and asks it to do, in the core's vocabulary."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from orchestrator.core.model.snapshot import Ticket
from orchestrator.core.model.tracker_actions import Moved, Posted, Refused
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TransitionKey


@dataclass(frozen=True)
class Transition:
    name: str
    source: str
    target: str


@dataclass(frozen=True, kw_only=True)
class Workflow:
    """What one tracker project defines, read once; names are the tracker's own."""

    statuses: Sequence[str]
    transitions: Sequence[Transition]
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
    answers `Moved` with the entry time of the issue's current state. `Refused` is an issue
    that does not offer the transition or that the tracker does not know.
    """

    async def statuses(self, project_key: str) -> Sequence[str]: ...

    async def transitions(self, project_key: str) -> Sequence[Transition]: ...

    async def issue_types(self, project_key: str) -> Sequence[str]: ...

    async def link_types(self, project_key: str) -> Sequence[str]: ...

    async def milestones(self, project_key: str) -> Sequence[TrackedMilestone]: ...

    async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused: ...

    async def comment(self, issue: TicketKey, text: str) -> Posted | Refused: ...
