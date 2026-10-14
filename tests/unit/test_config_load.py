import dataclasses
import tomllib
from collections.abc import Callable, Mapping
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from orchestrator.config import Config, ConfigError, Kind, Problem, from_mapping, load

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"

type ProblemsOf = Callable[[dict[str, Any]], list[tuple[str, Kind]]]


@pytest.mark.scenario("M0-S01")
def test_an_invalid_file_is_refused_with_every_faulty_key_named(
    minimal_toml: str, write_config: Callable[[str], Path]
) -> None:
    """An invalid file is refused with every faulty key named."""
    path = write_config(
        minimal_toml
        + '\n[reconcile]\ninterval = "10s"\n'
        + '\n[runner.profiles.implement]\nargv = ["/implement-ticket", "{ticket}"]\n'
    )

    with pytest.raises(ConfigError) as refused:
        load(path)

    named = {(problem.path, problem.kind) for problem in refused.value.problems}
    assert named == {
        ("reconcile.interval", Kind.OUT_OF_RANGE),
        ("runner.profiles.implement.image", Kind.MISSING),
    }


def test_every_kind_of_fault_is_reported_at_once(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["reconcile"] = {"interval": "3 m", "intervall": "3m"}
    minimal_config["orchestrator"] = {"dry_run": "yes"}
    minimal_config["logs"] = {"level": "debug", "session_max_total": "5"}

    assert set(problems_of(minimal_config)) == {
        ("reconcile.interval", Kind.INVALID_FORMAT),
        ("reconcile.intervall", Kind.UNKNOWN_KEY),
        ("orchestrator.dry_run", Kind.WRONG_TYPE),
        ("logs.session_max_total", Kind.INVALID_FORMAT),
    }


def test_a_missing_required_section_and_keys_are_each_named(problems_of: ProblemsOf) -> None:
    assert set(problems_of({"codehost": {"owner": "o"}})) == {
        ("runner", Kind.MISSING),
        ("tracker", Kind.MISSING),
        ("codehost.token_env", Kind.MISSING),
    }


def test_a_value_outside_a_closed_set_is_out_of_range(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["runner"]["profiles"] = {"implement": {"image": "x", "output_format": "xml"}}

    assert ("runner.profiles.implement.output_format", Kind.OUT_OF_RANGE) in problems_of(
        minimal_config
    )


def test_an_unknown_notification_event_is_an_unknown_key(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["notifications"] = {"events": {"ticket.exploded": {"enabled": True}}}

    assert problems_of(minimal_config) == [
        ("notifications.events.ticket.exploded", Kind.UNKNOWN_KEY)
    ]


def test_a_project_override_is_checked_like_a_global_key(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["projects"]["alpha"]["sessions"] = {
        "default_timeout": "1m",
        "auto_resume": 6,
        "retry_backoff": "x",
    }

    assert set(problems_of(minimal_config)) == {
        ("projects.alpha.sessions.default_timeout", Kind.OUT_OF_RANGE),
        ("projects.alpha.sessions.auto_resume", Kind.OUT_OF_RANGE),
        ("projects.alpha.sessions.retry_backoff", Kind.INVALID_FORMAT),
    }


def test_a_project_override_is_parsed_and_not_merged(minimal_config: dict[str, Any]) -> None:
    minimal_config["projects"]["alpha"]["sessions"] = {"default_timeout": "1h"}

    config = from_mapping(minimal_config)

    override = config.projects["alpha"].sessions
    assert override is not None
    assert override.default_timeout == timedelta(hours=1)
    assert config.sessions.default_timeout == timedelta(hours=3)


def test_a_toml_syntax_error_is_reported_with_its_line(
    write_config: Callable[[str], Path],
) -> None:
    path = write_config('[reconcile]\ninterval = "3m"\n\n[runner\nworkspace = "/w"\n')

    with pytest.raises(ConfigError) as refused:
        load(path)

    [problem] = refused.value.problems
    assert problem.kind is Kind.SYNTAX_ERROR
    assert "line 4" in problem.message


def test_an_unreadable_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as refused:
        load(tmp_path / "absent.toml")

    [problem] = refused.value.problems
    assert problem.kind is Kind.UNREADABLE
    assert "absent.toml" in problem.message


def test_a_file_that_is_not_utf8_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b"[runner]\nworkspace = '\xff'\n")

    with pytest.raises(ConfigError) as refused:
        load(path)

    [problem] = refused.value.problems
    assert problem.kind is Kind.SYNTAX_ERROR


def test_the_error_message_lists_every_problem() -> None:
    with pytest.raises(ConfigError) as refused:
        from_mapping({"codehost": {"owner": "o"}})

    lines = str(refused.value).splitlines()
    assert any(line.startswith("- runner: missing") for line in lines)
    assert any(line.startswith("- codehost.token_env: missing") for line in lines)


def test_the_documented_example_loads() -> None:
    config = load(EXAMPLE)

    assert isinstance(config, Config)
    assert config.reconcile.interval == timedelta(minutes=3)
    assert config.runner.profiles["implement"].image == "agent-runner"
    assert config.projects["alpha"].tracker_key == "ALPHA"
    assert config.tracker.states["finished"] == ("Done",)


def test_the_path_may_be_given_as_a_string() -> None:
    assert isinstance(load(str(EXAMPLE)), Config)


def test_a_parsed_document_builds_the_same_configuration_as_its_file() -> None:
    document = tomllib.loads(EXAMPLE.read_text(encoding="utf-8"))

    assert from_mapping(document) == load(EXAMPLE)


def assert_frozen(value: object, where: str) -> int:
    checked = 0
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        for field in dataclasses.fields(value):
            with pytest.raises(dataclasses.FrozenInstanceError):
                setattr(value, field.name, None)
            checked += 1 + assert_frozen(getattr(value, field.name), f"{where}.{field.name}")
    elif isinstance(value, Mapping):
        assert isinstance(value, MappingProxyType), where
        with pytest.raises(TypeError):
            value["new"] = None  # type: ignore[index]
        for key, item in value.items():
            checked += assert_frozen(item, f"{where}.{key}")
    elif isinstance(value, tuple):
        for index, item in enumerate(value):
            checked += assert_frozen(item, f"{where}.{index}")
    else:
        assert not isinstance(value, list | dict | set), where
    return checked


def test_no_field_of_a_loaded_configuration_can_be_mutated() -> None:
    config = load(EXAMPLE)

    assert assert_frozen(config, "config") > 100


def test_the_loaded_configuration_records_the_keys_the_file_sets(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["reconcile"] = {"interval": "3m", "jitter": 10}
    minimal_config["runner"]["profiles"] = {"implement": {"image": "agent-runner"}}

    config = from_mapping(minimal_config)

    assert "reconcile.interval" in config.declared
    assert "reconcile.jitter" in config.declared
    assert "reconcile.max_duration" not in config.declared
    assert "runner.profiles.implement" in config.declared
    assert "tracker.states.ready_to_pick" in config.declared
    assert "projects.alpha.tracker_key" in config.declared


def test_a_path_of_the_wrong_type_is_reported_by_the_schema_alone(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["runner"]["workspace"] = 3

    assert ("runner.workspace", Kind.WRONG_TYPE) in problems_of(minimal_config)


def test_a_document_the_model_cannot_be_built_from_is_still_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The schema and the model are meant to agree; this guards the day they do not.
    monkeypatch.setattr("orchestrator.config.loader.schema_problems", lambda document: [])

    with pytest.raises(ConfigError) as refused:
        from_mapping({"orchestrator": {"dry_run": "yes"}})

    assert refused.value.problems == (
        Problem("", Kind.INVALID_FORMAT, "the configuration could not be built"),
    )


@pytest.mark.parametrize(
    ("written", "expected"),
    [("auto", "auto"), (["M0", "M1"], ("M0", "M1"))],
)
def test_the_milestones_of_a_project_are_auto_or_a_list(
    minimal_config: dict[str, Any], written: str | list[str], expected: str | tuple[str, ...]
) -> None:
    minimal_config["projects"]["alpha"]["milestones"] = written

    assert from_mapping(minimal_config).projects["alpha"].milestones == expected
