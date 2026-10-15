"""What one reconcile decided: the ordered actions with their rule, the phase of each milestone."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from types import MappingProxyType

from orchestrator.core.attempts import Situation
from orchestrator.core.eligibility import EligibilityRule
from orchestrator.core.tracker_actions import TrackerAction
from orchestrator.core.values import Attempt, Milestone, SessionId, TicketKey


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
class StartSession(Action):
    """A session to start: `argv` is rendered, `tracker_actions` are made while preparing."""

    situation: Situation
    ticket: TicketKey
    milestone: Milestone
    session: SessionId
    attempt: Attempt
    profile: str
    argv: tuple[str, ...]
    prepare: tuple[str, ...]
    timeout: timedelta
    tracker_actions: tuple[TrackerAction, ...]

    @property
    def attempt_id(self) -> str:
        return f"{self.session}-a{self.attempt}"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass(frozen=True, kw_only=True)
class Notify(Action):
    """The outbox de-duplicates by `(event, subject)` and never sends a `one_time` event twice."""

    event: str
    severity: Severity
    subject: str
    one_time: bool


@dataclass(frozen=True, kw_only=True)
class Decision:
    """`failing_rules` holds the eligibility rules each ticket fails; none means eligible."""

    actions: tuple[Action, ...]
    phases: Mapping[Milestone, MilestonePhase]
    failing_rules: Mapping[TicketKey, tuple[EligibilityRule, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "phases", MappingProxyType(dict(self.phases)))
        object.__setattr__(self, "failing_rules", MappingProxyType(dict(self.failing_rules)))
