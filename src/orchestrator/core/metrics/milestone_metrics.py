"""The aggregates of one milestone."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from orchestrator.core.metrics.flow import first_entry, needs_human_time
from orchestrator.core.metrics.usage import Usage, usage_of
from orchestrator.core.model.metrics import AttemptWithMetrics
from orchestrator.core.model.tracker_actions import StatusEntry
from orchestrator.core.model.values import TicketKey
from orchestrator.core.model.workflow import WorkflowState


@dataclass(frozen=True, kw_only=True)
class MilestoneMetrics:
    """`lead_time` is None until every ticket is finished. `needs_human_time` adds up the time
    each ticket spent in `needs_human`."""

    tickets: int
    usage: Usage
    lead_time: timedelta | None
    needs_human_time: timedelta


def _lead_time(histories: Mapping[TicketKey, Sequence[StatusEntry]]) -> timedelta | None:
    finished = [first_entry(history, WorkflowState.FINISHED) for history in histories.values()]
    started = [first_entry(history, WorkflowState.BEING_WORKED) for history in histories.values()]
    first_started = [entered for entered in started if entered is not None]
    last_finished = [entered for entered in finished if entered is not None]
    if not first_started or len(last_finished) < len(finished):
        return None
    return max(last_finished) - min(first_started)


def milestone_metrics(
    attempts: Sequence[AttemptWithMetrics],
    histories: Mapping[TicketKey, Sequence[StatusEntry]],
    *,
    now: datetime,
) -> MilestoneMetrics:
    return MilestoneMetrics(
        tickets=len(histories),
        usage=usage_of(attempts),
        lead_time=_lead_time(histories),
        needs_human_time=sum(
            (needs_human_time(history, now=now) for history in histories.values()), timedelta(0)
        ),
    )
