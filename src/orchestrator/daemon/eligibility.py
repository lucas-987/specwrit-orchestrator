"""Since when the tickets of each project have been eligible, as the reconciles saw them."""

from datetime import datetime

from orchestrator.core.model.decision import Decision
from orchestrator.core.model.values import ProjectId, TicketKey


class EligibleSince:
    """The tickets the last reconcile of each project found eligible (no eligibility rule
    failed), each with the time of the first reconcile since which every one found it so.

    It lives in the process: a restart forgets it, and so does a ticket that stops being
    eligible. It is what measures the wait in the queue of a ticket."""

    def __init__(self) -> None:
        self._since: dict[ProjectId, dict[TicketKey, datetime]] = {}

    def of(self, project: ProjectId) -> dict[TicketKey, datetime]:
        """A copy of what the reconciles before the next one found."""
        return dict(self._since.get(project, {}))

    def update(self, project: ProjectId, decision: Decision, now: datetime) -> None:
        before = self._since.get(project, {})
        self._since[project] = {
            ticket: before.get(ticket, now)
            for ticket, failing in decision.failing_rules.items()
            if not failing
        }
