"""A tracker holding the workflow of each project it knows."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from orchestrator.core.model.tracker_actions import (
    IssueState,
    Moved,
    Posted,
    Refused,
    StatusEntry,
)
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState, normalise
from orchestrator.core.ports.tracker import TrackedMilestone, Transition, Workflow

TRANSITION_NAMES = {
    TransitionKey.START: "Start",
    TransitionKey.RESUME: "Resume",
    TransitionKey.SUBMIT: "Submit for review",
    TransitionKey.BLOCK: "Block",
    TransitionKey.FINISH: "Complete",
}

STATUSES = (
    "Backlog",
    "Ready",
    "In Progress",
    "Blocked",
    "In Review",
    "Changes Requested",
    "Done",
)

STATE_OF_STATUS = {
    "Backlog": WorkflowState.NOT_READY,
    "Ready": WorkflowState.READY_TO_PICK,
    "In Progress": WorkflowState.BEING_WORKED,
    "Blocked": WorkflowState.NEEDS_HUMAN,
    "In Review": WorkflowState.AWAITING_REVIEW,
    "Changes Requested": WorkflowState.CHANGES_TO_ADDRESS,
    "Done": WorkflowState.FINISHED,
}

BOARD = (
    Transition("Start", "Ready", "In Progress"),
    Transition("Resume", "Changes Requested", "In Progress"),
    Transition("Submit for review", "In Progress", "In Review"),
    Transition("Block", "In Progress", "Blocked"),
    Transition("Complete", "In Review", "Done"),
)


def workflow(
    *,
    statuses: Sequence[str] = STATUSES,
    transitions: Sequence[Transition] | None = BOARD,
    issue_types: Sequence[str] = ("Epic", "Task"),
    link_types: Sequence[str] = ("Blocks",),
) -> Workflow:
    """The workflow the minimal configuration maps; each test changes only what it checks."""
    return Workflow(
        statuses=statuses,
        transitions=transitions,
        issue_types=issue_types,
        link_types=link_types,
    )


@dataclass(frozen=True)
class MoveMade:
    """`sent` is False when the issue was already in the target state, so nothing was sent."""

    ticket: TicketKey
    transition: TransitionKey
    sent: bool


@dataclass(frozen=True)
class CommentMade:
    issue: TicketKey
    text: str


def _entry(status: str, entered_at: datetime) -> StatusEntry:
    return StatusEntry(
        state=STATE_OF_STATUS.get(status, WorkflowState.UNKNOWN), entered_at=entered_at
    )


@dataclass
class _Issue:
    status: str
    entered_at: datetime
    history: list[StatusEntry] = field(default_factory=list)


@dataclass
class FakeTracker:
    """A tracker of in-memory projects.

    `read` lists the project keys whose statuses were read, in order. `written` lists the
    moves and comments made, in order; a refused call is not recorded. An issue belongs to the
    project named by its key's prefix, and its moves follow that project's workflow.
    """

    projects: dict[str, Workflow] = field(
        default_factory=lambda: {"ALPHA": workflow(), "BETA": workflow()}
    )
    milestones_of: Mapping[str, Sequence[TrackedMilestone]] = field(default_factory=dict)
    now: datetime = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
    read: list[str] = field(default_factory=list)
    written: list[MoveMade | CommentMade] = field(default_factory=list)
    _issues: dict[TicketKey, _Issue] = field(default_factory=dict)

    def add_issue(self, key: TicketKey, status: str, entered_at: datetime) -> None:
        self._issues[key] = _Issue(status, entered_at, [_entry(status, entered_at)])

    def status_of(self, key: TicketKey) -> str:
        return self._issues[key].status

    def entered_at(self, key: TicketKey) -> datetime:
        return self._issues[key].entered_at

    async def statuses(self, project_key: str) -> Sequence[str]:
        self.read.append(project_key)
        return self.projects[project_key].statuses

    async def transitions(self, project_key: str) -> Sequence[Transition] | None:
        return self.projects[project_key].transitions

    async def issue_types(self, project_key: str) -> Sequence[str]:
        return self.projects[project_key].issue_types

    async def link_types(self, project_key: str) -> Sequence[str]:
        return self.projects[project_key].link_types

    async def milestones(self, project_key: str) -> Sequence[TrackedMilestone]:
        return self.milestones_of.get(project_key, [])

    async def milestone(self, project_key: str, milestone: Milestone) -> TrackedMilestone | None:
        return next(
            (item for item in self.milestones_of.get(project_key, []) if item.key == milestone),
            None,
        )

    async def state_of(self, ticket: TicketKey) -> IssueState | Refused:
        issue = self._issues.get(ticket)
        if issue is None:
            return Refused()
        return IssueState(
            state=STATE_OF_STATUS.get(issue.status, WorkflowState.UNKNOWN),
            entered_at=issue.entered_at,
        )

    async def history_of(self, ticket: TicketKey) -> Sequence[StatusEntry] | Refused:
        issue = self._issues.get(ticket)
        return Refused() if issue is None else list(issue.history)

    async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused:
        issue = self._issues.get(ticket)
        if issue is None:
            return Refused()
        name = normalise(TRANSITION_NAMES[transition])
        board = self.projects[ticket.project].transitions or ()
        named = [t for t in board if normalise(t.name) == name]
        status = normalise(issue.status)
        if any(normalise(t.target) == status for t in named):
            self.written.append(MoveMade(ticket, transition, sent=False))
            return Moved(entered_at=issue.entered_at)
        offered = [t for t in named if normalise(t.source) == status]
        if not offered:
            return Refused()
        issue.status = offered[0].target
        issue.entered_at = self.now
        issue.history.append(_entry(issue.status, self.now))
        self.written.append(MoveMade(ticket, transition, sent=True))
        return Moved(entered_at=self.now)

    async def comment(self, issue: TicketKey, text: str) -> Posted | Refused:
        if issue not in self._issues:
            return Refused()
        self.written.append(CommentMade(issue, text))
        return Posted()
