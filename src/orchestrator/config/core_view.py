"""The configuration of one project as the decision core reads it."""

from orchestrator.config.effective import effective, resolve
from orchestrator.config.model import Config
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.project_config import ProjectConfig, SituationConfig
from orchestrator.core.model.values import ProjectId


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
