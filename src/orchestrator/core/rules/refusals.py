"""A pending move the tracker keeps refusing holds its ticket and tells the human."""

from datetime import datetime

from orchestrator.core.model.decision import Action, HoldTicket, Notify, ReapplyStep, Severity
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import HoldReason, Snapshot
from orchestrator.core.model.tracker_actions import MoveTicket
from orchestrator.core.model.values import TicketKey
from orchestrator.core.rules.history import is_held

RULE = "tracker.action_refused"


def hold_refused_moves(
    snapshot: Snapshot, config: ProjectConfig, reapplied: list[Action]
) -> list[Action]:
    """The hold of each ticket whose pending move was refused at `move_refusals_before_hold`
    reconciles or more. Only the moves made again count (`reapplied`, the actions of the rule
    `tracker.reapply`): their ticket is still in the source state of the move. A ticket already
    held for its state entry is neither held nor told again."""
    limit = config.move_refusals_before_hold
    entered = {
        ticket.key: ticket.state_entered_at
        for milestone in snapshot.milestones
        for ticket in milestone.tickets
    }
    actions: list[Action] = []
    handled: set[TicketKey] = set()
    for step in reapplied:
        if not isinstance(step, ReapplyStep):
            continue
        move = step.action
        if not isinstance(move, MoveTicket) or move.refusals < limit or move.ticket in handled:
            continue
        since = entered[move.ticket]  # a move made again belongs to a ticket of the snapshot
        if is_held(snapshot, move.ticket, since):
            continue
        handled.add(move.ticket)
        actions += _hold(snapshot, move, since, limit)
    return actions


def _hold(snapshot: Snapshot, move: MoveTicket, since: datetime, limit: int) -> list[Action]:
    transition = move.transition.value
    return [
        HoldTicket(
            rule=RULE,
            reason=(
                f'the tracker refused the transition "{transition}" of {move.ticket} at '
                f"{move.refusals} consecutive reconciles, the limit being {limit}"
            ),
            ticket=move.ticket,
            hold=HoldReason.ACTION_REFUSED,
            state_entered_at=since,
        ),
        Notify(
            rule=RULE,
            reason=HoldReason.ACTION_REFUSED.value,
            event="ticket.held",
            severity=Severity.WARNING,
            subject=f"{snapshot.project}:{move.ticket}",
            one_time=False,
            message=(
                f'{move.ticket} is held: the tracker refused the transition "{transition}" at '
                f"{move.refusals} consecutive reconciles. Check the permissions of the service "
                "account and the workflow of the board, which must offer this transition from "
                "the status of the ticket."
            ),
        ),
    ]
