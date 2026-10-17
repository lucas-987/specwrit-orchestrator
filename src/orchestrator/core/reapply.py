"""Tracker actions an earlier attempt still owes, made again or dropped."""

from orchestrator.core.attempts import (
    AttemptRecord,
)
from orchestrator.core.decision import (
    Action,
    DropPending,
    ReapplyStep,
)
from orchestrator.core.history import in_order
from orchestrator.core.snapshot import Snapshot
from orchestrator.core.tracker_actions import PostComment, TrackerAction
from orchestrator.core.values import TicketKey
from orchestrator.core.workflow import MOVES, WorkflowState


def reapply(snapshot: Snapshot) -> list[Action]:
    """The actions still pending in the records, before anything else of their milestone."""
    actions: list[Action] = []
    for milestone in in_order(snapshot):
        states = {ticket.key: ticket.state for ticket in milestone.tickets}
        for attempt in snapshot.attempts:
            if attempt.milestone == milestone.key:
                actions += _reapply_attempt(attempt, states)
    return actions


def _reapply_attempt(
    attempt: AttemptRecord, states: dict[TicketKey, WorkflowState]
) -> list[Action]:
    actions: list[Action] = []
    for index, pending in enumerate(attempt.pending_actions):
        if isinstance(pending, PostComment):
            actions.append(_reapplied(attempt, pending, f"a comment on {pending.issue}"))
            continue
        state = states.get(pending.ticket, WorkflowState.UNKNOWN)
        if state is WorkflowState.UNKNOWN:
            break
        move = next(move for move in MOVES if move.name is pending.transition)
        name = f'the transition "{pending.transition.value}" of {pending.ticket}'
        if state is move.source:
            actions.append(_reapplied(attempt, pending, name))
        elif state is move.target:
            actions.append(
                _dropped(
                    attempt,
                    "tracker.action_made",
                    f"{name} is already made: the ticket is {state.value}",
                    (pending,),
                )
            )
        else:
            actions.append(
                _dropped(
                    attempt,
                    "tracker.action_superseded",
                    f"{name} is overtaken: the ticket is {state.value}, not {move.source.value}",
                    attempt.pending_actions[index:],
                )
            )
            break
    return actions


def _reapplied(attempt: AttemptRecord, pending: TrackerAction, what: str) -> ReapplyStep:
    return ReapplyStep(
        rule="tracker.reapply",
        reason=f"{attempt.id} still owes {what}",
        action=pending,
        session=attempt.session,
        attempt=attempt.number,
    )


def _dropped(
    attempt: AttemptRecord, rule: str, reason: str, dropped: tuple[TrackerAction, ...]
) -> DropPending:
    return DropPending(
        rule=rule,
        reason=reason,
        session=attempt.session,
        attempt=attempt.number,
        dropped=dropped,
    )
