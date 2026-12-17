"""The aggregates of one ticket."""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from orchestrator.core.metrics.flow import lead_time, needs_human_time, review_rounds
from orchestrator.core.metrics.usage import Usage, usage_of
from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.metrics import AttemptWithMetrics
from orchestrator.core.model.tracker_actions import StatusEntry

TICKET_SITUATIONS = (Situation.START_TICKET, Situation.RESUME_TICKET, Situation.ADDRESS_REVIEW)


@dataclass(frozen=True, kw_only=True)
class TicketMetrics:
    """`by_situation` counts only ticket situations; usage includes every supplied attempt.

    `outcomes` counts the attempts that ended, by their final state.
    """

    usage: Usage
    by_situation: Mapping[Situation, int]
    outcomes: Mapping[AttemptState, int]
    review_rounds: int
    lead_time: timedelta | None
    needs_human_time: timedelta


def ticket_metrics(
    attempts: Sequence[AttemptWithMetrics], history: Sequence[StatusEntry], *, now: datetime
) -> TicketMetrics:
    situations = Counter(item.attempt.situation for item in attempts)
    outcomes = Counter(item.attempt.state for item in attempts if item.attempt.state.is_terminal)
    return TicketMetrics(
        usage=usage_of(attempts),
        by_situation={situation: situations[situation] for situation in TICKET_SITUATIONS},
        outcomes=dict(outcomes),
        review_rounds=review_rounds(history),
        lead_time=lead_time(history),
        needs_human_time=needs_human_time(history, now=now),
    )
