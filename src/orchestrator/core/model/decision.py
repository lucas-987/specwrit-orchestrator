"""What one reconcile decided: the ordered actions with their rule, the phase of each milestone."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType

from orchestrator.core.model.attempts import AttemptState, Situation, StopCause
from orchestrator.core.model.snapshot import HoldReason
from orchestrator.core.model.tracker_actions import TrackerAction
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey


class EligibilityRule(StrEnum):
    STATE = "eligible.state"
    SAME_MILESTONE_BLOCKERS = "eligible.same_milestone_blockers"
    OTHER_BLOCKERS = "eligible.other_blockers"
    MILESTONE_FREE = "eligible.milestone_free"
    NOT_HELD = "eligible.not_held"
    PROJECT_RUNNING = "eligible.project_running"
    CAPACITY = "eligible.capacity"


class MilestonePhase(StrEnum):
    DONE = "done"
    MERGED = "merged"
    ADDRESSING_REVIEW = "addressing_review"
    IN_REVIEW = "in_review"
    PUBLISHING = "publishing"
    READY_TO_PUBLISH = "ready_to_publish"
    IMPLEMENTING = "implementing"
    AWAITING_HUMAN = "awaiting_human"
    PLANNED = "planned"


@dataclass(frozen=True, kw_only=True)
class Action:
    """`rule` is the name written in the decision journal."""

    rule: str
    reason: str


@dataclass(frozen=True, kw_only=True)
class TrackerStep(Action):
    action: TrackerAction


@dataclass(frozen=True, kw_only=True)
class ReapplyStep(TrackerStep):
    """An action still pending in the record of `attempt` of `session`, made again.

    The record drops it once it succeeded."""

    session: SessionId
    attempt: Attempt


@dataclass(frozen=True, kw_only=True)
class DropPending(Action):
    """Actions cleared from the record of `attempt` of `session` without being made.

    The rule says why: `tracker.action_made` when the ticket already has the target status,
    `tracker.action_superseded` (a warning in the log) when a human moved it elsewhere."""

    session: SessionId
    attempt: Attempt
    dropped: tuple[TrackerAction, ...]


@dataclass(frozen=True, kw_only=True)
class StartSession(Action):
    """A session to start: `argv` is rendered, `tracker_actions` are made while preparing.

    `ticket` is None for a publishing session. `counts_against_budget` is False for a
    resumption after a usage limit."""

    situation: Situation
    ticket: TicketKey | None
    milestone: Milestone
    session: SessionId
    attempt: Attempt
    profile: str
    argv: tuple[str, ...]
    prepare: tuple[str, ...]
    timeout: timedelta
    tracker_actions: tuple[TrackerAction, ...]
    counts_against_budget: bool = True

    @property
    def attempt_id(self) -> str:
        return f"{self.session}-a{self.attempt}"


@dataclass(frozen=True, kw_only=True)
class StopSession(Action):
    """The container of a running session is stopped; the attempt is then collected."""

    session: SessionId
    attempt: Attempt
    cause: StopCause


@dataclass(frozen=True, kw_only=True)
class PauseProject(Action):
    """The project starts nothing until `until`, the reset time of a usage limit."""

    until: datetime


@dataclass(frozen=True, kw_only=True)
class EndPause(Action):
    """The pause of a usage limit is over and is cleared."""


@dataclass(frozen=True, kw_only=True)
class RecordOutcome(Action):
    """The outcome of a collected attempt, stored with the tracker actions it owes, in order.

    `ticket` is None for a publishing session."""

    ticket: TicketKey | None
    session: SessionId
    attempt: Attempt
    outcome: AttemptState
    tracker_actions: tuple[TrackerAction, ...]


@dataclass(frozen=True, kw_only=True)
class HoldTicket(Action):
    """The ticket is not started automatically while it stays in the state entry it was held in."""

    ticket: TicketKey
    hold: HoldReason
    state_entered_at: datetime


@dataclass(frozen=True, kw_only=True)
class ReleaseHold(Action):
    """The hold of `ticket` is lifted: its state entry changed since it was held."""

    ticket: TicketKey
    hold: HoldReason


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass(frozen=True, kw_only=True)
class Notify(Action):
    """The outbox de-duplicates by `(event, subject)` and never sends a `one_time` event twice.

    `message` is the text sent when it is not the reason."""

    event: str
    severity: Severity
    subject: str
    one_time: bool
    message: str | None = None


@dataclass(frozen=True, kw_only=True)
class Decision:
    """`failing_rules` holds the eligibility rules each ticket fails; none means eligible."""

    actions: tuple[Action, ...]
    phases: Mapping[Milestone, MilestonePhase]
    failing_rules: Mapping[TicketKey, tuple[EligibilityRule, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "phases", MappingProxyType(dict(self.phases)))
        object.__setattr__(self, "failing_rules", MappingProxyType(dict(self.failing_rules)))
