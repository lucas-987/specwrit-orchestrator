import json
import os
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import is_dataclass
from datetime import timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from orchestrator.config import Config, ConfigError, Kind, from_mapping
from orchestrator.config.units import parse_duration, parse_size

GB = 1024**3


def load_text(minimal_toml: str, extra: str = "") -> Config:
    return from_mapping(tomllib.loads(minimal_toml + extra))


def value_at(root: object, dotted: str) -> object:
    for name in dotted.split("."):
        root = root[name] if isinstance(root, Mapping) else getattr(root, name)
    return root


@pytest.fixture(autouse=True)
def xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


DEFAULTS: list[tuple[str, object]] = [
    ("orchestrator.start_paused", False),
    ("orchestrator.dry_run", False),
    ("reconcile.interval", timedelta(minutes=3)),
    ("reconcile.jitter", 10),
    ("reconcile.on_container_exit", True),
    ("reconcile.max_duration", timedelta(minutes=2)),
    ("sessions.max_concurrent", 1),
    ("sessions.max_concurrent_per_milestone", 1),
    ("sessions.auto_resume", 1),
    ("sessions.retry_backoff", timedelta(minutes=10)),
    ("sessions.stop_grace", timedelta(seconds=60)),
    ("sessions.default_timeout", timedelta(hours=3)),
    ("runner.network", None),
    ("runner.container_name", "runner-{session}"),
    ("runner.sidecar.name", "sidecar-{session}"),
    ("runner.sidecar.image", None),
    ("runner.sidecar.privileged", False),
    ("runner.sidecar.env", {}),
    ("runner.sidecar.readiness", None),
    ("runner.sidecar.readiness_timeout", timedelta(seconds=60)),
    ("runner.situations.start_ticket", None),
    ("preconditions.containers", ()),
    ("preconditions.min_free_disk", 10 * GB),
    ("preconditions.disk_path", Path("/var/lib/agents/workspace")),
    ("tracker.kind", "jira"),
    ("tracker.timeout", timedelta(seconds=15)),
    ("tracker.retries", 2),
    ("tracker.move_refusals_before_hold", 3),
    ("tracker.comment_refusals_before_drop", 3),
    ("tracker.breaker.failures", 5),
    ("tracker.breaker.cooldown", timedelta(minutes=5)),
    ("codehost.kind", "github"),
    ("codehost.api_url", "https://api.github.com"),
    ("codehost.timeout", timedelta(seconds=15)),
    ("projects.alpha.enabled", True),
    ("projects.alpha.branch_pattern", "milestone-{milestone_lower}"),
    ("projects.alpha.milestones", "auto"),
    ("projects.alpha.sessions", None),
    ("usage_limit.default_pause", timedelta(hours=1)),
    ("usage_limit.extra_patterns", ()),
    ("metrics.build_patterns", ()),
    ("metrics.retention", timedelta(days=365)),
    ("metrics.milestone_report", True),
    ("notifications.channels", ()),
    ("notifications.telegram", None),
    ("notifications.events", {}),
    ("notifications.quiet_hours", None),
    ("notifications.repeat_after", timedelta(hours=6)),
    ("health.heartbeat_url_env", None),
    ("health.degraded_after", 3),
    ("logs.level", "info"),
    ("logs.session_retention", timedelta(days=30)),
    ("logs.session_max_total", 5 * GB),
    ("logs.journal_retention", timedelta(days=90)),
    ("logs.redact_patterns", ()),
    ("api.socket", Path("/run/orchestrator/api.sock")),
    ("api.allowed_uids", (os.getuid(),)),
    ("api.max_request_size", 64 * 1024),
]


@pytest.mark.parametrize(("key", "expected"), DEFAULTS, ids=[row[0] for row in DEFAULTS])
def test_the_default_is_applied_when_the_key_is_absent(
    minimal_toml: str, key: str, expected: object
) -> None:
    assert value_at(load_text(minimal_toml), key) == expected


PROFILE = """
[runner.profiles.build]
image = "builder"

[runner.maintenance.reset]
image = "builder"

[runner.situations]
start_ticket = "build"
resume_ticket = { profile = "build" }
"""

