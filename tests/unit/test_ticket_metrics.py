from datetime import UTC, datetime, timedelta

from orchestrator.core.metrics.ticket_metrics import TicketMetrics, ticket_metrics
from orchestrator.core.metrics.totals import Total
from orchestrator.core.metrics.usage import usage_of
from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.metrics import AttemptMetrics
from orchestrator.core.model.tracker_actions import StatusEntry
from orchestrator.core.model.workflow import WorkflowState
from support.measured import measured

NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)


def entry(state: WorkflowState, hour: int, minute: int = 0) -> StatusEntry:
    return StatusEntry(state=state, entered_at=datetime(2026, 10, 12, hour, minute, tzinfo=UTC))


def test_a_ticket_with_two_attempts_totals_their_tokens_and_cost() -> None:
    first = AttemptMetrics(
        partial=False, input_tokens=120000, output_tokens=8000, cost=1.20, wall_time_s=60.0
    )
    second = AttemptMetrics(
        partial=False, input_tokens=50000, output_tokens=3000, cost=0.50, wall_time_s=30.0
    )
    attempts = [measured(1, metrics=first), measured(2, metrics=second)]

    metrics = ticket_metrics(attempts, [], now=NOW)

    assert (
        metrics.usage.input_tokens,
        metrics.usage.output_tokens,
        metrics.usage.cost,
        metrics.usage.wall_time_s,
    ) == (Total(170000, 0), Total(11000, 0), Total(1.70, 0), Total(90.0, 0))
    assert metrics.usage == usage_of(attempts)


def test_attempts_are_counted_by_situation_and_by_outcome() -> None:
    attempts = [
        measured(1, situation=Situation.START_TICKET, state=AttemptState.TIMED_OUT),
        measured(2, situation=Situation.START_TICKET, state=AttemptState.USAGE_LIMITED),
        measured(3, situation=Situation.RESUME_TICKET, state=AttemptState.HANDED_TO_HUMAN),
        measured(4, situation=Situation.ADDRESS_REVIEW, state=AttemptState.DELIVERED),
        measured(5, situation=Situation.ADDRESS_REVIEW, state=AttemptState.DELIVERED),
        measured(6, situation=Situation.ADDRESS_REVIEW, state=AttemptState.COLLECTING),
    ]

    metrics = ticket_metrics(attempts, [], now=NOW)

    assert metrics.by_situation == {
        Situation.START_TICKET: 2,
        Situation.RESUME_TICKET: 1,
        Situation.ADDRESS_REVIEW: 3,
    }
    assert metrics.outcomes == {
        AttemptState.TIMED_OUT: 1,
        AttemptState.USAGE_LIMITED: 1,
        AttemptState.HANDED_TO_HUMAN: 1,
        AttemptState.DELIVERED: 2,
    }


def test_a_ticket_with_no_attempt_has_zero_attempts_and_every_sum_unknown() -> None:
    assert ticket_metrics([], [], now=NOW) == TicketMetrics(
        usage=usage_of([]),
        by_situation={
            Situation.START_TICKET: 0,
            Situation.RESUME_TICKET: 0,
            Situation.ADDRESS_REVIEW: 0,
        },
        outcomes={},
        review_rounds=0,
        lead_time=None,
        needs_human_time=timedelta(0),
    )


def test_the_flow_metrics_of_a_ticket_come_from_its_history() -> None:
    history = [
        entry(WorkflowState.READY_TO_PICK, 9),
        entry(WorkflowState.BEING_WORKED, 9, 5),
        entry(WorkflowState.NEEDS_HUMAN, 9, 20),
        entry(WorkflowState.BEING_WORKED, 9, 50),
        entry(WorkflowState.AWAITING_REVIEW, 10, 35),
        entry(WorkflowState.CHANGES_TO_ADDRESS, 11),
    ]

    metrics = ticket_metrics([], history, now=NOW)

    assert (metrics.lead_time, metrics.needs_human_time, metrics.review_rounds) == (
        timedelta(minutes=95),
        timedelta(minutes=30),
        1,
    )


def test_a_stay_still_open_counts_up_to_the_time_of_the_query() -> None:
    history = [entry(WorkflowState.NEEDS_HUMAN, 11, 30)]

    assert ticket_metrics([], history, now=NOW).needs_human_time == timedelta(minutes=30)
