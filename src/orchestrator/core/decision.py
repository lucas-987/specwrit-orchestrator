"""What one reconcile decided: the ordered actions with their rule, the phase of each milestone."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from orchestrator.core.tracker_actions import TrackerAction
from orchestrator.core.values import Milestone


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
class Decision:
    actions: tuple[Action, ...]
    phases: Mapping[Milestone, MilestonePhase]

    def __post_init__(self) -> None:
        object.__setattr__(self, "phases", MappingProxyType(dict(self.phases)))