MOUNTED = """
[runner.profiles.mounted]
image = "builder"
mounts = [{ source = "/a", target = "/b" }]
"""

PROFILE_DEFAULTS: list[tuple[str, object]] = [
    ("runner.profiles.build.argv", ()),
    ("runner.profiles.build.entrypoint", None),
    ("runner.profiles.build.user", None),
    ("runner.profiles.build.workdir", None),
    ("runner.profiles.build.env", {}),
    ("runner.profiles.build.env_file", None),
    ("runner.profiles.build.sidecar", False),
    ("runner.profiles.build.network", None),
    ("runner.profiles.build.timeout", None),
    ("runner.profiles.build.cpus", None),
    ("runner.profiles.build.memory", None),
    ("runner.profiles.build.output_format", "plain"),
    ("runner.profiles.mounted.mounts.0.read_only", False),
    ("runner.maintenance.reset.argv", ()),
    ("runner.maintenance.reset.env", {}),
    ("runner.maintenance.reset.mounts", ()),
    ("runner.maintenance.reset.timeout", None),
    ("runner.situations.start_ticket.profile", "build"),
    ("runner.situations.start_ticket.extra_argv", ()),
    ("runner.situations.start_ticket.prepare", ()),
    ("runner.situations.start_ticket.timeout", None),
    ("runner.situations.resume_ticket.profile", "build"),
    ("runner.situations.resume_ticket.prepare", ()),
]


@pytest.mark.parametrize(
    ("key", "expected"), PROFILE_DEFAULTS, ids=[row[0] for row in PROFILE_DEFAULTS]
)
def test_the_default_of_a_profile_key_is_applied_when_the_key_is_absent(
    minimal_toml: str, key: str, expected: object
) -> None:
    config = load_text(minimal_toml, PROFILE + MOUNTED)

    parts = key.split(".")
    node: Any = config
    for part in parts:
        node = (
            node[part]
            if isinstance(node, Mapping)
            else (node[int(part)] if isinstance(node, tuple) else getattr(node, part))
        )
    assert node == expected


def literal(value: str | int) -> str:
    return f'"{value}"' if isinstance(value, str) else str(value)


def seconds(text: str) -> int:
    return int(parse_duration(text).total_seconds())


def outside(text: str, delta: int) -> str:
    return f"{seconds(text) + delta}s"


DURATION_RANGES: list[tuple[str, str, str, str, str]] = [
    ("reconcile", "interval", "30s", "1h", "reconcile.interval"),
    ("reconcile", "max_duration", "10s", "30m", "reconcile.max_duration"),
    ("sessions", "retry_backoff", "0s", "24h", "sessions.retry_backoff"),
    ("sessions", "stop_grace", "5s", "10m", "sessions.stop_grace"),
    ("sessions", "default_timeout", "5m", "24h", "sessions.default_timeout"),
    ("runner.sidecar", "readiness_timeout", "5s", "10m", "runner.sidecar.readiness_timeout"),
    ("projects.alpha.reconcile", "interval", "30s", "1h", "projects.alpha.reconcile.interval"),
    (
        "projects.alpha.sessions",
        "retry_backoff",
        "0s",
        "24h",
        "projects.alpha.sessions.retry_backoff",
    ),
    (
        "projects.alpha.sessions",
        "default_timeout",
        "5m",
        "24h",
        "projects.alpha.sessions.default_timeout",
    ),
]

INTEGER_RANGES: list[tuple[str, str, int, int]] = [
    ("reconcile", "jitter", 0, 50),
    ("sessions", "max_concurrent", 1, 16),
    ("sessions", "auto_resume", 0, 5),
    ("sessions", "max_concurrent_per_milestone", 1, 1),
    ("projects.alpha.sessions", "auto_resume", 0, 5),
    ("projects.alpha.sessions", "max_concurrent_per_milestone", 1, 1),
]


def refused_at(minimal_toml: str, table: str, key: str, value: str | int) -> set[tuple[str, Kind]]:
    with pytest.raises(ConfigError) as caught:
        load_text(minimal_toml, f"\n[{table}]\n{key} = {literal(value)}\n")
    return {(problem.path, problem.kind) for problem in caught.value.problems}


