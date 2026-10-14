import dataclasses
import tomllib
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType

import pytest

from orchestrator.config import Config, ConfigError, Kind, Problem, from_mapping, load

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"

IMPLEMENT_IMAGE = 'image = "agent-runner"\nargv = ["/implement-ticket", "{ticket}"]'
IMPLEMENT_NO_IMAGE = 'argv = ["/implement-ticket", "{ticket}"]'


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def example_with(tmp_path: Path, old: str, new: str) -> Path:
    text = EXAMPLE.read_text(encoding="utf-8")
    assert old in text
    return write(tmp_path, text.replace(old, new, 1))


def problems_of(path: Path) -> set[tuple[str, Kind]]:
    with pytest.raises(ConfigError) as caught:
        load(path)
    return {(problem.path, problem.kind) for problem in caught.value.problems}


@pytest.mark.scenario("M0-S01")
def test_an_invalid_file_is_refused_with_every_faulty_key_named(tmp_path: Path) -> None:
    """An invalid file is refused with every faulty key named."""
    text = EXAMPLE.read_text(encoding="utf-8")
    text = text.replace('[reconcile]\ninterval = "3m"', '[reconcile]\ninterval = "10s"', 1)
    text = text.replace(IMPLEMENT_IMAGE, IMPLEMENT_NO_IMAGE, 1)
    path = write(tmp_path, text)

    with pytest.raises(ConfigError) as refused:
        load(path)

    named = {(problem.path, problem.kind) for problem in refused.value.problems}
    assert named == {
        ("reconcile.interval", Kind.OUT_OF_RANGE),
        ("runner.profiles.implement.image", Kind.MISSING),
    }


def test_every_kind_of_fault_is_reported_at_once(tmp_path: Path) -> None:
    text = EXAMPLE.read_text(encoding="utf-8")
    text = text.replace('interval = "3m"', 'interval = "3 m"\nintervall = "3m"', 1)
    text += (
        '\n[orchestrator]\ndry_run = "yes"\n\n[logs]\nlevel = "debug"\nsession_max_total = "5"\n'
    )
    path = write(tmp_path, text)

    assert problems_of(path) == {
        ("reconcile.interval", Kind.INVALID_FORMAT),
        ("reconcile.intervall", Kind.UNKNOWN_KEY),
        ("orchestrator.dry_run", Kind.WRONG_TYPE),
        ("logs.session_max_total", Kind.INVALID_FORMAT),
    }


def test_a_missing_required_section_and_keys_are_each_named(tmp_path: Path) -> None:
    path = write(tmp_path, '[codehost]\nowner = "o"\n')

    assert problems_of(path) == {
        ("runner", Kind.MISSING),
        ("tracker", Kind.MISSING),
        ("codehost.token_env", Kind.MISSING),
    }


def test_a_value_outside_a_closed_set_is_out_of_range(tmp_path: Path) -> None:
    path = example_with(tmp_path, 'output_format = "claude-stream-json"', 'output_format = "xml"')

    assert ("runner.profiles.implement.output_format", Kind.OUT_OF_RANGE) in problems_of(path)


def test_an_unknown_notification_event_is_an_unknown_key(tmp_path: Path) -> None:
    path = example_with(
        tmp_path,
        'channels = ["telegram"]',
        'channels = ["telegram"]\nevents = { "ticket.exploded" = { enabled = true } }',
    )

    assert problems_of(path) == {("notifications.events.ticket.exploded", Kind.UNKNOWN_KEY)}


def test_a_project_override_is_checked_like_a_global_key(tmp_path: Path) -> None:
    path = example_with(
        tmp_path,
        'repositories = ["alpha", "alpha-spec"]',
        'repositories = ["alpha", "alpha-spec"]\n\n[projects.alpha.sessions]\n'
        'default_timeout = "1m"\nauto_resume = 6\nretry_backoff = "x"',
    )

    assert problems_of(path) == {
        ("projects.alpha.sessions.default_timeout", Kind.OUT_OF_RANGE),
        ("projects.alpha.sessions.auto_resume", Kind.OUT_OF_RANGE),
        ("projects.alpha.sessions.retry_backoff", Kind.INVALID_FORMAT),
    }


def test_a_project_override_is_parsed_and_not_merged(tmp_path: Path) -> None:
    path = example_with(
        tmp_path,
        'repositories = ["alpha", "alpha-spec"]',
        'repositories = ["alpha", "alpha-spec"]\n\n[projects.alpha.sessions]\n'
        'default_timeout = "1h"',
    )

    config = load(path)

    override = config.projects["alpha"].sessions
    assert override is not None
    assert override.default_timeout == timedelta(hours=1)
    assert config.sessions.default_timeout == timedelta(hours=3)


def test_a_toml_syntax_error_is_reported_with_its_line(tmp_path: Path) -> None:
    path = write(tmp_path, '[reconcile]\ninterval = "3m"\n\n[runner\nworkspace = "/w"\n')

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

    [(_, kind)] = problems_of(path)

    assert kind is Kind.SYNTAX_ERROR


def test_the_error_message_lists_every_problem(tmp_path: Path) -> None:
    path = write(tmp_path, '[codehost]\nowner = "o"\n')

    with pytest.raises(ConfigError) as refused:
        load(path)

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


def test_the_loaded_configuration_records_the_keys_the_file_sets(tmp_path: Path) -> None:
    path = example_with(tmp_path, 'interval = "3m"', 'interval = "3m"\njitter = 10')

    config = load(path)

    assert "reconcile.interval" in config.declared
    assert "reconcile.jitter" in config.declared
    assert "reconcile.max_duration" not in config.declared
    assert "runner.profiles.implement" in config.declared
    assert "tracker.states.ready_to_pick" in config.declared
    assert "projects.alpha.tracker_key" in config.declared


def test_a_path_of_the_wrong_type_is_reported_by_the_schema_alone(tmp_path: Path) -> None:
    path = example_with(tmp_path, 'workspace = "/var/lib/agents/workspace"', "workspace = 3")

    assert ("runner.workspace", Kind.WRONG_TYPE) in problems_of(path)


def test_a_document_the_model_cannot_be_built_from_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The schema and the model are meant to agree; this guards the day they do not.
    monkeypatch.setattr("orchestrator.config.loader.schema_problems", lambda document: [])
    path = write(tmp_path, '[orchestrator]\ndry_run = "yes"\n')

    with pytest.raises(ConfigError) as refused:
        load(path)

    assert refused.value.problems == (
        Problem("", Kind.INVALID_FORMAT, "the configuration could not be built"),
    )


@pytest.mark.parametrize(
    ("written", "expected"),
    [('"auto"', "auto"), ('["M0", "M1"]', ("M0", "M1"))],
)
def test_the_milestones_of_a_project_are_auto_or_a_list(
    tmp_path: Path, written: str, expected: str | tuple[str, ...]
) -> None:
    path = example_with(
        tmp_path, "[projects.alpha]\n", f"[projects.alpha]\nmilestones = {written}\n"
    )

    assert load(path).projects["alpha"].milestones == expected
