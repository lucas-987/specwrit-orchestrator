from datetime import timedelta
from typing import Any

import pytest

from orchestrator.config import from_mapping
from orchestrator.config.core_view import project_config
from orchestrator.config.effective import UnknownProject
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.project_config import ProjectConfig, SituationConfig
from orchestrator.core.model.values import ProjectId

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
