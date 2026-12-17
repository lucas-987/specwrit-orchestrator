from datetime import UTC, datetime, timedelta

from orchestrator.core.metrics.milestone_metrics import MilestoneMetrics, milestone_metrics
from orchestrator.core.metrics.totals import Total
from orchestrator.core.metrics.usage import usage_of
from orchestrator.core.model.metrics import AttemptMetrics, BuildRun
from orchestrator.core.model.tracker_actions import StatusEntry
from orchestrator.core.model.values import TicketKey
from orchestrator.core.model.workflow import WorkflowState
from support.measured import measured

NOW = datetime(2026, 10, 12, 18, 0, tzinfo=UTC)
ALPHA_10 = TicketKey("ALPHA-10")
ALPHA_11 = TicketKey("ALPHA-11")


def entry(state: WorkflowState, hour: int, minute: int = 0) -> StatusEntry:
    return StatusEntry(state=state, entered_at=datetime(2026, 10, 12, hour, minute, tzinfo=UTC))


def finished_between(start: StatusEntry, end: StatusEntry) -> list[StatusEntry]:
    return [entry(WorkflowState.READY_TO_PICK, 8), start, end]


def test_lead_time_runs_from_the_first_ticket_started_to_the_last_ticket_finished() -> None:
    histories = {
        ALPHA_10: finished_between(
            entry(WorkflowState.BEING_WORKED, 9), entry(WorkflowState.FINISHED, 11)
        ),
        ALPHA_11: finished_between(
            entry(WorkflowState.BEING_WORKED, 10), entry(WorkflowState.FINISHED, 13, 30)
        ),
    }

    assert milestone_metrics([], histories, now=NOW).lead_time == timedelta(hours=4, minutes=30)


def test_lead_time_counts_the_first_entries_into_being_worked_and_finished() -> None:
    histories = {
        ALPHA_10: [
            entry(WorkflowState.BEING_WORKED, 9),
            entry(WorkflowState.NEEDS_HUMAN, 9, 30),
            entry(WorkflowState.BEING_WORKED, 10),
            entry(WorkflowState.FINISHED, 11),
        ],
    }

    assert milestone_metrics([], histories, now=NOW).lead_time == timedelta(hours=2)


def test_a_milestone_with_a_ticket_not_finished_has_no_lead_time() -> None:
    histories = {
        ALPHA_10: finished_between(
            entry(WorkflowState.BEING_WORKED, 9), entry(WorkflowState.FINISHED, 11)
        ),
        ALPHA_11: [entry(WorkflowState.BEING_WORKED, 10), entry(WorkflowState.AWAITING_REVIEW, 12)],
    }

    assert milestone_metrics([], histories, now=NOW).lead_time is None


def test_a_milestone_with_no_ticket_has_no_lead_time() -> None:
    assert milestone_metrics([], {}, now=NOW).lead_time is None


def test_a_milestone_whose_tickets_never_started_has_no_lead_time() -> None:
    histories = {ALPHA_10: [entry(WorkflowState.FINISHED, 11)]}

    assert milestone_metrics([], histories, now=NOW).lead_time is None


def test_the_time_waiting_for_the_human_sums_the_tickets_including_a_stay_still_open() -> None:
    histories = {
        ALPHA_10: [
            entry(WorkflowState.BEING_WORKED, 9),
            entry(WorkflowState.NEEDS_HUMAN, 9, 30),
            entry(WorkflowState.BEING_WORKED, 9, 50),
        ],
        ALPHA_11: [entry(WorkflowState.NEEDS_HUMAN, 17, 15)],
    }

    metrics = milestone_metrics([], histories, now=NOW)

    assert metrics.needs_human_time == timedelta(minutes=65)


def test_a_milestone_counts_its_tickets_and_sums_the_usage_of_its_attempts() -> None:
    build = BuildRun(seq=1, command="make", started_at=NOW, duration_s=12.5)
    attempts = [
        measured(1, metrics=AttemptMetrics(partial=False, cost=1.2, builds=(build,))),
        measured(2, metrics=AttemptMetrics(partial=True)),
    ]

    metrics = milestone_metrics(attempts, {ALPHA_10: [], ALPHA_11: []}, now=NOW)

    assert metrics == MilestoneMetrics(
        tickets=2,
        usage=usage_of(attempts),
        lead_time=None,
        needs_human_time=timedelta(0),
    )
    assert (metrics.usage.cost, metrics.usage.build_time_s) == (Total(1.2, 1), Total(12.5, 0))
