"""Attempts with the metrics stored for them, for the tests of the aggregates."""

from dataclasses import replace
from datetime import datetime

from orchestrator.core.model.attempts import AttemptState, Situation, TicketSituation
from orchestrator.core.model.metrics import AttemptMetrics, AttemptWithMetrics
from orchestrator.core.model.values import Milestone, TicketKey
from support.records import ALPHA_10, M1, NOW, record


def measured(
    number: int = 1,
    *,
    metrics: AttemptMetrics | None = None,
    state: AttemptState = AttemptState.DELIVERED,
    situation: TicketSituation = Situation.START_TICKET,
    requested_at: datetime = NOW,
    ticket: TicketKey = ALPHA_10,
    milestone: Milestone = M1,
) -> AttemptWithMetrics:
    attempt = replace(
        record(number, state=state, ticket=ticket, milestone=milestone, situation=situation),
        requested_at=requested_at,
    )
    return AttemptWithMetrics(
        attempt=attempt, metrics=AttemptMetrics(partial=False) if metrics is None else metrics
    )
