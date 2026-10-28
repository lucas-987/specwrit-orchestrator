"""The configuration of one project as the decision core reads it."""

import dataclasses
from typing import Any

from orchestrator.config.effective import effective, resolve
from orchestrator.config.model import Config, Runner
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.project_config import ProjectConfig, SituationConfig
from orchestrator.core.model.values import ProjectId
from orchestrator.parsers import ParserSettings


def project_config(config: Config, project_id: str) -> ProjectConfig:
    """Raises `UnknownProject` for an unknown project, `UnresolvedSituation` for an unresolved
    situation."""
    result = effective(config, project_id)
    settings = result.settings
    commands = resolve(result)
    situations = {}
    for situation in Situation:
        command = commands[situation.value]
        declared = settings[("runner", "situations", situation.value)].value
        situations[situation] = SituationConfig(
            profile=command.profile_name,
            argv=(*command.profile.argv, *command.extra_argv),
            prepare=declared.prepare,
            timeout=command.timeout,
        )
    return ProjectConfig(
        project=ProjectId(project_id),
        max_concurrent=settings[("sessions", "max_concurrent")].value,
        auto_resume=settings[("sessions", "auto_resume")].value,
        retry_backoff=settings[("sessions", "retry_backoff")].value,
        default_pause=settings[("usage_limit", "default_pause")].value,
        move_refusals_before_hold=settings[("tracker", "move_refusals_before_hold")].value,
        comment_refusals_before_drop=settings[("tracker", "comment_refusals_before_drop")].value,
        repositories=settings[("project", "repositories")].value,
        branch_pattern=settings[("project", "branch_pattern")].value,
        situations=situations,
    )


def session_runner(config: Config, project_id: str) -> Runner:
    """The runner settings the project's sessions start with. Raises `UnknownProject`."""
    settings = effective(config, project_id).settings

    def table(name: str) -> dict[str, Any]:
        return {
            path[2]: setting.value
            for path, setting in settings.items()
            if path[1] == name and len(path) == 3 and path[0] == "runner"
        }

    return dataclasses.replace(
        config.runner,
        workspace=settings[("runner", "workspace")].value,
        network=settings[("runner", "network")].value,
        profiles=table("profiles"),
        maintenance=table("maintenance"),
    )


def required_containers(config: Config, project_id: str) -> tuple[str, ...]:
    """The containers that must be running before the project starts a session."""
    containers: tuple[str, ...] = (
        effective(config, project_id).settings[("preconditions", "containers")].value
    )
    return containers


def parser_settings(config: Config, project_id: str) -> ParserSettings:
    """The patterns the output parsers take for the project's sessions. Raises `UnknownProject`."""
    build_patterns: tuple[str, ...] = (
        effective(config, project_id).settings[("metrics", "build_patterns")].value
    )
    return ParserSettings(
        build_patterns=build_patterns, usage_limit_patterns=config.usage_limit.extra_patterns
    )
