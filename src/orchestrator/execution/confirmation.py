from dataclasses import replace

from orchestrator.core.model.attempts import (
    TRANSITION_ACCEPTED_PENDING,
    TRANSITION_CONFIRMATION_PENDING,
    AttemptState,
    TicketAttempt,
)
from orchestrator.core.model.tracker_actions import MoveTicket, Refused
from orchestrator.core.model.values import ProjectId
from orchestrator.core.model.workflow import MOVES, WorkflowState
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import Store
from orchestrator.core.ports.tracker import Tracker
from orchestrator.execution.transitions import save_and_log_transition


async def confirm_transitions(
    project: ProjectId, tracker: Tracker, store: Store, clock: Clock
) -> None:
    for attempt in store.attempts(project):
        if (
            not isinstance(attempt, TicketAttempt)
            or attempt.state is not AttemptState.PREPARING
            or attempt.outcome_reason not in (
                TRANSITION_ACCEPTED_PENDING, TRANSITION_CONFIRMATION_PENDING
            )
            or len(attempt.pending_tracker_actions) != 1
            or not isinstance(attempt.pending_tracker_actions[0], MoveTicket)
        ):
            continue
        action = attempt.pending_tracker_actions[0]
        move = next(move for move in MOVES if move.name is action.transition)
        history = await tracker.history_of(attempt.ticket)
        if isinstance(history, Refused) or len(history) < 2:
            continue
        previous, current = history[-2:]
        state = await tracker.state_of(attempt.ticket)
        if (
            isinstance(state, Refused)
            or state.state is not current.state
            or state.entered_at != current.entered_at
        ):
            continue
        superseded = (
            current.state is not move.target
            and current.state is not WorkflowState.UNKNOWN
            and current.entered_at != attempt.request_state_entered_at
        )
        confirmed = (
            attempt.outcome_reason == TRANSITION_ACCEPTED_PENDING
            and previous.state is move.source
            and previous.entered_at == attempt.request_state_entered_at
            and current.state is move.target
            and current.entered_at > previous.entered_at
        )
        if not (superseded or confirmed):
            continue
        finished = replace(
            attempt,
            state=AttemptState.FAILED,
            outcome_reason="interrupted",
            moved_state_entered_at=current.entered_at if confirmed else None,
            pending_tracker_actions=(),
            ended_at=clock.now(),
        )
        save_and_log_transition(store, clock, project, finished, "interrupted", attempt.state)
