from datetime import UTC, datetime, timedelta

from orchestrator.core.metrics.flow import lead_time, needs_human_time, review_rounds
from orchestrator.core.model.tracker_actions import StatusEntry
from orchestrator.core.model.workflow import WorkflowState

READY = WorkflowState.READY_TO_PICK
WORKED = WorkflowState.BEING_WORKED
HUMAN = WorkflowState.NEEDS_HUMAN
REVIEW = WorkflowState.AWAITING_REVIEW
CHANGES = WorkflowState.CHANGES_TO_ADDRESS


def at(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, 12, hour, minute, tzinfo=UTC)


def entry(state: WorkflowState, hour: int, minute: int = 0) -> StatusEntry:
    return StatusEntry(state=state, entered_at=at(hour, minute))


def test_lead_time_runs_from_ready_to_pick_to_awaiting_review() -> None:
    history = [entry(READY, 9), entry(WORKED, 9, 5), entry(REVIEW, 10, 35)]

    assert lead_time(history) == timedelta(minutes=95)


def test_lead_time_counts_the_first_entries_after_a_return_to_ready_to_pick() -> None:
    history = [
        entry(READY, 9),
        entry(WORKED, 9, 10),
        entry(HUMAN, 9, 20),
        entry(READY, 9, 40),
        entry(WORKED, 9, 50),
        entry(REVIEW, 10, 35),
        entry(CHANGES, 11),
        entry(REVIEW, 12),
    ]

    assert lead_time(history) == timedelta(minutes=95)


def test_lead_time_is_unknown_for_a_ticket_never_awaiting_review() -> None:
    assert lead_time([entry(READY, 9), entry(WORKED, 9, 5)]) is None


def test_lead_time_is_unknown_for_a_ticket_never_ready_to_pick() -> None:
    assert lead_time([entry(WorkflowState.NOT_READY, 9), entry(REVIEW, 10)]) is None


def test_needs_human_time_sums_two_separate_stays() -> None:
    history = [
        entry(READY, 9),
        entry(WORKED, 9, 5),
        entry(HUMAN, 9, 20),
        entry(READY, 9, 50),
        entry(WORKED, 10),
        entry(HUMAN, 10, 30),
        entry(WORKED, 10, 45),
        entry(REVIEW, 11),
    ]

    assert needs_human_time(history, now=at(12)) == timedelta(minutes=45)


def test_needs_human_time_of_a_stay_still_open_counts_up_to_now() -> None:
    history = [entry(WORKED, 9), entry(HUMAN, 9, 30)]

    assert needs_human_time(history, now=at(10, 10)) == timedelta(minutes=40)


def test_needs_human_time_is_zero_for_a_ticket_never_needing_the_human() -> None:
    assert needs_human_time([entry(WORKED, 9), entry(REVIEW, 10)], now=at(12)) == timedelta(0)


def test_review_rounds_are_the_entries_into_changes_to_address() -> None:
    history = [
        entry(REVIEW, 9),
        entry(CHANGES, 10),
        entry(WORKED, 10, 5),
        entry(REVIEW, 11),
        entry(CHANGES, 12),
    ]

    assert review_rounds(history) == 2


def test_review_rounds_are_zero_without_a_change_to_address() -> None:
    assert review_rounds([entry(REVIEW, 9)]) == 0


def test_needs_human_time_is_zero_for_an_empty_history() -> None:
    assert needs_human_time([], now=at(12)) == timedelta(0)
