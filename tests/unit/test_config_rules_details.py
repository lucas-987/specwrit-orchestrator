import copy
from collections.abc import Callable
from typing import Any

import pytest

from orchestrator.config import Kind, Problem, from_mapping

type Refused = Callable[[dict[str, Any]], tuple[Problem, ...]]

READINESS = {"image": "agent-runner", "argv": ["docker", "-H", "tcp://{sidecar}:2375", "info"]}


def test_a_project_situation_may_prepare_with_a_global_maintenance_profile(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["runner"]["maintenance"] = {"save-partial-state": {"image": "x"}}
    minimal_config["projects"]["alpha"]["runner"]["situations"]["start_ticket"] = {
        "profile": "work",
        "prepare": ["save-partial-state"],
    }

    from_mapping(minimal_config)


def test_a_situation_naming_a_missing_profile_says_it_is_not_a_runner_profile(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"]["situations"] = {"address_review": "adress"}

    assert refused(minimal_config) == (
        Problem(
            "runner.situations.address_review",
            Kind.UNKNOWN_REFERENCE,
            "'adress' is not a runner profile",
        ),
    )


def test_a_prepare_entry_naming_a_missing_profile_says_it_is_not_a_maintenance_profile(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"] |= {
        "profiles": {"implement": {"image": "x"}},
        "maintenance": {"save-partial-state": {"image": "x"}},
        "situations": {
            "resume_ticket": {"profile": "implement", "prepare": ["save-partial-state", "gone"]}
        },
    }

    assert refused(minimal_config) == (
        Problem(
            "runner.situations.resume_ticket.prepare.1",
            Kind.UNKNOWN_REFERENCE,
            "'gone' is not a maintenance profile",
        ),
    )


def test_every_project_missing_a_situation_is_reported(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    alpha = minimal_config["projects"]["alpha"]
    del alpha["runner"]["situations"]["address_review"]
    minimal_config["projects"]["beta"] = {
        **copy.deepcopy(alpha),
        "tracker_key": "BETA",
        "repositories": ["beta"],
    }

    message = "no profile for this situation, globally or for the project"
    assert refused(minimal_config) == (
        Problem("projects.alpha.runner.situations.address_review", Kind.MISSING, message),
        Problem("projects.beta.runner.situations.address_review", Kind.MISSING, message),
    )


@pytest.mark.parametrize("group", ["profiles", "maintenance"])
def test_a_project_entry_without_an_image_says_it_replaces_the_global_one(
    minimal_config: dict[str, Any], refused: Refused, group: str
) -> None:
    alpha = minimal_config["projects"]["alpha"]["runner"]
    alpha.setdefault(group, {})["local"] = {"argv": ["a"]}

    assert refused(minimal_config) == (
        Problem(
            f"projects.alpha.runner.{group}.local.image",
            Kind.MISSING,
            "a project entry replaces the global one as a whole",
        ),
    )


def test_one_unknown_placeholder_is_named_in_the_singular(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"]["profiles"] = {"implement": {"image": "x", "argv": ["/x", "{a}"]}}

    assert refused(minimal_config) == (
        Problem(
            "runner.profiles.implement.argv.1", Kind.UNKNOWN_PLACEHOLDER, "unknown placeholder {a}"
        ),
    )


def test_several_unknown_placeholders_are_named_in_the_plural_in_order(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"]["profiles"] = {"implement": {"image": "x", "argv": ["/x", "{a}-{b}"]}}

    assert refused(minimal_config) == (
        Problem(
            "runner.profiles.implement.argv.1",
            Kind.UNKNOWN_PLACEHOLDER,
            "unknown placeholders {a}, {b}",
        ),
    )


def test_a_missing_sidecar_names_the_profiles_asking_for_it(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"] |= {
        "profiles": {"implement": {"image": "x", "sidecar": True}},
        "sidecar": {"readiness": READINESS},
    }
    minimal_config["projects"]["alpha"]["runner"]["profiles"]["big"] = {
        "image": "x",
        "sidecar": True,
    }

    assert refused(minimal_config) == (
        Problem(
            "runner.sidecar.image",
            Kind.MISSING,
            "needed by runner.profiles.implement, projects.alpha.runner.profiles.big",
        ),
    )


def test_telegram_without_its_variables_says_when_they_are_required(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["notifications"] = {"channels": ["telegram"]}

    message = "required when telegram is a channel"
    assert refused(minimal_config) == (
        Problem("notifications.telegram.chat_id_env", Kind.MISSING, message),
        Problem("notifications.telegram.token_env", Kind.MISSING, message),
    )
