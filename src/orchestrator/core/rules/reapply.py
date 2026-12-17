"""Tracker actions an earlier attempt still owes, made again or dropped."""

from orchestrator.core.model.attempts import (
    TRANSITION_ACCEPTED_PENDING,
    TRANSITION_CONFIRMATION_PENDING,
    AttemptRecord,
)
from orchestrator.core.model.decision import Action, DropPending, ReapplyStep
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import Snapshot
from orchestrator.core.model.tracker_actions import MoveTicket, PostComment, TrackerAction
from orchestrator.core.model.values import TicketKey
from orchestrator.core.model.workflow import MOVES, WorkflowState
from orchestrator.core.rules.history import in_order
from orchestrator.core.rules.refusals import drop_refused_comment


def reapply(snapshot: Snapshot, config: ProjectConfig) -> list[Action]:
    """The actions still pending in the records, before anything else of their milestone."""
    actions: list[Action] = []
    for milestone in in_order(snapshot):
        states = {ticket.key: ticket.state for ticket in milestone.tickets}
        for attempt in snapshot.attempts:
            if attempt.milestone == milestone.key:
                actions += _reapply_attempt(config, attempt, states)
    return actions


def _reapply_attempt(
    config: ProjectConfig, attempt: AttemptRecord, states: dict[TicketKey, WorkflowState]
) -> list[Action]:
    if attempt.outcome_reason in (TRANSITION_CONFIRMATION_PENDING, TRANSITION_ACCEPTED_PENDING):
        return []
    actions: list[Action] = []
    for index, pending in enumerate(attempt.pending_tracker_actions):
        match pending:
            case PostComment(issue=issue):
                actions.append(
                    drop_refused_comment(config, attempt, pending)
                    or _reapplied(attempt, pending, f"a comment on {issue}")
                )
            case MoveTicket(ticket=ticket, transition=transition):
                state = states.get(ticket, WorkflowState.UNKNOWN)
                if state is WorkflowState.UNKNOWN:
                    break
                move = next(move for move in MOVES if move.name is transition)
                name = f'the transition "{transition.value}" of {ticket}'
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
                            f"{name} is overtaken: the ticket is {state.value}, "
                            f"not {move.source.value}",
                            attempt.pending_tracker_actions[index:],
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
        attempt=attempt.attempt,
    )


def _dropped(
    attempt: AttemptRecord, rule: str, reason: str, dropped: tuple[TrackerAction, ...]
) -> DropPending:
    return DropPending(
        rule=rule,
        reason=reason,
        session=attempt.session,
        attempt=attempt.attempt,
        dropped=dropped,
    )
