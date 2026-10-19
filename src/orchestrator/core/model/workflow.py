"""The workflow states the rules reason on, and the mapping from tracker statuses to them."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

MODEL_KEYS = ("milestone_issue_type", "ticket_issue_type", "dependency_link", "milestone_label")


class WorkflowState(StrEnum):
    NOT_READY = "not_ready"
    READY_TO_PICK = "ready_to_pick"
    BEING_WORKED = "being_worked"
    NEEDS_HUMAN = "needs_human"
    AWAITING_REVIEW = "awaiting_review"
    CHANGES_TO_ADDRESS = "changes_to_address"
    FINISHED = "finished"
    UNKNOWN = "unknown"


class TransitionKey(StrEnum):
    """The transitions the orchestrator makes; the values are their keys in the configuration."""

    START = "start"
    RESUME = "resume"
    SUBMIT = "submit"
    BLOCK = "block"
    FINISH = "finish"


@dataclass(frozen=True)
class Move:
    """A transition the orchestrator makes, with the workflow states it leads from and to."""

    name: TransitionKey
    source: WorkflowState
    target: WorkflowState
    reason: str


MOVES = (
    Move(
        TransitionKey.START,
        WorkflowState.READY_TO_PICK,
        WorkflowState.BEING_WORKED,
        "the transition that starts a ticket",
    ),
    Move(
        TransitionKey.RESUME,
        WorkflowState.CHANGES_TO_ADDRESS,
        WorkflowState.BEING_WORKED,
        "the transition that resumes a ticket",
    ),
    Move(
        TransitionKey.SUBMIT,
        WorkflowState.BEING_WORKED,
        WorkflowState.AWAITING_REVIEW,
        "the transition that submits a ticket for review",
    ),
    Move(
        TransitionKey.BLOCK,
        WorkflowState.BEING_WORKED,
        WorkflowState.NEEDS_HUMAN,
        "the transition that blocks a ticket",
    ),
    Move(
        TransitionKey.FINISH,
        WorkflowState.AWAITING_REVIEW,
        WorkflowState.FINISHED,
        "the transition that finishes a ticket",
    ),
)


MAPPED_STATES = tuple(state for state in WorkflowState if state is not WorkflowState.UNKNOWN)
DELIVERED_STATES = frozenset((WorkflowState.AWAITING_REVIEW, WorkflowState.FINISHED))


def normalise(status: str) -> str:
    return status.strip().casefold()


@dataclass(frozen=True)
class Fault:
    """A problem of the mapping; `path` is relative to the `tracker` table."""

    path: str
    kind: Literal["missing", "duplicate"]
    message: str


class InvalidMapping(Exception):
    def __init__(self, faults: Sequence[Fault]) -> None:
        self.faults = tuple(faults)
        super().__init__("; ".join(f"{fault.path}: {fault.message}" for fault in self.faults))


@dataclass(frozen=True)
class TrackerMapping:
    states: Mapping[WorkflowState, tuple[str, ...]]
    transitions: Mapping[TransitionKey, str]
    milestone_issue_type: str
    ticket_issue_type: str
    dependency_link: str
    milestone_label: str

    def translate(self, status: str) -> WorkflowState:
        wanted = normalise(status)
        for state, names in self.states.items():
            if any(normalise(name) == wanted for name in names):
                return state
        return WorkflowState.UNKNOWN


def build_mapping(
    states: Mapping[WorkflowState, Sequence[str]],
    transitions: Mapping[TransitionKey, str],
    model: Mapping[str, str],
) -> TrackerMapping:
    faults = _faults(states, transitions, model)
    if faults:
        raise InvalidMapping(faults)
    return TrackerMapping(
        states=MappingProxyType({state: tuple(states[state]) for state in MAPPED_STATES}),
        transitions=MappingProxyType({move.name: transitions[move.name] for move in MOVES}),
        milestone_issue_type=model["milestone_issue_type"],
        ticket_issue_type=model["ticket_issue_type"],
        dependency_link=model["dependency_link"],
        milestone_label=model["milestone_label"],
    )


def _faults(
    states: Mapping[WorkflowState, Sequence[str]],
    transitions: Mapping[TransitionKey, str],
    model: Mapping[str, str],
) -> list[Fault]:
    faults = [
        Fault(f"states.{state.value}", "missing", "no tracker status is mapped to this state")
        for state in MAPPED_STATES
        if state not in states
    ]
    faults += _repeated(states)
    faults += [
        Fault(f"transitions.{move.name.value}", "missing", move.reason)
        for move in MOVES
        if move.name not in transitions
    ]
    faults += [
        Fault(f"model.{key}", "missing", "required by the mapping")
        for key in MODEL_KEYS
        if key not in model
    ]
    return faults


def _repeated(states: Mapping[WorkflowState, Sequence[str]]) -> list[Fault]:
    owners: dict[str, tuple[str, set[WorkflowState]]] = {}
    for state, names in states.items():
        for name in names:
            _, found = owners.setdefault(normalise(name), (name.strip(), set()))
            found.add(state)
    repeated = [
        (shown, sorted(state.value for state in found))
        for shown, found in owners.values()
        if len(found) > 1
    ]
    if not repeated:
        return []
    detail = ", ".join(f'"{shown}" ({", ".join(found)})' for shown, found in repeated)
    return [Fault("states", "duplicate", f"mapped twice: {detail}")]
