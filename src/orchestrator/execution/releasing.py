"""The release of a held ticket."""

import logging

from orchestrator.core.model.values import ProjectId, TicketKey
from orchestrator.core.ports.store import Store

logger = logging.getLogger(__name__)


def release_ticket(store: Store, project: ProjectId, ticket: TicketKey) -> None:
    store.release_hold(ticket)
    logger.info(
        "ticket.released",
        extra={"event": "ticket.released", "project": str(project), "ticket": str(ticket)},
    )
