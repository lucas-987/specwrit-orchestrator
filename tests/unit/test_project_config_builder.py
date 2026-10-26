from datetime import timedelta

from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.project_config import ProjectConfig, SituationConfig
from orchestrator.core.model.values import ProjectId
from support.configs import a_project_config, with_situation


def test_the_default_project_config_is_that_of_the_minimal_configuration() -> None:
    assert a_project_config() == ProjectConfig(
        project=ProjectId("alpha"),
        max_concurrent=1,
        auto_resume=1,
        retry_backoff=timedelta(minutes=10),
        default_pause=timedelta(hours=1),
        move_refusals_before_hold=3,
        comment_refusals_before_drop=3,
        repositories=("alpha",),
        branch_pattern="milestone-{milestone_lower}",
        situations={
            situation: SituationConfig(
                profile="work", argv=(), prepare=(), timeout=timedelta(hours=3)
            )
            for situation in Situation
        },
    )


def test_a_value_of_the_project_config_can_be_changed() -> None:
    config = a_project_config(max_concurrent=2, auto_resume=0)

    assert (config.max_concurrent, config.auto_resume) == (2, 0)


def test_one_situation_can_be_changed_and_the_others_are_kept() -> None:
    config = with_situation(
        a_project_config(),
        Situation.START_TICKET,
        prepare=("save-partial-state", "reset-workspace"),
        timeout=timedelta(hours=1),
    )

    assert config.situations[Situation.START_TICKET] == SituationConfig(
        profile="work",
        argv=(),
        prepare=("save-partial-state", "reset-workspace"),
        timeout=timedelta(hours=1),
    )
    assert (
        config.situations[Situation.RESUME_TICKET]
        == a_project_config().situations[Situation.RESUME_TICKET]
    )
