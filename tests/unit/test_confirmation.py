from collections.abc import Sequence
from dataclasses import replace
from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import (
    TRANSITION_ACCEPTED_PENDING,
    AttemptRecord,
    AttemptState,
    TicketAttempt,
)
from orchestrator.core.model.tracker_actions import IssueState, MoveTicket, Refused, StatusEntry
from orchestrator.core.model.values import Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.execution.confirmation import confirm_transitions
from support.fakes import FakeClock, FakeStore, FakeTracker
from support.records import ALPHA, ALPHA_10, ALPHA_11, NOW, publishing, record

BEFORE = NOW - timedelta(days=1)
ACTION = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.START)


class Answers(FakeTracker):
    history: Sequence[StatusEntry] | Refused = ()
    state: IssueState | Refused = Refused()

    async def history_of(self, ticket: TicketKey) -> Sequence[StatusEntry] | Refused:
        return self.history

    async def state_of(self, ticket: TicketKey) -> IssueState | Refused:
        return self.state


def pending() -> TicketAttempt:
    return replace(
        record(
            state=AttemptState.PREPARING,
            pending=(ACTION,),
            outcome_reason=TRANSITION_ACCEPTED_PENDING,
        ),
        request_state_entered_at=BEFORE,
    )


@pytest.mark.parametrize(
    "variation",
    ["wrong state", "wrong time", "refused state", "same entry time"],
)
async def test_inconsistent_tracker_evidence_never_confirms_a_move(variation: str) -> None:
    store, tracker, clock = FakeStore(), Answers(), FakeClock(NOW)
    attempt = pending()
    store.save_attempt(ALPHA, attempt)
    previous = StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=BEFORE)
    current = StatusEntry(state=WorkflowState.BEING_WORKED, entered_at=NOW)
    state: IssueState | Refused = IssueState(state=WorkflowState.BEING_WORKED, entered_at=NOW)
    if variation == "wrong state":
        state = IssueState(state=WorkflowState.READY_TO_PICK, entered_at=NOW)
    elif variation == "wrong time":
        state = IssueState(state=WorkflowState.BEING_WORKED, entered_at=BEFORE)
    elif variation == "refused state":
        state = Refused()
    else:
        current = replace(current, entered_at=BEFORE)
        state = IssueState(state=WorkflowState.BEING_WORKED, entered_at=BEFORE)
    tracker.history = (previous, current)
    tracker.state = state

    await confirm_transitions(ALPHA, tracker, store, clock)

    assert store.attempts(ALPHA) == (attempt,)


@pytest.mark.parametrize("variation", ["empty", "two", "comment", "wrong state", "publishing"])
async def test_unrelated_or_invalid_attempt_does_not_block_later_confirmation(
    variation: str,
) -> None:
    store, tracker, clock = FakeStore(), FakeTracker(now=NOW), FakeClock(NOW)
    tracker.add_issue(ALPHA_10, "Ready", BEFORE)
    await tracker.move(ALPHA_10, TransitionKey.START)
    tracker.add_issue(ALPHA_11, "Ready", BEFORE)
    await tracker.move(ALPHA_11, TransitionKey.START)
    first: AttemptRecord
    if variation == "publishing":
        first = replace(
            publishing(state=AttemptState.PREPARING), outcome_reason=TRANSITION_ACCEPTED_PENDING,
            pending_tracker_actions=(ACTION,),
        )
    else:
        first = pending()
        if variation == "empty":
            first = replace(first, pending_tracker_actions=())
        elif variation == "two":
            first = replace(first, pending_tracker_actions=(ACTION, ACTION))
        elif variation == "comment":
            from support.records import COMMENT

            first = replace(first, pending_tracker_actions=(COMMENT,))
        else:
            first = replace(first, state=AttemptState.STARTING)
    store.save_attempt(ALPHA, first)
    second = replace(
        record(
            session=SessionId("ALPHA-11"),
            ticket=ALPHA_11,
            milestone=Milestone("M2"),
            state=AttemptState.PREPARING,
            pending=(MoveTicket(ticket=ALPHA_11, transition=TransitionKey.START),),
            outcome_reason=TRANSITION_ACCEPTED_PENDING,
        ),
        request_state_entered_at=BEFORE,
    )
    store.save_attempt(ALPHA, second)

    await confirm_transitions(ALPHA, tracker, store, clock)

    assert store.attempts(ALPHA) == (
        first,
        replace(
            second,
            state=AttemptState.FAILED,
            outcome_reason="interrupted",
            moved_state_entered_at=NOW,
            pending_tracker_actions=(),
            ended_at=NOW,
        ),
    )


@pytest.mark.parametrize("variation", ["short history", "inconsistent state", "uncertain"])
async def test_unconfirmed_attempt_does_not_block_another_ticket(variation: str) -> None:
    class Tracker(FakeTracker):
        async def history_of(self, ticket: TicketKey) -> Sequence[StatusEntry] | Refused:
            if ticket == ALPHA_10 and variation == "short history":
                return Refused()
            return await super().history_of(ticket)

        async def state_of(self, ticket: TicketKey) -> IssueState | Refused:
            if ticket == ALPHA_10 and variation == "inconsistent state":
                return Refused()
            return await super().state_of(ticket)

    store, tracker, clock = FakeStore(), Tracker(now=NOW), FakeClock(NOW)
    for ticket in (ALPHA_10, ALPHA_11):
        tracker.add_issue(ticket, "Ready", BEFORE)
        await tracker.move(ticket, TransitionKey.START)
    first = pending()
    if variation == "uncertain":
        from orchestrator.core.model.attempts import TRANSITION_CONFIRMATION_PENDING

        first = replace(first, outcome_reason=TRANSITION_CONFIRMATION_PENDING)
    second = replace(
        record(
            session=SessionId("ALPHA-11"),
            ticket=ALPHA_11,
            milestone=Milestone("M2"),
            state=AttemptState.PREPARING,
            pending=(MoveTicket(ticket=ALPHA_11, transition=TransitionKey.START),),
            outcome_reason=TRANSITION_ACCEPTED_PENDING,
        ),
        request_state_entered_at=BEFORE,
    )
    store.save_attempt(ALPHA, first)
    store.save_attempt(ALPHA, second)

    await confirm_transitions(ALPHA, tracker, store, clock)

    assert store.attempts(ALPHA) == (
        first,
        replace(
            second,
            state=AttemptState.FAILED,
            outcome_reason="interrupted",
            moved_state_entered_at=NOW,
            pending_tracker_actions=(),
            ended_at=NOW,
        ),
    )
