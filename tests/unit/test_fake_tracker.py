from datetime import UTC, datetime, timedelta

import pytest

from orchestrator.core.model.snapshot import Dependency, Ticket
from orchestrator.core.model.tracker_actions import IssueState, Moved, Posted, Refused, StatusEntry
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.ports.tracker import TrackedMilestone, Tracker
from support.fakes import CommentMade, FakeTracker, MoveMade

ENTERED = datetime(2026, 10, 14, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
ALPHA_10 = TicketKey("ALPHA-10")
ALPHA_11 = TicketKey("ALPHA-11")


def tracker_with(**statuses: str) -> FakeTracker:
    tracker = FakeTracker(now=NOW)
    for key, status in statuses.items():
        tracker.add_issue(TicketKey(key.replace("_", "-")), status, ENTERED)
    return tracker


def test_the_fake_is_accepted_where_the_protocol_is_expected() -> None:
    tracker: Tracker = FakeTracker()

    assert tracker is not None


async def test_a_move_from_the_source_status_changes_the_status_and_is_recorded_as_sent() -> None:
    tracker = tracker_with(ALPHA_10="Ready")

    result = await tracker.move(ALPHA_10, TransitionKey.START)

    assert result == Moved(entered_at=NOW)
    assert tracker.status_of(ALPHA_10) == "In Progress"
    assert tracker.written == [MoveMade(ALPHA_10, TransitionKey.START, sent=True)]


async def test_a_move_on_an_issue_already_in_the_target_state_is_recorded_as_not_sent() -> None:
    tracker = tracker_with(ALPHA_10="In Progress")

    result = await tracker.move(ALPHA_10, TransitionKey.START)

    assert result == Moved(entered_at=ENTERED)
    assert tracker.status_of(ALPHA_10) == "In Progress"
    assert tracker.written == [MoveMade(ALPHA_10, TransitionKey.START, sent=False)]


@pytest.mark.parametrize("status", ["Backlog", "Done"], ids=["unrelated", "later state"])
async def test_a_move_the_issue_does_not_offer_is_refused_and_changes_nothing(status: str) -> None:
    tracker = tracker_with(ALPHA_10=status)

    result = await tracker.move(ALPHA_10, TransitionKey.START)

    assert result == Refused()
    assert tracker.status_of(ALPHA_10) == status
    assert tracker.written == []


async def test_a_move_on_an_unknown_issue_is_refused() -> None:
    tracker = FakeTracker()

    assert await tracker.move(ALPHA_10, TransitionKey.START) == Refused()
    assert tracker.written == []


async def test_comments_and_moves_are_recorded_in_the_order_they_were_made() -> None:
    tracker = tracker_with(ALPHA_10="In Progress", ALPHA_11="Ready")

    assert await tracker.comment(ALPHA_10, "first") == Posted()
    await tracker.move(ALPHA_10, TransitionKey.SUBMIT)
    await tracker.comment(ALPHA_11, "second")

    assert tracker.written == [
        CommentMade(ALPHA_10, "first"),
        MoveMade(ALPHA_10, TransitionKey.SUBMIT, sent=True),
        CommentMade(ALPHA_11, "second"),
    ]


async def test_a_comment_on_an_unknown_issue_is_refused_and_not_recorded() -> None:
    tracker = FakeTracker()

    assert await tracker.comment(ALPHA_10, "text") == Refused()
    assert tracker.written == []


async def test_the_milestones_of_a_project_are_returned_as_given() -> None:
    ticket = Ticket(
        key=ALPHA_10,
        state=WorkflowState.READY_TO_PICK,
        status="Ready",
        dependencies=(
            Dependency(key=ALPHA_11, milestone=Milestone("M1"), state=WorkflowState.FINISHED),
        ),
        rank="0|a",
        state_entered_at=ENTERED - timedelta(days=1),
    )
    milestone = TrackedMilestone(key=Milestone("M1"), issue=TicketKey("ALPHA-1"), tickets=(ticket,))
    tracker = FakeTracker(now=NOW, milestones_of={"ALPHA": [milestone]})

    assert await tracker.milestones("ALPHA") == [milestone]
    assert await tracker.milestones("BETA") == []


async def test_the_state_of_an_issue_is_its_status_mapped_with_its_entry_time() -> None:
    tracker = tracker_with(ALPHA_10="In Review")

    result = await tracker.state_of(ALPHA_10)

    assert result == IssueState(state=WorkflowState.AWAITING_REVIEW, entered_at=ENTERED)


async def test_the_state_of_an_issue_follows_its_moves() -> None:
    tracker = tracker_with(ALPHA_10="Ready")
    await tracker.move(ALPHA_10, TransitionKey.START)

    result = await tracker.state_of(ALPHA_10)

    assert result == IssueState(state=WorkflowState.BEING_WORKED, entered_at=NOW)


async def test_the_state_of_an_issue_in_an_unmapped_status_is_the_unknown_state() -> None:
    tracker = tracker_with(ALPHA_10="Parked")

    result = await tracker.state_of(ALPHA_10)

    assert result == IssueState(state=WorkflowState.UNKNOWN, entered_at=ENTERED)


async def test_the_state_of_an_unknown_issue_is_refused() -> None:
    assert await tracker_with().state_of(ALPHA_10) == Refused()


async def test_the_history_of_an_issue_starts_with_the_status_it_was_added_in() -> None:
    tracker = tracker_with(ALPHA_10="Ready")

    assert await tracker.history_of(ALPHA_10) == [
        StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=ENTERED)
    ]


async def test_the_history_follows_the_moves_made_through_the_fake_oldest_first() -> None:
    tracker = tracker_with(ALPHA_10="Ready")

    await tracker.move(ALPHA_10, TransitionKey.START)
    await tracker.move(ALPHA_10, TransitionKey.SUBMIT)

    assert await tracker.history_of(ALPHA_10) == [
        StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=ENTERED),
        StatusEntry(state=WorkflowState.BEING_WORKED, entered_at=NOW),
        StatusEntry(state=WorkflowState.AWAITING_REVIEW, entered_at=NOW),
    ]


@pytest.mark.parametrize(
    "transition", [TransitionKey.START, TransitionKey.FINISH], ids=["not sent", "refused"]
)
async def test_a_move_not_sent_or_refused_adds_nothing_to_the_history(
    transition: TransitionKey,
) -> None:
    tracker = tracker_with(ALPHA_10="In Progress")

    await tracker.move(ALPHA_10, transition)

    assert await tracker.history_of(ALPHA_10) == [
        StatusEntry(state=WorkflowState.BEING_WORKED, entered_at=ENTERED)
    ]


async def test_the_status_of_an_issue_the_mapping_lacks_is_unknown_in_its_history() -> None:
    tracker = tracker_with(ALPHA_10="Parked")

    assert await tracker.history_of(ALPHA_10) == [
        StatusEntry(state=WorkflowState.UNKNOWN, entered_at=ENTERED)
    ]


async def test_the_history_of_an_unknown_issue_is_refused() -> None:
    assert await FakeTracker().history_of(ALPHA_10) == Refused()
