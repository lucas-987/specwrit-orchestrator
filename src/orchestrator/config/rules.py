"""Rules that span several keys of the configuration, checked on the parsed document.

They run on the document rather than on the typed model so that they are reported in the
same error as the key-level faults: a value of the wrong shape is skipped here, the schema
has already named it.
"""

from collections.abc import Iterator, Mapping
from typing import Any

from orchestrator.config.errors import Kind, Problem
from orchestrator.core.profiles import PLACEHOLDERS, SITUATIONS, placeholders_in


def rule_problems(document: Mapping[str, Any]) -> list[Problem]:
    problems: list[Problem] = []
    runner = _table(document.get("runner"))
    projects = _table(document.get("projects"))
    problems += _references(runner, projects)
    problems += _resolution(runner, projects)
    problems += _whole_entries(projects)
    problems += _templates(runner, projects)
    problems += _sidecar(runner, projects)
    problems += _telegram(_table(document.get("notifications")))
    return problems


def _table(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _references(runner: Mapping[str, Any], projects: Mapping[str, Any]) -> list[Problem]:
    """Situations of the file and of each project name profiles visible from their scope."""
    scopes = [("runner", runner)]
    scopes += [
        (f"projects.{project_id}.runner", _table(_table(project).get("runner")))
        for project_id, project in projects.items()
    ]
    problems: list[Problem] = []
    for path, section in scopes:
        profiles = set(_table(runner.get("profiles"))) | set(_table(section.get("profiles")))
        maintenance = set(_table(runner.get("maintenance"))) | set(
            _table(section.get("maintenance"))
        )
        for situation, value in _table(section.get("situations")).items():
            where = f"{path}.situations.{situation}"
            name: Any = value
            name_path = where
            if not isinstance(value, str):
                name, name_path = _table(value).get("profile"), f"{where}.profile"
            if isinstance(name, str) and name not in profiles:
                problems.append(_unknown("runner profile", name, name_path))
            for index, entry in enumerate(_list(_table(value).get("prepare"))):
                if isinstance(entry, str) and entry not in maintenance:
                    problems.append(
                        _unknown("maintenance profile", entry, f"{where}.prepare.{index}")
                    )
    return problems


def _resolution(runner: Mapping[str, Any], projects: Mapping[str, Any]) -> list[Problem]:
    """Every situation names a profile for every project, globally or in the project."""
    globally = _table(runner.get("situations"))
    problems: list[Problem] = []
    for project_id, project in projects.items():
        own = _table(_table(_table(project).get("runner")).get("situations"))
        problems += [
            Problem(
                f"projects.{project_id}.runner.situations.{situation}",
                Kind.MISSING,
                "no profile for this situation, globally or for the project",
            )
            for situation in SITUATIONS
            if situation not in globally and situation not in own
        ]
    return problems


def _whole_entries(projects: Mapping[str, Any]) -> list[Problem]:
    """A project profile replaces the global one of the same name, so it must be complete."""
    problems: list[Problem] = []
    for project_id, project in projects.items():
        section = _table(_table(project).get("runner"))
        for group in ("profiles", "maintenance"):
            for name, body in _table(section.get(group)).items():
                if isinstance(body, dict) and "image" not in body:
                    path = f"projects.{project_id}.runner.{group}.{name}.image"
                    problems.append(
                        Problem(
                            path, Kind.MISSING, "a project entry replaces the global one as a whole"
                        )
                    )
    return problems


def _unknown(what: str, name: str, path: str) -> Problem:
    return Problem(path, Kind.UNKNOWN_REFERENCE, f"{name!r} is not a {what}")


def _templates(runner: Mapping[str, Any], projects: Mapping[str, Any]) -> list[Problem]:
    texts: list[tuple[str, str]] = []
    texts += _runner_templates("runner", runner)
    sidecar = _table(runner.get("sidecar"))
    texts += _strings("runner.container_name", runner.get("container_name"))
    texts += _strings("runner.sidecar.name", sidecar.get("name"))
    texts += _strings("runner.sidecar.env", sidecar.get("env"))
    texts += _strings("runner.sidecar.readiness.argv", _table(sidecar.get("readiness")).get("argv"))
    for project_id, project in projects.items():
        base = f"projects.{project_id}"
        texts += _strings(f"{base}.branch_pattern", _table(project).get("branch_pattern"))
        texts += _runner_templates(f"{base}.runner", _table(_table(project).get("runner")))
    problems = []
    for path, text in texts:
        unknown = [name for name in placeholders_in(text) if name not in PLACEHOLDERS]
        if unknown:
            tokens = ", ".join(f"{{{name}}}" for name in unknown)
            noun = "placeholder" if len(unknown) == 1 else "placeholders"
            problems.append(Problem(path, Kind.UNKNOWN_PLACEHOLDER, f"unknown {noun} {tokens}"))
    return problems


def _runner_templates(path: str, runner: Mapping[str, Any]) -> list[tuple[str, str]]:
    texts: list[tuple[str, str]] = []
    for group in ("profiles", "maintenance"):
        for name, profile in _table(runner.get(group)).items():
            where = f"{path}.{group}.{name}"
            body = _table(profile)
            texts += _strings(f"{where}.argv", body.get("argv"))
            texts += _strings(f"{where}.workdir", body.get("workdir"))
            texts += _strings(f"{where}.env", body.get("env"))
            for index, mount in enumerate(_list(body.get("mounts"))):
                for key in ("source", "target"):
                    texts += _strings(f"{where}.mounts.{index}.{key}", _table(mount).get(key))
    for situation, value in _table(runner.get("situations")).items():
        extra = _table(value).get("extra_argv")
        texts += _strings(f"{path}.situations.{situation}.extra_argv", extra)
    return texts


def _strings(path: str, value: Any) -> list[tuple[str, str]]:
    """Every string reachable from `value`, with its path: a string, a list or a table."""
    return list(_walk(path, value))


def _walk(path: str, value: Any) -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk(f"{path}.{index}", item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _walk(f"{path}.{key}", item)


def _sidecar(runner: Mapping[str, Any], projects: Mapping[str, Any]) -> list[Problem]:
    asking = _asking_sidecar("runner", runner)
    for project_id, project in projects.items():
        asking += _asking_sidecar(
            f"projects.{project_id}.runner", _table(_table(project).get("runner"))
        )
    if not asking:
        return []
    sidecar = _table(runner.get("sidecar"))
    reason = "needed by " + ", ".join(asking)
    return [
        Problem(f"runner.sidecar.{key}", Kind.MISSING, reason)
        for key in ("image", "readiness")
        if key not in sidecar
    ]


def _asking_sidecar(path: str, runner: Mapping[str, Any]) -> list[str]:
    profiles = _table(runner.get("profiles"))
    return [
        f"{path}.profiles.{name}"
        for name, p in profiles.items()
        if _table(p).get("sidecar") is True
    ]


def _telegram(notifications: Mapping[str, Any]) -> list[Problem]:
    if "telegram" not in _list(notifications.get("channels")):
        return []
    telegram = _table(notifications.get("telegram"))
    return [
        Problem(
            f"notifications.telegram.{key}", Kind.MISSING, "required when telegram is a channel"
        )
        for key in ("token_env", "chat_id_env")
        if key not in telegram
    ]
