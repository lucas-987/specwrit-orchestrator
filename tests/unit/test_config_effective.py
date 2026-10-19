import copy
import dataclasses
import json
import logging
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from orchestrator.config import Config, from_mapping
from orchestrator.config.effective import Origin, UnknownProject, effective, resolve, view
from orchestrator.config.model import Maintenance, Profile
from orchestrator.core.session.profiles import SituationWithoutProfile

BETA = {"tracker_key": "BETA", "repositories": ["beta"]}
ADDRESS_ALPHA = {
    "profiles": {
        "address-alpha": {
            "image": "agent-runner-gh",
            "argv": ["/address-ticket-review", "{ticket}"],
        }
    },
    "situations": {"address_review": "address-alpha"},
}


def flat(view_: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    leaves: dict[str, Any] = {}
    for key, node in view_.items():
        if isinstance(node, dict) and "origin" in node:
            leaves[prefix + key] = node
        elif isinstance(node, dict):
            leaves.update(flat(node, f"{prefix}{key}."))
    return leaves


@pytest.mark.scenario("M0-S03")
def test_a_project_value_wins_over_the_global_value(global_runner_config: dict[str, Any]) -> None:
    """A project value wins over the global value."""
    global_runner_config["sessions"] = {"default_timeout": "3h"}
    global_runner_config["projects"]["alpha"]["sessions"] = {"default_timeout": "5h"}
    global_runner_config["projects"]["beta"] = BETA
    config = from_mapping(global_runner_config)

    alpha = effective(config, "alpha").settings[("sessions", "default_timeout")]
    beta = effective(config, "beta").settings[("sessions", "default_timeout")]

    assert (alpha.value, alpha.origin) == (timedelta(hours=5), Origin.PROJECT)
    assert (beta.value, beta.origin) == (timedelta(hours=3), Origin.GLOBAL)


def test_a_value_the_file_does_not_set_has_the_origin_default(
    global_runner_config: dict[str, Any],
) -> None:
    global_runner_config["reconcile"] = {"interval": "3m"}

    settings = effective(from_mapping(global_runner_config), "alpha").settings

    assert settings[("reconcile", "max_duration")].origin is Origin.DEFAULT
    assert settings[("reconcile", "interval")].origin is Origin.GLOBAL


def test_a_value_equal_to_its_default_but_written_in_the_file_is_global(
    global_runner_config: dict[str, Any],
) -> None:
    global_runner_config["reconcile"] = {"max_duration": "2m"}

    setting = effective(from_mapping(global_runner_config), "alpha").settings[
        ("reconcile", "max_duration")
    ]

    assert (setting.value, setting.origin) == (timedelta(minutes=2), Origin.GLOBAL)


def test_a_project_table_is_merged_key_by_key(global_runner_config: dict[str, Any]) -> None:
    global_runner_config["projects"]["alpha"]["tracker"] = {
        "model": {"ticket_issue_type": "Story"},
        "states": {"finished": ["Closed"]},
    }

    settings = effective(from_mapping(global_runner_config), "alpha").settings

    assert settings[("tracker", "model", "ticket_issue_type")].value == "Story"
    assert settings[("tracker", "model", "ticket_issue_type")].origin is Origin.PROJECT
    assert settings[("tracker", "model", "milestone_issue_type")].value == "Epic"
    assert settings[("tracker", "model", "milestone_issue_type")].origin is Origin.GLOBAL
    assert settings[("tracker", "states", "finished")].value == ("Closed",)
    assert settings[("tracker", "states", "finished")].origin is Origin.PROJECT
    assert settings[("tracker", "states", "ready_to_pick")].value == ("Ready",)
    assert settings[("tracker", "states", "ready_to_pick")].origin is Origin.GLOBAL


def test_a_project_list_replaces_the_global_list_as_a_whole(
    global_runner_config: dict[str, Any],
) -> None:
    global_runner_config["preconditions"] = {"containers": ["egress-proxy"]}
    global_runner_config["projects"]["alpha"]["preconditions"] = {"containers": ["db"]}

    settings = effective(from_mapping(global_runner_config), "alpha").settings

    assert settings[("preconditions", "containers")].value == ("db",)
    assert settings[("preconditions", "containers")].origin is Origin.PROJECT


def test_a_project_profile_replaces_the_global_profile_of_the_same_name_as_a_whole(
    global_runner_config: dict[str, Any],
) -> None:
    global_runner_config["runner"]["profiles"]["implement"] = {
        "image": "agent-runner",
        "timeout": "1h",
    }
    global_runner_config["projects"]["alpha"]["runner"] = {
        "profiles": {"implement": {"image": "alpha-runner"}}
    }
    global_runner_config["projects"]["beta"] = BETA
    config = from_mapping(global_runner_config)

    alpha = effective(config, "alpha").settings[("runner", "profiles", "implement")]
    beta = effective(config, "beta").settings[("runner", "profiles", "implement")]

    assert alpha.origin is Origin.PROJECT
    assert alpha.value == Profile(image="alpha-runner")
    assert beta.origin is Origin.GLOBAL
    assert beta.value.timeout == timedelta(hours=1)


def test_a_project_without_overrides_sees_the_global_situations(
    global_runner_config: dict[str, Any],
) -> None:
    global_runner_config["projects"]["beta"] = BETA

    settings = effective(from_mapping(global_runner_config), "beta").settings

    assert settings[("runner", "situations", "address_review")].origin is Origin.GLOBAL


def test_the_effective_values_cannot_be_changed(global_runner_config: dict[str, Any]) -> None:
    result = effective(from_mapping(global_runner_config), "alpha")

    with pytest.raises(TypeError):
        result.settings[("x",)] = None  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.settings[("reconcile", "interval")].origin = Origin.PROJECT  # type: ignore[misc]


def test_an_unknown_project_is_refused(global_runner_config: dict[str, Any]) -> None:
    with pytest.raises(UnknownProject) as refused:
        effective(from_mapping(global_runner_config), "gamma")

    assert refused.value.project == "gamma"
    assert str(refused.value) == "no project 'gamma' in the configuration"


@pytest.mark.scenario("M0-S09")
def test_a_project_uses_its_own_profile_for_one_situation(
    global_runner_config: dict[str, Any],
) -> None:
    """A project uses its own profile for one situation."""
    global_runner_config["projects"]["alpha"]["runner"] = ADDRESS_ALPHA
    config = from_mapping(global_runner_config)

    commands = resolve(effective(config, "alpha"))

    assert commands["address_review"].profile_name == "address-alpha"
    assert commands["address_review"].profile.image == "agent-runner-gh"
    assert commands["start_ticket"].profile_name == "work"
    assert commands["start_ticket"].profile == config.runner.profiles["work"]


def test_a_situation_resolves_with_its_steps_arguments_and_timeout(
    global_runner_config: dict[str, Any],
) -> None:
    global_runner_config["runner"]["profiles"]["work"]["timeout"] = "2h"
    global_runner_config["runner"]["maintenance"] = {
        "save-partial-state": {"image": "agent-runner"}
    }
    global_runner_config["runner"]["situations"]["resume_ticket"] = {
        "profile": "work",
        "extra_argv": ["--resume"],
        "prepare": ["save-partial-state"],
    }
    global_runner_config["projects"]["beta"] = BETA

    resume = resolve(effective(from_mapping(global_runner_config), "beta"))["resume_ticket"]

    assert resume.extra_argv == ("--resume",)
    assert [step.image for step in resume.prepare] == ["agent-runner"]
    assert isinstance(resume.prepare[0], Maintenance)
    assert resume.timeout == timedelta(hours=2)


def test_the_timeout_falls_back_to_the_session_default(
    global_runner_config: dict[str, Any],
) -> None:
    global_runner_config["runner"]["profiles"] = {
        "work": {"image": "agent-runner", "timeout": "3h"},
        "publish": {"image": "agent-runner"},
    }
    global_runner_config["runner"]["situations"]["publish_milestone"] = "publish"
    global_runner_config["projects"]["alpha"]["sessions"] = {"default_timeout": "5h"}

    commands = resolve(effective(from_mapping(global_runner_config), "alpha"))

    assert commands["publish_milestone"].timeout == timedelta(hours=5)
    assert commands["start_ticket"].timeout == timedelta(hours=3)


def test_a_situation_set_for_every_project_may_be_left_out_of_the_global_table(
    global_runner_config: dict[str, Any],
) -> None:
    del global_runner_config["runner"]["situations"]["address_review"]
    global_runner_config["projects"]["alpha"]["runner"] = ADDRESS_ALPHA
    config = from_mapping(global_runner_config)

    assert resolve(effective(config, "alpha"))["address_review"].profile_name == "address-alpha"


def test_resolving_a_configuration_built_by_hand_without_a_situation_fails(
    global_runner_config: dict[str, Any],
) -> None:
    global_runner_config["projects"]["beta"] = BETA
    config = from_mapping(global_runner_config)
    runner = dataclasses.replace(
        config.runner, situations=dataclasses.replace(config.runner.situations, address_review=None)
    )

    with pytest.raises(SituationWithoutProfile) as refused:
        resolve(effective(dataclasses.replace(config, runner=runner), "beta"))

    assert refused.value.situation == "address_review"


@pytest.mark.scenario("M0-S02")
def test_secrets_are_referenced_by_variable_name_and_never_shown(
    global_runner_config: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    """Secrets are referenced by variable name and never shown."""
    global_runner_config["tracker"]["token_env"] = "TRACKER_TOKEN"
    config = from_mapping(global_runner_config)
    environ = {"TRACKER_TOKEN": "s3cr3t-value"}

    with caplog.at_level(logging.DEBUG):
        answer = view(effective(config, "alpha"), environ)

    leaves = flat(answer)
    assert leaves["tracker.token_env"] == {
        "variable": "TRACKER_TOKEN",
        "set": True,
        "origin": "global",
    }
    assert "s3cr3t-value" not in json.dumps(answer)
    assert all("s3cr3t-value" not in record.getMessage() for record in caplog.records)
    assert all("s3cr3t-value" not in str(record.__dict__) for record in caplog.records)


def test_a_secret_whose_variable_is_absent_is_shown_as_not_set(
    global_runner_config: dict[str, Any],
) -> None:
    global_runner_config["notifications"] = {
        "channels": ["telegram"],
        "telegram": {"token_env": "TELEGRAM_TOKEN", "chat_id_env": "TELEGRAM_CHAT_ID"},
    }
    global_runner_config["health"] = {"heartbeat_url_env": "HEARTBEAT_URL"}

    leaves = flat(view(effective(from_mapping(global_runner_config), "alpha"), {}))

    assert leaves["tracker.email_env"]["set"] is False
    assert leaves["notifications.telegram.chat_id_env"]["variable"] == "TELEGRAM_CHAT_ID"
    assert leaves["health.heartbeat_url_env"]["set"] is False


def test_an_unconfigured_secret_variable_is_shown_as_nothing(
    global_runner_config: dict[str, Any],
) -> None:
    assert "health" not in global_runner_config

    leaves = flat(view(effective(from_mapping(global_runner_config), "alpha"), {}))

    assert leaves["health.heartbeat_url_env"] == {"value": None, "origin": "default"}


def test_the_view_is_plain_serialisable_data_with_an_origin_per_value(
    global_runner_config: dict[str, Any],
) -> None:
    global_runner_config["reconcile"] = {"interval": "3m"}
    global_runner_config["notifications"] = {
        "channels": ["telegram"],
        "telegram": {"token_env": "TELEGRAM_TOKEN", "chat_id_env": "TELEGRAM_CHAT_ID"},
    }
    global_runner_config["projects"]["alpha"]["runner"] = ADDRESS_ALPHA

    answer = view(effective(from_mapping(global_runner_config), "alpha"), {})

    assert json.loads(json.dumps(answer)) == answer
    leaves = flat(answer)
    assert leaves["reconcile.interval"] == {"value": "3m", "origin": "global"}
    assert leaves["sessions.default_timeout"] == {"value": "3h", "origin": "default"}
    assert leaves["runner.situations.address_review"]["origin"] == "project"
    assert leaves["runner.situations.address_review"]["value"]["profile"] == "address-alpha"
    assert leaves["runner.profiles.work"]["value"]["image"] == "agent-runner"
    assert leaves["notifications.channels"] == {"value": ["telegram"], "origin": "global"}


@st.composite
def global_tables(draw: st.DrawFn) -> dict[str, Any]:
    interval = draw(st.integers(30, 3600))
    timeout = draw(st.integers(5, 1440))
    resume = draw(st.integers(0, 5))
    containers = draw(st.lists(st.from_regex(r"[a-z][a-z0-9-]{0,8}", fullmatch=True), max_size=3))
    patterns = draw(st.lists(st.sampled_from(["a", "b+", "c.d"]), max_size=3))
    return {
        "reconcile": {"interval": f"{interval}s"},
        "sessions": {"default_timeout": f"{timeout}m", "auto_resume": resume},
        "preconditions": {"containers": containers},
        "metrics": {"build_patterns": patterns},
    }


def settings_of(config: Config) -> dict[tuple[str, ...], Any]:
    found: dict[tuple[str, ...], Any] = {}

    def walk(node: object, path: tuple[str, ...]) -> None:
        if dataclasses.is_dataclass(node) and len(path) < 3:
            for field in dataclasses.fields(node):
                if field.name not in ("projects", "declared"):
                    walk(getattr(node, field.name), (*path, field.name))
        elif isinstance(node, Mapping):
            for key, item in node.items():
                found[(*path, key)] = item
        else:
            found[path] = node

    walk(config, ())
    return found


# The fixture is only read: each example works on its own copy.
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(global_tables())
def test_merge_is_identity_without_overrides(
    global_runner_config: dict[str, Any], tables: dict[str, Any]
) -> None:
    config = from_mapping(copy.deepcopy(global_runner_config) | tables)

    result = effective(config, "alpha").settings

    for path, value in settings_of(config).items():
        assert result[path].value == value, path
        assert result[path].origin in (Origin.DEFAULT, Origin.GLOBAL), path
