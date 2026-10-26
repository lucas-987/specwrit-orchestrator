"""The core's view of a project's configuration, with the values of the minimal configuration."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.project_config import ProjectConfig, SituationConfig
from orchestrator.core.model.values import ProjectId


def a_project_config(**changes: Any) -> ProjectConfig:
    defaults: dict[str, Any] = {
        "project": ProjectId("alpha"),
        "max_concurrent": 1,
        "auto_resume": 1,
        "retry_backoff": timedelta(minutes=10),
        "default_pause": timedelta(hours=1),
        "move_refusals_before_hold": 3,
        "comment_refusals_before_drop": 3,
        "repositories": ("alpha",),
        "branch_pattern": "milestone-{milestone_lower}",
        "situations": {
            situation: SituationConfig(
                profile="work", argv=(), prepare=(), timeout=timedelta(hours=3)
            )
            for situation in Situation
        },
    }
    return ProjectConfig(**(defaults | changes))


def with_situation(config: ProjectConfig, situation: Situation, **changes: Any) -> ProjectConfig:
    situations = dict(config.situations)
    situations[situation] = replace(situations[situation], **changes)
    return replace(config, situations=situations)
