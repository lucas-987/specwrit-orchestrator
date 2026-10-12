import dataclasses
import logging
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.config import Config, load
from orchestrator.config.effective import Origin, effective, plain, resolve, view
from orchestrator.config.model import (
    Maintenance,
    MaintenanceOverride,
    ProfileOverride,
    ProjectRunner,
    Situation,
)
from orchestrator.core.profiles import UnresolvedSituation

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"


def load_example(tmp_path: Path, *changes: tuple[str, str], append: str = "") -> Config:
    text = EXAMPLE.read_text(encoding="utf-8")
    for old, new in changes:
        assert old in text
        text = text.replace(old, new, 1)
    path = tmp_path / "config.toml"
    path.write_text(text + append, encoding="utf-8")
    return load(path)


def with_project_runner(config: Config, runner: ProjectRunner) -> Config:
    project = dataclasses.replace(config.projects["alpha"], runner=runner)
    return dataclasses.replace(config, projects={**config.projects, "alpha": project})


def test_the_effective_configuration_names_its_project(tmp_path: Path) -> None:
    assert effective(load_example(tmp_path), "alpha").project_id == "alpha"


def test_the_settings_hold_only_what_the_project_sees(tmp_path: Path) -> None:
    settings = effective(load_example(tmp_path), "alpha").settings

    assert all(path[0] not in ("projects", "declared") for path in settings)


def test_the_own_settings_of_a_project_tell_what_the_file_wrote(tmp_path: Path) -> None:
    config = load_example(
        tmp_path,
        ('repositories = ["alpha", "alpha-spec"]', 'repositories = ["alpha"]\nmilestones = "auto"'),
    )

    settings = effective(config, "alpha").settings

    assert {
        name: (settings[("project", name)].value, settings[("project", name)].origin)
        for name in ("tracker_key", "enabled", "repositories", "branch_pattern", "milestones")
    } == {
        "tracker_key": ("ALPHA", Origin.PROJECT),
        "enabled": (True, Origin.DEFAULT),
        "repositories": (("alpha",), Origin.PROJECT),
        "branch_pattern": ("milestone-{milestone_lower}", Origin.DEFAULT),
        "milestones": ("auto", Origin.PROJECT),
    }


@pytest.mark.parametrize(
    ("runner", "group"),
    [
        (ProjectRunner(profiles={"local": ProfileOverride(argv=("a",))}), "profiles"),
        (ProjectRunner(maintenance={"local": MaintenanceOverride(argv=("a",))}), "maintenance"),
    ],
)
def test_a_project_entry_built_by_hand_without_an_image_names_its_path(
    tmp_path: Path, runner: ProjectRunner, group: str
) -> None:
    config = with_project_runner(load_example(tmp_path), runner)

    with pytest.raises(ValueError) as refused:
        effective(config, "alpha")

    assert str(refused.value) == (
        f"projects.alpha.runner.{group}.local.image is missing: "
        "a project entry replaces the global one as a whole"
    )


def test_a_situation_keeps_its_own_timeout(tmp_path: Path) -> None:
    config = load_example(
        tmp_path,
        ('address_review = "address"', 'address_review = { profile = "address", timeout = "2h" }'),
    )

    commands = resolve(effective(config, "alpha"))

    assert commands["address_review"].timeout == timedelta(hours=2)


def test_a_situation_preparing_with_an_unknown_maintenance_profile_names_it(
    tmp_path: Path,
) -> None:
    config = load_example(tmp_path)
    situations = dataclasses.replace(
        config.runner.situations, start_ticket=Situation(profile="implement", prepare=("ghost",))
    )
    config = dataclasses.replace(
        config, runner=dataclasses.replace(config.runner, situations=situations)
    )

    with pytest.raises(UnresolvedSituation) as refused:
        resolve(effective(config, "alpha"))

    assert str(refused.value) == "the maintenance profile 'ghost' does not exist"


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (timedelta(days=1), "1d"),
        (timedelta(days=3), "3d"),
        (timedelta(hours=36), "36h"),
        (timedelta(hours=2), "2h"),
        (timedelta(minutes=90), "90m"),
        (timedelta(minutes=3), "3m"),
        (timedelta(seconds=90), "90s"),
        (timedelta(0), "0s"),
    ],
)
def test_a_duration_is_shown_in_the_largest_unit_that_holds_it_exactly(
    value: timedelta, text: str
) -> None:
    assert plain(value) == text


def test_the_values_of_a_table_are_shown_as_plain_data() -> None:
    assert plain({"a": timedelta(minutes=1), "b": (Path("/x"),)}) == {"a": "1m", "b": ["/x"]}


@pytest.mark.parametrize(("environ", "state"), [({"TRACKER_TOKEN": "v"}, "set"), ({}, "not set")])
def test_the_debug_log_says_whether_a_secret_variable_is_set_without_its_value(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, environ: dict[str, str], state: str
) -> None:
    config = load_example(tmp_path, ('token_env = "JIRA_TOKEN"', 'token_env = "TRACKER_TOKEN"'))

    with caplog.at_level(logging.DEBUG):
        view(effective(config, "alpha"), environ)

    assert f"secret variable TRACKER_TOKEN is {state}" in [r.getMessage() for r in caplog.records]


def test_a_project_maintenance_entry_is_completed_into_a_maintenance_profile(
    tmp_path: Path,
) -> None:
    runner = ProjectRunner(maintenance={"extra": MaintenanceOverride(image="img", argv=("x",))})
    config = with_project_runner(load_example(tmp_path), runner)

    setting = effective(config, "alpha").settings[("runner", "maintenance", "extra")]

    assert setting.value == Maintenance(image="img", argv=("x",))
    assert setting.origin is Origin.PROJECT
