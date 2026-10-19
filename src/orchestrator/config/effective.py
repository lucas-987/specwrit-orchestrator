"""The effective configuration of one project: the merged values, each with its origin.

A project value wins over the global one, which wins over the default. Tables are merged key
by key; a list, a runner profile or a situation is replaced as a whole. The values of a
secret are never read: the view only asks whether the named variable exists.
"""

import dataclasses
import logging
from collections.abc import Mapping
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any

from orchestrator.config.model import (
    Config,
    Maintenance,
    MaintenanceOverride,
    Probe,
    Profile,
    ProfileOverride,
    Project,
    Situation,
    Situations,
)
from orchestrator.core.session.profiles import (
    SITUATIONS,
    Resolution,
    SituationSpec,
    UnknownMaintenanceProfile,
    resolve_situation,
)

logger = logging.getLogger(__name__)

type SettingPath = tuple[str, ...]

_SECTIONS = (
    "reconcile",
    "sessions",
    "runner",
    "preconditions",
    "tracker",
    "codehost",
    "metrics",
    "notifications",
)
_WHOLE = (Probe, Situation)


class Origin(StrEnum):
    DEFAULT = "default"
    GLOBAL = "global"
    PROJECT = "project"


@dataclasses.dataclass(frozen=True)
class Setting:
    value: Any
    origin: Origin


@dataclasses.dataclass(frozen=True)
class Effective:
    """Settings keyed by the path of their key; the `project` entries are the project's own."""

    project_id: str
    settings: Mapping[SettingPath, Setting]


@dataclasses.dataclass(frozen=True)
class Command:
    """What one situation runs for a project."""

    profile_name: str
    profile: Profile
    extra_argv: tuple[str, ...]
    prepare: tuple[Maintenance, ...]
    timeout: timedelta


class IncompleteProjectEntry(ValueError):
    """A project entry built by hand lacks a field that the global entry cannot fill in."""

    def __init__(self, where: str) -> None:
        super().__init__(f"{where} is missing: a project entry replaces the global one as a whole")
        self.where = where


class UnknownProject(LookupError):
    """The configuration has no project with this id."""

    def __init__(self, project: str) -> None:
        super().__init__(f"no project {project!r} in the configuration")
        self.project = project


def effective(config: Config, project_id: str) -> Effective:
    project = config.projects.get(project_id)
    if project is None:
        raise UnknownProject(project_id)
    settings = _global_settings(config)
    for path, value in _overrides(project, project_id).items():
        settings[path] = Setting(value, Origin.PROJECT)
    settings.update(_own_settings(project, project_id, config.declared))
    return Effective(project_id, MappingProxyType(settings))


def resolve(result: Effective) -> Mapping[str, Command]:
    """The command of each situation; `UnresolvedSituation` when one names no profile."""
    settings = result.settings
    specs: dict[str, SituationSpec] = {}
    for name in SITUATIONS:
        situation = settings.get(("runner", "situations", name))
        if situation is not None and situation.value is not None:
            specs[name] = SituationSpec(
                profile=situation.value.profile,
                extra_argv=situation.value.extra_argv,
                prepare=situation.value.prepare,
                timeout=situation.value.timeout,
            )
    profiles = {
        path[2]: setting.value
        for path, setting in settings.items()
        if path[:2] == ("runner", "profiles")
    }
    default_timeout = settings[("sessions", "default_timeout")].value
    commands: dict[str, Command] = {}
    for name in SITUATIONS:
        resolution = resolve_situation(
            name,
            specs,
            {key: profile.timeout for key, profile in profiles.items()},
            default_timeout,
        )
        commands[name] = _command(resolution, profiles, settings)
    return MappingProxyType(commands)


def _command(
    resolution: Resolution, profiles: Mapping[str, Profile], settings: Mapping[SettingPath, Setting]
) -> Command:
    steps = []
    for step in resolution.prepare:
        found = settings.get(("runner", "maintenance", step))
        if found is None:
            raise UnknownMaintenanceProfile(step)
        steps.append(found.value)
    return Command(
        profile_name=resolution.profile,
        profile=profiles[resolution.profile],
        extra_argv=resolution.extra_argv,
        prepare=tuple(steps),
        timeout=resolution.timeout,
    )


