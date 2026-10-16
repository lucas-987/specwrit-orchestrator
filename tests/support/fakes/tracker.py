"""A tracker holding the workflow of each project it knows."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from orchestrator.core.tracker import Transition, Workflow

STATUSES = (
    "Backlog",
    "Ready",
    "In Progress",
    "Blocked",
    "In Review",
    "Changes Requested",
    "Done",
)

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
    transitions: Sequence[Transition] = BOARD,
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


@dataclass
class FakeTracker:
    """`read` lists the project keys whose statuses were read, in order."""

    projects: dict[str, Workflow] = field(
        default_factory=lambda: {"ALPHA": workflow(), "BETA": workflow()}
    )
    read: list[str] = field(default_factory=list)

    async def statuses(self, project_key: str) -> Sequence[str]:
        self.read.append(project_key)
        return self.projects[project_key].statuses

    async def transitions(self, project_key: str) -> Sequence[Transition]:
        return self.projects[project_key].transitions

    async def issue_types(self, project_key: str) -> Sequence[str]:
        return self.projects[project_key].issue_types

    async def link_types(self, project_key: str) -> Sequence[str]:
        return self.projects[project_key].link_types
