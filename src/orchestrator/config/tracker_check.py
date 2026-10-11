"""The tracker mapping of each project: checked alone at load, against the tracker on demand."""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from orchestrator.config.errors import Kind, Problem
from orchestrator.config.model import Config
from orchestrator.core.tracker import Tracker, Transition
from orchestrator.core.workflow import (
    InvalidMapping,
    TrackerMapping,
    WorkflowState,
    build_mapping,
    normalise,
)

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


def validate_against_tracker(config: Config, tracker: Tracker) -> list[Problem]:
    problems: list[Problem] = []
    for project_id, project in config.projects.items():
        if project.enabled:
            scope = _scope(config, project_id, f"projects.{project_id}.tracker")
            problems += _against(scope, project.tracker_key, tracker)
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


def _against(scope: _Scope, key: str, tracker: Tracker) -> list[Problem]:
    mapping = build_mapping(scope.states, scope.transitions, scope.model)
    problems: list[Problem] = []

    def absent(path: str, name: str) -> Problem:
        return Problem(path, Kind.UNKNOWN_REFERENCE, f'"{name}" does not exist in "{key}"')

    existing = {normalise(status) for status in tracker.statuses(key)}
    for state, names in mapping.states.items():
        problems += [
            absent(f"{scope.paths['states']}.{state.value}", name)
            for name in names
            if normalise(name) not in existing
        ]
    problems += _finish(mapping, scope.paths["transitions"], tracker.transitions(key), absent)
    for field, known in (
        ("milestone_issue_type", tracker.issue_types(key)),
        ("ticket_issue_type", tracker.issue_types(key)),
        ("dependency_link", tracker.link_types(key)),
    ):
        wanted = getattr(mapping, field)
        if normalise(wanted) not in {normalise(name) for name in known}:
            problems.append(absent(f"{scope.paths['model']}.{field}", wanted))
    return problems


def _finish(
    mapping: TrackerMapping,
    path: str,
    transitions: Iterable[Transition],
    absent: Any,
) -> list[Problem]:
    path = f"{path}.finish"
    named = [t for t in transitions if normalise(t.name) == normalise(mapping.finish)]
    if not named:
        return [absent(path, mapping.finish)]
    from_review = _names(mapping, WorkflowState.AWAITING_REVIEW)
    to_finished = _names(mapping, WorkflowState.FINISHED)
    if any(
        normalise(t.source) in from_review and normalise(t.target) in to_finished for t in named
    ):
        return []
    return [
        Problem(
            path,
            Kind.MISDIRECTED,
            f'"{mapping.finish}" must lead from an awaiting_review status to a finished status',
        )
    ]


def _names(mapping: TrackerMapping, state: WorkflowState) -> Collection[str]:
    return {normalise(name) for name in mapping.states[state]}
