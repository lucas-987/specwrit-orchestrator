import dataclasses
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from orchestrator.config import Config, from_mapping
from orchestrator.config.diff import RESTART_KEYS, Change, Mode, diff
from orchestrator.config.model import Project, ProjectReconcile
from orchestrator.config.units import Size


@pytest.fixture
def running(global_runner_config: dict[str, Any]) -> Config:
    return from_mapping(global_runner_config)


def with_value(config: Config, section: str, name: str, value: Any) -> Config:
    changed = dataclasses.replace(getattr(config, section), **{name: value})
    return dataclasses.replace(config, **{section: changed})


def test_a_changed_hot_key_is_listed_with_both_values(running: Config) -> None:
    candidate = with_value(running, "reconcile", "interval", timedelta(minutes=1))

    assert diff(running, candidate) == (
        Change("reconcile.interval", timedelta(minutes=3), timedelta(minutes=1), Mode.HOT),
    )


@pytest.mark.parametrize(
    ("section", "name", "value"),
    [
        ("orchestrator", "state_dir", Path("/var/lib/other")),
        ("orchestrator", "start_paused", True),
        ("tracker", "kind", "other"),
        ("codehost", "kind", "other"),
        ("api", "socket", Path("/run/other.sock")),
        ("api", "allowed_uids", (0, 1000)),
        ("api", "max_request_size", Size(1024)),
    ],
)
def test_the_keys_that_need_a_restart_are_classified_as_such(
    running: Config, section: str, name: str, value: Any
) -> None:
    candidate = with_value(running, section, name, value)

    [change] = diff(running, candidate)

    assert change.key == f"{section}.{name}"
    assert change.mode is Mode.RESTART
    assert change.new == value


def test_the_restart_keys_are_exactly_the_documented_ones() -> None:
    assert {
        "orchestrator.state_dir",
        "orchestrator.start_paused",
        "tracker.kind",
        "codehost.kind",
        "api.socket",
        "api.allowed_uids",
        "api.max_request_size",
    } == RESTART_KEYS


def test_a_key_that_is_not_documented_as_restart_is_hot(running: Config) -> None:
    candidate = with_value(running, "orchestrator", "dry_run", True)

    [change] = diff(running, candidate)

    assert (change.key, change.mode) == ("orchestrator.dry_run", Mode.HOT)


def test_a_changed_number_of_refusals_before_a_comment_is_dropped_is_hot(running: Config) -> None:
    candidate = with_value(running, "tracker", "comment_refusals_before_drop", 5)

    assert diff(running, candidate) == (
        Change("tracker.comment_refusals_before_drop", 3, 5, Mode.HOT),
    )


def test_a_changed_project_key_is_listed_under_its_project(running: Config) -> None:
    alpha = running.projects["alpha"]
    projects = {
        "alpha": dataclasses.replace(alpha, repositories=("alpha", "alpha-spec"), enabled=False)
    }
    candidate = dataclasses.replace(running, projects=projects)

    assert diff(running, candidate) == (
        Change("projects.alpha.enabled", True, False, Mode.HOT),
        Change("projects.alpha.repositories", ("alpha",), ("alpha", "alpha-spec"), Mode.HOT),
    )


def test_an_added_project_lists_each_of_its_keys_with_no_old_value(running: Config) -> None:
    beta = Project(tracker_key="BETA", repositories=("beta",))
    candidate = dataclasses.replace(running, projects={**running.projects, "beta": beta})

    changes = {change.key: change for change in diff(running, candidate)}

    assert changes["projects.beta.tracker_key"] == Change(
        "projects.beta.tracker_key", None, "BETA", Mode.HOT
    )
    assert all(change.old is None for change in changes.values())
    assert all(change.mode is Mode.HOT for change in changes.values())


def test_a_removed_project_lists_each_of_its_keys_with_no_new_value(running: Config) -> None:
    candidate = dataclasses.replace(running, projects={})

    changes = diff(running, candidate)

    assert Change("projects.alpha.tracker_key", "ALPHA", None, Mode.HOT) in changes
    assert all(change.new is None for change in changes)


