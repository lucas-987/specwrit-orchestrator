"""Everything one reconcile of one project observed."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from orchestrator.core.model.attempts import AttemptRecord
from orchestrator.core.model.values import Milestone, ProjectId, SessionId, TicketKey
from orchestrator.core.model.workflow import WorkflowState


@dataclass(frozen=True, kw_only=True)
class Dependency:
    """A ticket that blocks another one, with the milestone and the state it is in."""

    key: TicketKey
    milestone: Milestone
    state: WorkflowState


@dataclass(frozen=True, kw_only=True)
class Ticket:
    """`status` is the tracker's own, kept to report one the mapping does not list."""

    key: TicketKey
    state: WorkflowState
    status: str
    dependencies: tuple[Dependency, ...]
    rank: str
    state_entered_at: datetime


class PullRequestState(StrEnum):
    NONE = "none"
    OPEN = "open"
    MERGED = "merged"


@dataclass(frozen=True, kw_only=True)
class PullRequest:
    """The pull request of a milestone branch in one required repository; no link if none."""

    repository: str
    state: PullRequestState
    url: str | None = None


@dataclass(frozen=True, kw_only=True)
class MilestoneSnapshot:
    """`issue` is the tracker issue of the milestone, whose children are its tickets."""

    key: Milestone
    issue: TicketKey
    tickets: tuple[Ticket, ...]
    pull_requests: tuple[PullRequest, ...]


class HoldReason(StrEnum):
    BUDGET_EXHAUSTED = "budget_exhausted"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    ORPHAN = "orphan"
    PUBLISH_FAILED = "publish_failed"
    ACTION_REFUSED = "action_refused"


@dataclass(frozen=True, kw_only=True)
class Hold:
    ticket: TicketKey
    reason: HoldReason
    held_at: datetime
    held_state_entered_at: datetime


class PauseCause(StrEnum):
    MANUAL = "manual"
    USAGE_LIMIT = "usage_limit"


@dataclass(frozen=True, kw_only=True)
class Pause:
    """`until` is the reset time of a usage limit, None for a manual pause. `reason` is the
    operator's note, or the usage-limit message."""

    cause: PauseCause
    since: datetime
    until: datetime | None = None
    reason: str | None = None


@dataclass(frozen=True, kw_only=True)
class Preconditions:
    """The names of the preconditions that failed."""

    failures: tuple[str, ...] = ()

    @property
    def satisfied(self) -> bool:
        return not self.failures


@dataclass(frozen=True, kw_only=True)
class Snapshot:
    """`holds` maps each held ticket to its hold: a ticket is held at most once.

    `releases` maps a ticket to the time an operator last released its hold: the retry budget
    counts from it.

    `code_host_known` is False when the code host did not answer: the pull requests are then
    not known, and nothing is published nor finished. `degraded` is the reason the daemon holds
    the project degraded (the overlay that starts nothing), None when it is not."""

    project: ProjectId
    now: datetime
    milestones: tuple[MilestoneSnapshot, ...]
    containers: frozenset[SessionId]
    attempts: tuple[AttemptRecord, ...]
    holds: Mapping[TicketKey, Hold]
    pause: Pause | None
    kill_switch: bool
    preconditions: Preconditions
    code_host_known: bool = True
    degraded: str | None = None
    releases: Mapping[TicketKey, datetime] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "holds", MappingProxyType(dict(self.holds)))
        object.__setattr__(self, "releases", MappingProxyType(dict(self.releases)))