@pytest.mark.parametrize(
    ("table", "key", "low", "high", "path"), DURATION_RANGES, ids=[r[4] for r in DURATION_RANGES]
)
def test_a_ranged_duration_accepts_its_bounds(
    minimal_toml: str, table: str, key: str, low: str, high: str, path: str
) -> None:
    for bound in (low, high):
        config = load_text(minimal_toml, f"\n[{table}]\n{key} = {literal(bound)}\n")
        assert value_at(config, path) == parse_duration(bound)


@pytest.mark.parametrize(
    ("table", "key", "low", "high", "path"), DURATION_RANGES, ids=[r[4] for r in DURATION_RANGES]
)
def test_a_ranged_duration_refuses_the_values_just_outside(
    minimal_toml: str, table: str, key: str, low: str, high: str, path: str
) -> None:
    refused = [outside(high, 1)]
    if seconds(low) > 0:
        refused.append(outside(low, -1))

    for value in refused:
        assert refused_at(minimal_toml, table, key, value) == {(path, Kind.OUT_OF_RANGE)}


@pytest.mark.parametrize(
    ("table", "key", "low", "high"), INTEGER_RANGES, ids=[f"{r[0]}.{r[1]}" for r in INTEGER_RANGES]
)
def test_a_ranged_integer_accepts_its_bounds_and_refuses_the_values_just_outside(
    minimal_toml: str, table: str, key: str, low: int, high: int
) -> None:
    for bound in (low, high):
        config = load_text(minimal_toml, f"\n[{table}]\n{key} = {bound}\n")
        assert value_at(config, f"{table}.{key}") == bound
    for value in (low - 1, high + 1):
        assert refused_at(minimal_toml, table, key, value) == {
            (f"{table}.{key}", Kind.OUT_OF_RANGE)
        }


@pytest.mark.parametrize(
    ("value", "accepted"),
    [(0, False), (1, True), (100, True), (101, False)],
    ids=["0", "1", "100", "101"],
)
def test_the_refusals_before_a_hold_are_between_1_and_100(
    minimal_config: dict[str, Any], value: int, accepted: bool
) -> None:
    minimal_config["tracker"]["move_refusals_before_hold"] = value

    if accepted:
        assert from_mapping(minimal_config).tracker.move_refusals_before_hold == value
        return
    with pytest.raises(ConfigError) as caught:
        from_mapping(minimal_config)
    assert [(p.path, p.kind) for p in caught.value.problems] == [
        ("tracker.move_refusals_before_hold", Kind.OUT_OF_RANGE)
    ]


@pytest.mark.parametrize(
    ("value", "accepted"),
    [(0, False), (1, True), (100, True), (101, False)],
    ids=["0", "1", "100", "101"],
)
def test_the_refusals_before_a_drop_are_between_1_and_100(
    minimal_config: dict[str, Any], value: int, accepted: bool
) -> None:
    minimal_config["tracker"]["comment_refusals_before_drop"] = value

    if accepted:
        assert from_mapping(minimal_config).tracker.comment_refusals_before_drop == value
        return
    with pytest.raises(ConfigError) as caught:
        from_mapping(minimal_config)
    assert [(p.path, p.kind) for p in caught.value.problems] == [
        ("tracker.comment_refusals_before_drop", Kind.OUT_OF_RANGE)
    ]


def test_a_duration_of_zero_is_accepted_where_the_range_starts_at_zero(minimal_toml: str) -> None:
    config = load_text(minimal_toml, '\n[sessions]\nretry_backoff = "0s"\n')

    assert config.sessions.retry_backoff == timedelta(0)


def test_a_size_is_parsed_to_bytes(minimal_toml: str) -> None:
    config = load_text(minimal_toml, '\n[logs]\nsession_max_total = "2TB"\n')

    assert config.logs.session_max_total == 2 * 1024**4


