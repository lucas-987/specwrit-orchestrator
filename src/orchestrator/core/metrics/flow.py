"""The flow metrics of a ticket, read from the states it entered, oldest first."""

from collections.abc import Sequence
from datetime import datetime, timedelta

from orchestrator.core.model.tracker_actions import StatusEntry
from orchestrator.core.model.workflow import WorkflowState


def _first_entry(history: Sequence[StatusEntry], state: WorkflowState) -> datetime | None:
    return next((entry.entered_at for entry in history if entry.state is state), None)


def lead_time(history: Sequence[StatusEntry]) -> timedelta | None:
    """From the first entry into `ready_to_pick` to the first entry into `awaiting_review`;
    None when the ticket never entered one of them."""
    ready = _first_entry(history, WorkflowState.READY_TO_PICK)
    submitted = _first_entry(history, WorkflowState.AWAITING_REVIEW)
    if ready is None or submitted is None:
        return None
    return submitted - ready


def needs_human_time(history: Sequence[StatusEntry], *, now: datetime) -> timedelta:
    """The time spent in `needs_human` over all the stays; a stay still open counts up to `now`."""
    leaving = [entry.entered_at for entry in history[1:]] + [now]
    return sum(
        (
            left - entry.entered_at
            for entry, left in zip(history, leaving, strict=False)
            if entry.state is WorkflowState.NEEDS_HUMAN
        ),
        timedelta(0),
    )


def review_rounds(history: Sequence[StatusEntry]) -> int:
    return sum(1 for entry in history if entry.state is WorkflowState.CHANGES_TO_ADDRESS)