def view(result: Effective, environ: Mapping[str, str]) -> dict[str, Any]:
    """Nested plain data: `{value, origin}` per key, a secret as `{variable, set, origin}`."""
    tree: dict[str, Any] = {}
    for path, setting in result.settings.items():
        node = tree
        for key in path[:-1]:
            node = node.setdefault(key, {})
        node[path[-1]] = _leaf(path[-1], setting, environ)
    return tree


def _leaf(key: str, setting: Setting, environ: Mapping[str, str]) -> dict[str, Any]:
    if key.endswith("_env") and isinstance(setting.value, str):
        is_set = setting.value in environ
        logger.debug("secret variable %s is %s", setting.value, "set" if is_set else "not set")
        return {"variable": setting.value, "set": is_set, "origin": setting.origin.value}
    return {"value": plain(setting.value), "origin": setting.origin.value}


def plain(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [plain(item) for item in value]
    if isinstance(value, timedelta):
        return _duration(value)
    if isinstance(value, Path):
        return str(value)
    return value


def _duration(value: timedelta) -> str:
    seconds = int(value.total_seconds())
    for suffix, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds and seconds % size == 0:
            return f"{seconds // size}{suffix}"
    return f"{seconds}s"


def _global_settings(config: Config) -> dict[SettingPath, Setting]:
    settings: dict[SettingPath, Setting] = {}

    def origin(path: SettingPath) -> Origin:
        return Origin.GLOBAL if ".".join(path) in config.declared else Origin.DEFAULT

    def walk(node: Any, path: SettingPath) -> None:
        for field in dataclasses.fields(node):
            if not path and field.name in ("projects", "declared"):
                continue
            value = getattr(node, field.name)
            where = (*path, field.name)
            if dataclasses.is_dataclass(value) and not isinstance(value, _WHOLE):
                walk(value, where)
            elif isinstance(value, Mapping):
                for key, item in value.items():
                    settings[(*where, key)] = Setting(item, origin((*where, key)))
            else:
                settings[where] = Setting(value, origin(where))

    walk(config, ())
    return settings


def _overrides(project: Project, project_id: str) -> dict[SettingPath, Any]:
    found: dict[SettingPath, Any] = {}
    for section_name in _SECTIONS:
        section = getattr(project, section_name)
        if section is None:
            continue
        for field in dataclasses.fields(section):
            value = getattr(section, field.name)
            where = (section_name, field.name)
            if isinstance(value, Situations):
                for situation in dataclasses.fields(value):
                    chosen = getattr(value, situation.name)
                    if chosen is not None:
                        found[(*where, situation.name)] = chosen
            elif isinstance(value, Mapping):
                for key, item in value.items():
                    found[(*where, key)] = _whole(item, project_id, (*where, key))
            elif value is not None:
                found[where] = value
    return found


def _whole(item: Any, project_id: str, path: SettingPath) -> Any:
    if isinstance(item, ProfileOverride):
        return _complete(item, Profile, project_id, path)
    if isinstance(item, MaintenanceOverride):
        return _complete(item, Maintenance, project_id, path)
    return item


def _complete(override: Any, cls: type, project_id: str, path: SettingPath) -> Any:
    given = {
        field.name: getattr(override, field.name)
        for field in dataclasses.fields(override)
        if getattr(override, field.name) is not None
    }
    if "image" not in given:
        where = ".".join(("projects", project_id, path[0], *path[1:], "image"))
        raise IncompleteProjectEntry(where)
    return cls(**given)


def _own_settings(
    project: Project, project_id: str, declared: frozenset[str]
) -> dict[SettingPath, Setting]:
    own = ("tracker_key", "enabled", "repositories", "branch_pattern", "milestones")
    return {
        ("project", name): Setting(
            getattr(project, name),
            Origin.PROJECT if f"projects.{project_id}.{name}" in declared else Origin.DEFAULT,
        )
        for name in own
    }
