from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from orchestrator.config import from_mapping
from orchestrator.config.core_view import (
    parser_settings,
    project_config,
    required_containers,
    session_runner,
)
from orchestrator.config.effective import UnknownProject
from orchestrator.config.model import Maintenance, Profile
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.project_config import ProjectConfig, SituationConfig
from orchestrator.core.model.values import ProjectId
from orchestrator.parsers import ParserSettings

BETA = {"tracker_key": "BETA", "repositories": ["beta", "beta-docs"]}


def view_of(document: dict[str, Any], project: str = "alpha") -> ProjectConfig:
    return project_config(from_mapping(document), project)


def test_the_view_of_the_minimal_configuration_has_the_documented_defaults(
    minimal_config: dict[str, Any],
) -> None:
    assert view_of(minimal_config) == ProjectConfig(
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
                profile="work",
                argv=(),
                prepare=(),
                timeout=timedelta(hours=3),
            )
            for situation in Situation
        },
    )


def test_every_situation_has_profile_work_no_prepare_no_argument_and_the_default_timeout(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["sessions"] = {"default_timeout": "5h"}

    situations = view_of(minimal_config).situations

    assert {
        situation: (config.profile, config.prepare, config.argv, config.timeout)
        for situation, config in situations.items()
    } == {
        situation: ("work", (), (), timedelta(hours=5))
        for situation in (
            Situation.START_TICKET,
            Situation.RESUME_TICKET,
            Situation.ADDRESS_REVIEW,
            Situation.PUBLISH_MILESTONE,
        )
    }


def test_the_situations_of_the_view_are_read_only(minimal_config: dict[str, Any]) -> None:
    situations = view_of(minimal_config).situations

    with pytest.raises(TypeError):
        situations[Situation.START_TICKET] = situations[Situation.RESUME_TICKET]  # type: ignore[index]


def test_a_project_override_of_the_resumptions_and_the_backoff_is_the_value_of_its_view(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["sessions"] = {"auto_resume": 1, "retry_backoff": "10m"}
    minimal_config["projects"]["alpha"]["sessions"] = {"auto_resume": 3, "retry_backoff": "30m"}
    minimal_config["projects"]["beta"] = BETA | {
        "runner": minimal_config["projects"]["alpha"]["runner"]
    }

    alpha = view_of(minimal_config, "alpha")
    beta = view_of(minimal_config, "beta")

    assert (alpha.auto_resume, alpha.retry_backoff) == (3, timedelta(minutes=30))
    assert (beta.auto_resume, beta.retry_backoff) == (1, timedelta(minutes=10))


def test_the_global_concurrency_and_default_pause_are_the_values_of_the_view(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["sessions"] = {"max_concurrent": 2}
    minimal_config["usage_limit"] = {"default_pause": "90m"}

    view = view_of(minimal_config)

    assert (view.max_concurrent, view.default_pause) == (2, timedelta(minutes=90))


def test_the_refusals_before_a_hold_are_the_global_value_of_the_view(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["tracker"]["move_refusals_before_hold"] = 7

    assert view_of(minimal_config).move_refusals_before_hold == 7


def test_the_refusals_before_a_drop_are_the_global_value_of_the_view(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["tracker"]["comment_refusals_before_drop"] = 9

    assert view_of(minimal_config).comment_refusals_before_drop == 9


def test_the_repositories_and_the_branch_pattern_of_the_project_are_in_its_view(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["projects"]["alpha"]["repositories"] = ["alpha", "alpha-spec"]
    minimal_config["projects"]["alpha"]["branch_pattern"] = "release-{milestone}"

    view = view_of(minimal_config)

    assert (view.repositories, view.branch_pattern) == (
        ("alpha", "alpha-spec"),
        "release-{milestone}",
    )


def test_a_situation_with_its_own_timeout_uses_it_over_its_profiles(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["projects"]["alpha"]["runner"]["profiles"]["work"]["timeout"] = "2h"
    minimal_config["projects"]["alpha"]["runner"]["situations"]["start_ticket"] = {
        "profile": "work",
        "timeout": "1h",
    }

    assert view_of(minimal_config).situations[Situation.START_TICKET].timeout == timedelta(hours=1)


def test_a_situation_without_timeout_falls_back_to_the_timeout_of_its_profile(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["projects"]["alpha"]["runner"]["profiles"]["work"]["timeout"] = "2h"

    assert view_of(minimal_config).situations[Situation.RESUME_TICKET].timeout == timedelta(hours=2)


def test_a_situation_and_a_profile_without_timeout_fall_back_to_the_default_timeout(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["sessions"] = {"default_timeout": "4h"}

    assert view_of(minimal_config).situations[Situation.ADDRESS_REVIEW].timeout == timedelta(
        hours=4
    )


def test_the_extra_arguments_of_a_situation_follow_the_argument_template_of_its_profile(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["projects"]["alpha"]["runner"]["profiles"]["work"]["argv"] = [
        "/start-ticket",
        "{ticket}",
    ]
    minimal_config["projects"]["alpha"]["runner"]["situations"]["start_ticket"] = {
        "profile": "work",
        "extra_argv": ["--fast", "{milestone}"],
    }

    situations = view_of(minimal_config).situations

    assert situations[Situation.START_TICKET].argv == (
        "/start-ticket",
        "{ticket}",
        "--fast",
        "{milestone}",
    )
    assert situations[Situation.RESUME_TICKET].argv == ("/start-ticket", "{ticket}")


def test_the_prepare_steps_of_a_situation_are_its_maintenance_profiles_in_order(
    minimal_config: dict[str, Any],
) -> None:
    runner = minimal_config["projects"]["alpha"]["runner"]
    runner["maintenance"] = {
        "save-partial-state": {"image": "tools"},
        "reset-workspace": {"image": "tools"},
    }
    runner["situations"]["start_ticket"] = {
        "profile": "work",
        "prepare": ["save-partial-state", "reset-workspace"],
    }

    situations = view_of(minimal_config).situations

    assert situations[Situation.START_TICKET].prepare == ("save-partial-state", "reset-workspace")
    assert situations[Situation.RESUME_TICKET].prepare == ()


def test_the_profile_of_a_situation_is_the_one_it_names(minimal_config: dict[str, Any]) -> None:
    runner = minimal_config["projects"]["alpha"]["runner"]
    runner["profiles"]["review"] = {"image": "agent-runner"}
    runner["situations"]["address_review"] = "review"

    situations = view_of(minimal_config).situations

    assert situations[Situation.ADDRESS_REVIEW].profile == "review"
    assert situations[Situation.START_TICKET].profile == "work"


def test_the_view_of_an_unknown_project_is_refused(minimal_config: dict[str, Any]) -> None:
    with pytest.raises(UnknownProject) as refused:
        view_of(minimal_config, "gamma")

    assert refused.value.project == "gamma"
    assert str(refused.value) == "no project 'gamma' in the configuration"


def test_the_runner_of_a_project_is_the_global_one_when_the_project_overrides_nothing(
    minimal_config: dict[str, Any],
) -> None:
    global_runner_config = minimal_config
    global_runner_config["runner"] |= global_runner_config["projects"]["alpha"].pop("runner")
    config = from_mapping(global_runner_config)

    assert session_runner(config, "alpha") == config.runner


def test_the_runner_of_a_project_takes_its_workspace_network_and_profiles(
    minimal_config: dict[str, Any],
) -> None:
    alpha = minimal_config["projects"]["alpha"]
    alpha["runner"]["workspace"] = "/srv/alpha"
    alpha["runner"]["network"] = "alpha-net"
    alpha["runner"]["profiles"]["review"] = {"image": "reviewer", "cpus": "2"}
    alpha["runner"]["maintenance"] = {"clone": {"image": "git", "argv": ["clone"]}}
    minimal_config["runner"]["profiles"] = {"shared": {"image": "shared-runner"}}

    runner = session_runner(from_mapping(minimal_config), "alpha")

    assert (runner.workspace, runner.network) == (Path("/srv/alpha"), "alpha-net")
    assert runner.profiles == {
        "shared": Profile(image="shared-runner"),
        "work": Profile(image="agent-runner"),
        "review": Profile(image="reviewer", cpus="2"),
    }
    assert runner.maintenance == {"clone": Maintenance(image="git", argv=("clone",))}


def test_the_session_runner_of_an_unknown_project_is_refused(
    minimal_config: dict[str, Any],
) -> None:
    with pytest.raises(UnknownProject):
        session_runner(from_mapping(minimal_config), "gamma")


def test_a_project_requires_no_container_by_default(minimal_config: dict[str, Any]) -> None:
    assert required_containers(from_mapping(minimal_config), "alpha") == ()


def test_a_project_requires_the_containers_of_its_own_list_else_the_global_one(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["preconditions"] = {"containers": ["registry"]}
    minimal_config["projects"]["beta"] = BETA | {
        "runner": minimal_config["projects"]["alpha"]["runner"]
    }
    minimal_config["projects"]["alpha"]["preconditions"] = {"containers": ["cache", "db"]}
    config = from_mapping(minimal_config)

    assert required_containers(config, "alpha") == ("cache", "db")
    assert required_containers(config, "beta") == ("registry",)


def test_a_project_has_no_build_nor_usage_limit_pattern_by_default(
    minimal_config: dict[str, Any],
) -> None:
    assert parser_settings(from_mapping(minimal_config), "alpha") == ParserSettings()


def test_the_parsers_read_the_global_build_and_usage_limit_patterns(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["metrics"] = {"build_patterns": ["mvnw .*verify"]}
    minimal_config["usage_limit"] = {"extra_patterns": ["quota exhausted"]}

    assert parser_settings(from_mapping(minimal_config), "alpha") == ParserSettings(
        build_patterns=("mvnw .*verify",), usage_limit_patterns=("quota exhausted",)
    )


def test_the_build_patterns_of_a_project_replace_the_global_ones(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["metrics"] = {"build_patterns": ["mvnw .*verify"]}
    minimal_config["projects"]["alpha"]["metrics"] = {"build_patterns": ["make test"]}

    assert parser_settings(from_mapping(minimal_config), "alpha").build_patterns == ("make test",)


def test_the_parser_settings_of_an_unknown_project_are_refused(
    minimal_config: dict[str, Any],
) -> None:
    with pytest.raises(UnknownProject):
        parser_settings(from_mapping(minimal_config), "gamma")
