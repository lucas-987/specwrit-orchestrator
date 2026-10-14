import json
import tomllib
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"


def load_schema() -> dict[str, Any]:
    text = resources.files("orchestrator.config").joinpath("config.schema.json").read_text("utf-8")
    schema: dict[str, Any] = json.loads(text)
    return schema


def load_example() -> dict[str, Any]:
    with EXAMPLE.open("rb") as handle:
        return tomllib.load(handle)


def faulty_paths(config: dict[str, Any]) -> set[str]:
    validator = Draft202012Validator(load_schema())
    return {_key_path(error) for error in validator.iter_errors(config)}


def _key_path(error: ValidationError) -> str:
    path = [str(part) for part in error.absolute_path]
    instance: Any = error.instance
    schema: Any = error.schema
    if error.validator == "additionalProperties":
        known = schema.get("properties", {})
        path += sorted(key for key in instance if key not in known)[:1]
    elif error.validator == "required":
        path += [key for key in schema["required"] if key not in instance][:1]
    elif "propertyNames" in error.schema_path:
        path.append(str(instance))
    return ".".join(path)


def mutated(document: dict[str, Any], change: Any) -> dict[str, Any]:
    change(document)
    return document


def test_the_schema_is_a_valid_draft_2020_12_schema() -> None:
    Draft202012Validator.check_schema(load_schema())


def test_the_documented_example_validates() -> None:
    assert faulty_paths(load_example()) == set()


CASES: list[tuple[str, Any, str]] = [
    ("unknown top-level section", lambda c: c.update(extra={}), "extra"),
    ("unknown key", lambda c: c.update(reconcile={"intervall": "3m"}), "reconcile.intervall"),
    (
        "unknown key in a profile",
        lambda c: c["runner"].update(profiles={"implement": {"image": "x", "imag": "x"}}),
        "runner.profiles.implement.imag",
    ),
    ("wrong type", lambda c: c.update(orchestrator={"dry_run": "yes"}), "orchestrator.dry_run"),
    (
        "wrong type of a list",
        lambda c: c.update(preconditions={"containers": "proxy"}),
        "preconditions.containers",
    ),
    (
        "enum value",
        lambda c: c["runner"].update(
            profiles={"implement": {"image": "x", "output_format": "xml"}}
        ),
        "runner.profiles.implement.output_format",
    ),
    ("log level", lambda c: c.update(logs={"level": "verbose"}), "logs.level"),
    ("tracker kind", lambda c: c["tracker"].update(kind="linear"), "tracker.kind"),
    (
        "notification channel",
        lambda c: c.update(notifications={"channels": ["sms"]}),
        "notifications.channels.0",
    ),
    (
        "internal state name",
        lambda c: c["tracker"]["states"].update(sleeping=["Zzz"]),
        "tracker.states.sleeping",
    ),
    (
        "notification event name",
        lambda c: c.update(notifications={"events": {"ticket.exploded": {"enabled": True}}}),
        "notifications.events.ticket.exploded",
    ),
    ("missing workspace", lambda c: c["runner"].pop("workspace"), "runner.workspace"),
    ("missing tracker site", lambda c: c["tracker"].pop("site"), "tracker.site"),
    ("missing token variable", lambda c: c["codehost"].pop("token_env"), "codehost.token_env"),
    ("missing mapping table", lambda c: c["tracker"].pop("states"), "tracker.states"),
    (
        "missing project key",
        lambda c: c["projects"]["alpha"].pop("tracker_key"),
        "projects.alpha.tracker_key",
    ),
    (
        "missing project repositories",
        lambda c: c["projects"]["alpha"].pop("repositories"),
        "projects.alpha.repositories",
    ),
    (
        "missing profile image",
        lambda c: c["runner"].update(profiles={"implement": {"argv": ["a"]}}),
        "runner.profiles.implement.image",
    ),
    (
        "missing maintenance image",
        lambda c: c["runner"].update(maintenance={"save-partial-state": {"argv": ["a"]}}),
        "runner.maintenance.save-partial-state.image",
    ),
    ("jitter above range", lambda c: c.update(reconcile={"jitter": 51}), "reconcile.jitter"),
    (
        "max_concurrent below range",
        lambda c: c.update(sessions={"max_concurrent": 0}),
        "sessions.max_concurrent",
    ),
    (
        "max_concurrent above range",
        lambda c: c.update(sessions={"max_concurrent": 17}),
        "sessions.max_concurrent",
    ),
    (
        "per milestone other than 1",
        lambda c: c.update(sessions={"max_concurrent_per_milestone": 2}),
        "sessions.max_concurrent_per_milestone",
    ),
    (
        "auto_resume above range",
        lambda c: c.update(sessions={"auto_resume": 6}),
        "sessions.auto_resume",
    ),
    ("bad duration", lambda c: c.update(reconcile={"interval": "soon"}), "reconcile.interval"),
    (
        "bad size",
        lambda c: c.update(logs={"session_max_total": "5 gigs"}),
        "logs.session_max_total",
    ),
    ("bad variable name", lambda c: c["tracker"].update(token_env="my token"), "tracker.token_env"),
    (
        "bad quiet hours",
        lambda c: c.update(notifications={"quiet_hours": "25:00-07:00"}),
        "notifications.quiet_hours",
    ),
    (
        "bad project id",
        lambda c: c["projects"].update({"-bad": c["projects"]["alpha"]}),
        "projects.-bad",
    ),
    (
        "bad profile name",
        lambda c: c["runner"].update(profiles={"a b": {"image": "x"}}),
        "runner.profiles.a b",
    ),
    (
        "situation table without profile",
        lambda c: c["runner"].update(situations={"start_ticket": {"extra_argv": []}}),
        "runner.situations.start_ticket",
    ),
    (
        "secret value in a mount",
        lambda c: c["runner"].update(
            profiles={"implement": {"image": "x", "mounts": [{"source": "/a"}]}}
        ),
        "runner.profiles.implement.mounts.0.target",
    ),
    (
        "global-only key in a project",
        lambda c: c["projects"]["alpha"].update(api={"socket": "/x"}),
        "projects.alpha.api",
    ),
    (
        "global-only key in a project section",
        lambda c: c["projects"]["alpha"].update(reconcile={"jitter": 5}),
        "projects.alpha.reconcile.jitter",
    ),
    (
        "global-only session key in a project",
        lambda c: c["projects"]["alpha"].update(sessions={"max_concurrent": 2}),
        "projects.alpha.sessions.max_concurrent",
    ),
    (
        "unknown key in a project runner override",
        lambda c: c["projects"]["alpha"].update(runner={"container_name": "x"}),
        "projects.alpha.runner.container_name",
    ),
]


