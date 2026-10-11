"""The tracker mapping of each project: checked alone at load, against the tracker on demand."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from orchestrator.config.errors import Kind, Problem
from orchestrator.config.model import Config
from orchestrator.core.workflow import InvalidMapping, build_mapping

_TABLES = ("states", "transitions", "model")


@dataclass(frozen=True)
class _Scope:
    """A project's effective tables, with the path of the table that defines each one."""

    states: Mapping[str, Sequence[str]]
    transitions: Mapping[str, str]
    model: Mapping[str, str]
    paths: Mapping[str, str]


def mapping_problems(config: Config) -> list[Problem]:
    problems = _internal(_scope(config, None, ""), "tracker")
    for project_id, project in config.projects.items():
        if project.tracker is not None and any(
            getattr(project.tracker, table) is not None for table in _TABLES
        ):
            where = f"projects.{project_id}.tracker"
            problems += _internal(_scope(config, project_id, where), where)
    return problems


def _scope(config: Config, project_id: str | None, project_tracker: str) -> _Scope:
    own = config.projects[project_id].tracker if project_id is not None else None
    tables: dict[str, Mapping[str, Any]] = {}
    paths: dict[str, str] = {}
    for table in _TABLES:
        base = getattr(config.tracker, table)
        override = getattr(own, table, None)
        tables[table] = base if override is None else {**base, **override}
        paths[table] = f"tracker.{table}" if override is None else f"{project_tracker}.{table}"
    return _Scope(tables["states"], tables["transitions"], tables["model"], paths)


def _internal(scope: _Scope, where: str) -> list[Problem]:
    try:
        build_mapping(scope.states, scope.transitions, scope.model)
    except InvalidMapping as invalid:
        return [
            Problem(f"{where}.{fault.path}", Kind(fault.kind), fault.message)
            for fault in invalid.faults
        ]
    return []
