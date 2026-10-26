"""The log line of a move the tracker made, written wherever the orchestrator makes one."""

import logging

from orchestrator.core.model.tracker_actions import MoveTicket
from orchestrator.core.model.values import ProjectId
from orchestrator.core.model.workflow import MOVES

logger = logging.getLogger(__name__)


def log_move_made(project: ProjectId, action: MoveTicket) -> None:
    move = next(move for move in MOVES if move.name is action.transition)
    logger.info(
        "ticket.transitioned",
        extra={
            "event": "ticket.transitioned",
            "project": str(project),
            "ticket": str(action.ticket),
            "transition": action.transition.value,
            "from": move.source.value,
            "to": move.target.value,
        },
    )