@pytest.mark.parametrize(
    ("change", "path"), [case[1:] for case in CASES], ids=[case[0] for case in CASES]
)
def test_the_schema_refuses_the_faulty_file_at_the_faulty_key(
    minimal_config: dict[str, Any], change: Any, path: str
) -> None:
    assert path in faulty_paths(mutated(minimal_config, change))


NEW_TRANSITIONS = ["start", "resume", "submit", "block"]


def _global_transitions(config: dict[str, Any]) -> dict[str, str]:
    table: dict[str, str] = config["tracker"]["transitions"]
    return table


def _project_transitions(config: dict[str, Any]) -> dict[str, str]:
    tracker = config["projects"]["alpha"].setdefault("tracker", {})
    table: dict[str, str] = tracker.setdefault("transitions", {})
    return table


@pytest.mark.parametrize(
    "table", [_global_transitions, _project_transitions], ids=["global", "project"]
)
@pytest.mark.parametrize("name", NEW_TRANSITIONS, ids=str)
def test_each_session_transition_is_accepted(
    minimal_config: dict[str, Any], table: Any, name: str
) -> None:
    def change(config: dict[str, Any]) -> None:
        table(config)[name] = "Some move"

    assert faulty_paths(mutated(minimal_config, change)) == set()


@pytest.mark.parametrize(
    ("table", "prefix"),
    [
        (_global_transitions, "tracker.transitions"),
        (_project_transitions, "projects.alpha.tracker.transitions"),
    ],
    ids=["global", "project"],
)
def test_an_empty_transition_name_is_refused(
    minimal_config: dict[str, Any], table: Any, prefix: str
) -> None:
    def change(config: dict[str, Any]) -> None:
        table(config)["start"] = ""

    assert faulty_paths(mutated(minimal_config, change)) == {f"{prefix}.start"}


@pytest.mark.parametrize(
    ("table", "prefix"),
    [
        (_global_transitions, "tracker.transitions"),
        (_project_transitions, "projects.alpha.tracker.transitions"),
    ],
    ids=["global", "project"],
)
def test_an_unknown_transition_key_is_refused_with_its_path(
    minimal_config: dict[str, Any], table: Any, prefix: str
) -> None:
    def change(config: dict[str, Any]) -> None:
        table(config)["close"] = "Close"

    assert faulty_paths(mutated(minimal_config, change)) == {f"{prefix}.close"}


def test_a_project_may_override_a_project_scoped_key_and_a_profile(
    minimal_config: dict[str, Any],
) -> None:
    def change(config: dict[str, Any]) -> None:
        config["projects"]["alpha"].update(
            reconcile={"interval": "5m"},
            sessions={"auto_resume": 2},
            runner={
                "profiles": {"implement": {"timeout": "1h"}},
                "situations": {"start_ticket": "x"},
            },
            enabled=False,
            branch_pattern="m-{milestone_lower}",
            milestones=["M1"],
        )

    assert faulty_paths(mutated(minimal_config, change)) == set()


def test_every_default_of_the_configuration_page_is_annotated() -> None:
    schema = load_schema()
    sections = schema["properties"]
    assert sections["reconcile"]["properties"]["interval"]["default"] == "3m"
    assert sections["sessions"]["properties"]["auto_resume"]["default"] == 1
    assert sections["api"]["properties"]["socket"]["default"] == "/run/orchestrator/api.sock"
