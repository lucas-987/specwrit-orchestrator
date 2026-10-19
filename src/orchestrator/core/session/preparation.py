"""How a session attempt is prepared: its tracker actions, then its maintenance steps."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.decision import StartSession
from orchestrator.core.model.snapshot import Preconditions
from orchestrator.core.model.tracker_actions import (
    ActionResult,
    Moved,
    MoveTicket,
    ResultLost,
    TrackerAction,
)
from orchestrator.core.model.workflow import WorkflowState


@dataclass(frozen=True)
class MaintenanceStep:
    name: str
    output_file: str


@dataclass(frozen=True, kw_only=True)
class Preparation:
    """Where a `preparing` attempt stands: `next` is what to run while it is still preparing.

    `output_files` names the file of each step run so far, the failed one included.
    """

    state: AttemptState
    reason: str
    next: TrackerAction | MaintenanceStep | None = None
    moved_state_entered_at: datetime | None = None
    output_files: tuple[str, ...] = ()


def maintenance_steps(start: StartSession) -> tuple[MaintenanceStep, ...]:
    return tuple(MaintenanceStep(name, f"{name}.log") for name in start.prepare)


def prepare(
    start: StartSession,
    preconditions: Preconditions,
    action_results: Sequence[ActionResult],
    exit_codes: Sequence[int],
) -> Preparation:
    """The state of the attempt after the results so far: the tracker actions run first, then
    the maintenance steps in order, each only when everything before it succeeded.

    A refused move, or a lost one on a ticket not being worked, fails the attempt; a refused or
    lost comment does not. `exit_codes` are those of the steps run, in order. Results beyond
    the plan, and codes after the first failing step, are ignored.
    """
    if not preconditions.satisfied:
        failed = ", ".join(preconditions.failures)
        return _failed(f"precondition failed: {failed}")
    entered_at: datetime | None = None
    for index, result in enumerate(action_results[: len(start.tracker_actions)]):
        action = start.tracker_actions[index]
        if isinstance(action, MoveTicket):
            entered_at = _entry_of_move(result)
            if entered_at is None:
                return _failed(f"the transition {action.transition} of {action.ticket} was refused")
    if len(action_results) < len(start.tracker_actions):
        return Preparation(
            state=AttemptState.PREPARING,
            reason="preparing",
            next=start.tracker_actions[len(action_results)],
            moved_state_entered_at=entered_at,
        )
    steps = maintenance_steps(start)
    ran: list[str] = []
    for index, code in enumerate(exit_codes[: len(steps)]):
        step = steps[index]
        ran.append(step.output_file)
        if code != 0:
            return _failed(
                f"the maintenance step {step.name} exited with code {code}",
                entered_at,
                tuple(ran),
            )
    if len(exit_codes) < len(steps):
        return Preparation(
            state=AttemptState.PREPARING,
            reason="preparing",
            next=steps[len(exit_codes)],
            moved_state_entered_at=entered_at,
            output_files=tuple(ran),
        )
    return Preparation(
        state=AttemptState.STARTING,
        reason="preparation succeeded",
        moved_state_entered_at=entered_at,
        output_files=tuple(ran),
    )


def _entry_of_move(result: ActionResult) -> datetime | None:
    if isinstance(result, Moved):
        return result.entered_at
    if isinstance(result, ResultLost) and result.state is WorkflowState.BEING_WORKED:
        return result.entered_at
    return None


def _failed(
    cause: str, entered_at: datetime | None = None, output_files: tuple[str, ...] = ()
) -> Preparation:
    return Preparation(
        state=AttemptState.FAILED,
        reason=f"preparation failed: {cause}",
        moved_state_entered_at=entered_at,
        output_files=output_files,
    )