def test_a_project_override_appearing_is_listed_key_by_key(running: Config) -> None:
    alpha = dataclasses.replace(
        running.projects["alpha"], reconcile=ProjectReconcile(interval=timedelta(minutes=1))
    )
    candidate = dataclasses.replace(running, projects={"alpha": alpha})

    assert diff(running, candidate) == (
        Change("projects.alpha.reconcile.interval", None, timedelta(minutes=1), Mode.HOT),
    )


def test_a_changed_runner_profile_is_listed_key_by_key(running: Config) -> None:
    profiles = dict(running.runner.profiles)
    profiles["work"] = dataclasses.replace(profiles["work"], image="other-runner")
    runner = dataclasses.replace(running.runner, profiles=profiles)
    candidate = dataclasses.replace(running, runner=runner)

    [change] = diff(running, candidate)

    assert change == Change(
        "runner.profiles.work.image",
        running.runner.profiles["work"].image,
        "other-runner",
        Mode.HOT,
    )


def test_a_secret_is_compared_by_its_variable_name(
    running: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JIRA_TOKEN", "s3cr3t-value")
    monkeypatch.setenv("OTHER_TOKEN", "an0ther-s3cr3t")
    candidate = with_value(running, "tracker", "token_env", "OTHER_TOKEN")

    changes = diff(running, candidate)

    assert changes == (Change("tracker.token_env", "JIRA_TOKEN", "OTHER_TOKEN", Mode.HOT),)
    assert "s3cr3t" not in repr(changes)


def test_the_changes_are_ordered_by_key(running: Config) -> None:
    candidate = with_value(running, "sessions", "max_concurrent", 2)
    candidate = with_value(candidate, "health", "degraded_after", 4)
    candidate = with_value(candidate, "api", "socket", Path("/run/other.sock"))

    keys = [change.key for change in diff(running, candidate)]

    assert keys == sorted(keys)


# The fixture is an immutable configuration, shared safely by every example.
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    interval=st.integers(min_value=30, max_value=3600),
    jitter=st.integers(min_value=0, max_value=50),
    level=st.sampled_from(["debug", "info", "warning", "error"]),
    enabled=st.booleans(),
    containers=st.lists(st.text(min_size=1, max_size=8), max_size=3),
)
def test_diff_of_identical_configurations_is_empty(
    running: Config, interval: int, jitter: int, level: str, enabled: bool, containers: list[str]
) -> None:
    a = with_value(running, "reconcile", "interval", timedelta(seconds=interval))
    a = with_value(a, "reconcile", "jitter", jitter)
    a = with_value(a, "logs", "level", level)
    a = with_value(a, "preconditions", "containers", tuple(containers))
    alpha = dataclasses.replace(a.projects["alpha"], enabled=enabled)
    a = dataclasses.replace(a, projects={"alpha": alpha})

    assert diff(a, dataclasses.replace(a)) == ()


@dataclasses.dataclass(frozen=True)
class Leaf:
    value: int


def test_a_value_that_becomes_a_table_is_one_change_not_one_per_key() -> None:
    assert diff({"a": 3}, {"a": {"b": 1, "c": 2}}) == (Change("a", 3, {"b": 1, "c": 2}, Mode.HOT),)


def test_a_table_that_becomes_a_value_is_one_change_not_one_per_key() -> None:
    assert diff({"a": {"b": 1}}, {"a": 3}) == (Change("a", {"b": 1}, 3, Mode.HOT),)


def test_a_value_that_becomes_a_record_is_one_change_not_one_per_field() -> None:
    assert diff({"a": 3}, {"a": Leaf(1)}) == (Change("a", 3, Leaf(1), Mode.HOT),)


def test_a_table_appearing_lists_each_of_its_keys_with_no_old_value() -> None:
    assert diff({}, {"a": {"b": 1, "c": 2}}) == (
        Change("a.b", None, 1, Mode.HOT),
        Change("a.c", None, 2, Mode.HOT),
    )


def test_a_table_disappearing_lists_each_of_its_keys_with_no_new_value() -> None:
    assert diff({"a": {"b": 1}}, {}) == (Change("a.b", 1, None, Mode.HOT),)
