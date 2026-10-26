"""The tracker mapping of each project: checked alone at load, against the tracker on demand."""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from orchestrator.config.errors import Kind, Problem
from orchestrator.config.model import Config
from orchestrator.core.model.workflow import (
    MAPPED_STATES,
    MOVES,
    InvalidMapping,
    TrackerMapping,
    TransitionKey,
    WorkflowState,
    build_mapping,
    normalise,
)
from orchestrator.core.ports.tracker import Tracker, Transition, Workflow

_TABLES = ("states", "transitions", "model")
_KNOWN_STATE_KEYS = frozenset(state.value for state in MAPPED_STATES)
_KNOWN_TRANSITION_KEYS = frozenset(key.value for key in TransitionKey)


@dataclass(frozen=True)
class _Scope:
    """A project's effective tables."""

    states: Mapping[WorkflowState, Sequence[str]]
    transitions: Mapping[TransitionKey, str]
    model: Mapping[str, str]


def mapping_problems(config: Config) -> list[Problem]:
    problems = _internal(_scope(config, None), "tracker")
    for project_id, project in config.projects.items():
        if project.tracker is not None and any(
            getattr(project.tracker, table) is not None for table in _TABLES
        ):
            where = f"projects.{project_id}.tracker"
            problems += _internal(_scope(config, project_id), where)
    return problems


def tracker_mapping(config: Config, project_id: str) -> TrackerMapping:
    """The effective mapping of a project; `InvalidMapping` when the file was not checked."""
    scope = _scope(config, project_id)
    return build_mapping(scope.states, scope.transitions, scope.model)


async def read_workflows(config: Config, tracker: Tracker) -> dict[str, Workflow]:
    """The workflow of each enabled project, by project id; a disabled one is not read."""
    workflows: dict[str, Workflow] = {}
    for project_id, project in config.projects.items():
        if project.enabled:
            key = project.tracker_key
            workflows[project_id] = Workflow(
                statuses=await tracker.statuses(key),
                transitions=await tracker.transitions(key),
                issue_types=await tracker.issue_types(key),
                link_types=await tracker.link_types(key),
            )
    return workflows


def validate_against_workflows(config: Config, workflows: Mapping[str, Workflow]) -> list[Problem]:
    """Every problem of the effective mapping of each enabled project against its workflow."""
    problems: list[Problem] = []
    for project_id, project in config.projects.items():
        if project.enabled:
            where = f"projects.{project_id}.tracker"
            paths = _paths(config, project_id, where)
            problems += _against(
                _scope(config, project_id), paths, project.tracker_key, workflows[project_id]
            )
    return problems


def _own(config: Config, project_id: str | None) -> Any:
    return config.projects[project_id].tracker if project_id is not None else None


def _scope(config: Config, project_id: str | None) -> _Scope:
    own = _own(config, project_id)
    tables: dict[str, Mapping[str, Any]] = {}
    for table in _TABLES:
        base = getattr(config.tracker, table)
        override = getattr(own, table, None)
        tables[table] = base if override is None else {**base, **override}
    # Keys the orchestrator does not know are reported by the schema; the mapping ignores them.
    return _Scope(
        {
            WorkflowState(key): names
            for key, names in tables["states"].items()
            if key in _KNOWN_STATE_KEYS
        },
        {
            TransitionKey(key): name
            for key, name in tables["transitions"].items()
            if key in _KNOWN_TRANSITION_KEYS
        },
        tables["model"],
    )


def _paths(config: Config, project_id: str, project_tracker: str) -> Mapping[str, str]:
    """The path of the table defining each effective one: the project's, else the global one."""
    own = _own(config, project_id)
    return {
        table: (
            f"tracker.{table}"
            if getattr(own, table, None) is None
            else f"{project_tracker}.{table}"
        )
        for table in _TABLES
    }


def _internal(scope: _Scope, where: str) -> list[Problem]:
    try:
        build_mapping(scope.states, scope.transitions, scope.model)
    except InvalidMapping as invalid:
        return [
            Problem(f"{where}.{fault.path}", Kind(fault.kind), fault.message)
            for fault in invalid.faults
        ]
    return []


def _against(
    scope: _Scope, paths: Mapping[str, str], key: str, workflow: Workflow
) -> list[Problem]:
    mapping = build_mapping(scope.states, scope.transitions, scope.model)
    problems: list[Problem] = []

    def absent(path: str, name: str) -> Problem:
        return Problem(path, Kind.UNKNOWN_REFERENCE, f'"{name}" does not exist in "{key}"')

    existing = {normalise(status) for status in workflow.statuses}
    for state, names in mapping.states.items():
        problems += [
            absent(f"{paths['states']}.{state.value}", name)
            for name in names
            if normalise(name) not in existing
        ]
    if workflow.transitions is not None:
        problems += _transitions(mapping, paths["transitions"], workflow.transitions, absent)
    for field, known in (
        ("milestone_issue_type", workflow.issue_types),
        ("ticket_issue_type", workflow.issue_types),
        ("dependency_link", workflow.link_types),
    ):
        wanted = getattr(mapping, field)
        if normalise(wanted) not in {normalise(name) for name in known}:
            problems.append(absent(f"{paths['model']}.{field}", wanted))
    return problems


def _transitions(
    mapping: TrackerMapping,
    path: str,
    transitions: Iterable[Transition],
    absent: Any,
) -> list[Problem]:
    board = list(transitions)
    problems: list[Problem] = []
    for move in MOVES:
        name = mapping.transitions[move.name]
        named = [t for t in board if normalise(t.name) == normalise(name)]
        if not named:
            problems.append(absent(f"{path}.{move.name.value}", name))
            continue
        sources = _names(mapping, move.source)
        targets = _names(mapping, move.target)
        if not any(
            normalise(t.source) in sources and normalise(t.target) in targets for t in named
        ):
            problems.append(
                Problem(
                    f"{path}.{move.name.value}",
                    Kind.MISDIRECTED,
                    f'"{name}" does not lead from {_words(move.source)} to {_words(move.target)}',
                )
            )
    return problems


def _words(state: WorkflowState) -> str:
    return state.value.replace("_", " ")


def _names(mapping: TrackerMapping, state: WorkflowState) -> Collection[str]:
    return {normalise(name) for name in mapping.states[state]}