def test_the_state_directory_defaults_below_xdg_state_home(
    minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", "/srv/state")

    assert load_text(minimal_toml).orchestrator.state_dir == Path("/srv/state/orchestrator")


@pytest.mark.parametrize("configured", [None, "", "relative/state"])
def test_the_state_directory_falls_back_to_the_local_state_of_the_home(
    tmp_path: Path, minimal_toml: str, monkeypatch: pytest.MonkeyPatch, configured: str | None
) -> None:
    if configured is None:
        monkeypatch.delenv("XDG_STATE_HOME")
    else:
        monkeypatch.setenv("XDG_STATE_HOME", configured)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    config = load_text(minimal_toml)

    assert config.orchestrator.state_dir == tmp_path / "home" / ".local" / "state" / "orchestrator"


def test_a_configured_state_directory_wins(minimal_toml: str) -> None:
    config = load_text(minimal_toml, '\n[orchestrator]\nstate_dir = "/data/orchestrator"\n')

    assert config.orchestrator.state_dir == Path("/data/orchestrator")


def test_a_configured_disk_path_wins_over_the_workspace(minimal_toml: str) -> None:
    config = load_text(minimal_toml, '\n[preconditions]\ndisk_path = "/data"\n')

    assert config.preconditions.disk_path == Path("/data")


def schema_defaults(
    node: Mapping[str, Any], actual: object, path: str, defs: Mapping[str, Any]
) -> Iterator[tuple[str, Mapping[str, Any], object]]:
    node = resolved(node, defs)
    project_overrides = {
        "reconcile",
        "sessions",
        "runner",
        "preconditions",
        "tracker",
        "codehost",
        "metrics",
        "notifications",
    }
    for name, child in node.get("properties", {}).items():
        where = f"{path}.{name}" if path else name
        if name == "situations" or (path.startswith("projects.") and name in project_overrides):
            continue
        child = resolved(child, defs)
        value = getattr(actual, name)
        if "default" in child:
            yield where, child, value
        if is_dataclass(value):
            yield from schema_defaults(child, value, where, defs)
        elif isinstance(value, Mapping) and isinstance(child.get("additionalProperties"), dict):
            for key, item in value.items():
                yield from schema_defaults(
                    child["additionalProperties"], item, f"{where}.{key}", defs
                )


def resolved(node: Mapping[str, Any], defs: Mapping[str, Any]) -> Mapping[str, Any]:
    merged = dict(node)
    while "$ref" in merged:
        name = merged.pop("$ref").rsplit("/", 1)[1]
        merged = {**defs[name], **merged, "format_name": name}
    for part in merged.pop("allOf", []):
        merged = {**resolved(part, defs), **merged}
    return merged


def as_typed(node: Mapping[str, Any], default: Any) -> object:
    match node.get("format_name"):
        case "duration":
            return parse_duration(default)
        case "size":
            return parse_size(default)
        case "path":
            return Path(default)
    return tuple(default) if isinstance(default, list) else default


def test_every_default_applied_equals_the_default_annotation_of_the_schema(
    minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", "/srv/state")
    schema = json.loads(
        resources.files("orchestrator.config").joinpath("config.schema.json").read_text("utf-8")
    )
    config = load_text(minimal_toml, PROFILE)

    checked = 0
    for path, node, actual in schema_defaults(schema, config, "", schema["$defs"]):
        default = node["default"]
        if default == "$XDG_STATE_HOME/orchestrator":
            default = "/srv/state/orchestrator"
        assert actual == as_typed(node, default), path
        checked += 1

    assert checked > 50


def test_the_defaults_inside_a_mount_and_a_situation_equal_the_schema(minimal_toml: str) -> None:
    schema = json.loads(
        resources.files("orchestrator.config").joinpath("config.schema.json").read_text("utf-8")
    )
    config = load_text(minimal_toml, PROFILE + MOUNTED)
    mount_default = schema["$defs"]["mount"]["properties"]["read_only"]["default"]
    situation = schema["$defs"]["situation"]["oneOf"][1]["properties"]
    start = config.runner.situations.start_ticket
    assert start is not None

    assert config.runner.profiles["mounted"].mounts[0].read_only == mount_default
    assert start.extra_argv == tuple(situation["extra_argv"]["default"])
    assert start.prepare == tuple(situation["prepare"]["default"])
