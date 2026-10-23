"""The part of the configuration of one project that the decision rules read."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType

from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import ProjectId


@dataclass(frozen=True, kw_only=True)
class SituationConfig:
    """What a situation runs: its profile, the profile's argument template followed by the
    situation's extra arguments, the maintenance steps to run first, and its timeout."""

    profile: str
    argv: tuple[str, ...]
    prepare: tuple[str, ...]
    timeout: timedelta


@dataclass(frozen=True, kw_only=True)
class ProjectConfig:
    project: ProjectId
    max_concurrent: int
    auto_resume: int
    retry_backoff: timedelta
    default_pause: timedelta
    move_refusals_before_hold: int
    comment_refusals_before_drop: int
    repositories: tuple[str, ...]
    branch_pattern: str
    situations: Mapping[Situation, SituationConfig]

    def __post_init__(self) -> None:
        object.__setattr__(self, "situations", MappingProxyType(dict(self.situations)))
