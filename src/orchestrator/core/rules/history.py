"""Lookups in a snapshot shared by the steps of a decision."""

from datetime import datetime

from orchestrator.core.model.attempts import AttemptRecord, TicketAttempt
from orchestrator.core.model.snapshot import MilestoneSnapshot, Snapshot, Ticket
from orchestrator.core.model.values import SessionId, TicketKey


def in_order(snapshot: Snapshot) -> list[MilestoneSnapshot]:
    return sorted(snapshot.milestones, key=lambda m: m.key.number)


def ticket_session(ticket: TicketKey) -> SessionId:
    return SessionId(str(ticket))


def attempt_count(snapshot: Snapshot, session: SessionId) -> int:
    return sum(1 for attempt in snapshot.attempts if attempt.session == session)


def live_sessions(snapshot: Snapshot) -> set[SessionId]:
    return {attempt.session for attempt in snapshot.attempts if not attempt.state.is_terminal}


def ticket_of(snapshot: Snapshot, attempt: TicketAttempt) -> Ticket | None:
    return next(
        (
            ticket
            for milestone in snapshot.milestones
            for ticket in milestone.tickets
            if ticket.key == attempt.ticket
        ),
        None,
    )


def latest_attempt(snapshot: Snapshot, ticket: TicketKey) -> TicketAttempt | None:
    session = ticket_session(ticket)
    history = [
        attempt
        for attempt in snapshot.attempts
        if isinstance(attempt, TicketAttempt) and attempt.session == session
    ]
    return max(history, key=lambda attempt: attempt.attempt.number, default=None)


def created_entry(attempt: AttemptRecord, entered: datetime) -> bool:
    """Whether the attempt made, or was requested in, the state entry `entered`."""
    return entered in (attempt.moved_state_entered_at, attempt.request_state_entered_at)


def resumptions(snapshot: Snapshot, ticket: TicketKey, entered: datetime) -> int:
    """The attempts requested in the state entry `entered` that count against the budget.

    An operator's release that came after the entry starts the count again: only the attempts
    requested after it are counted."""
    session = ticket_session(ticket)
    released = snapshot.releases.get(ticket)
    return sum(
        1
        for attempt in snapshot.attempts
        if attempt.session == session
        and attempt.request_state_entered_at == entered
        and attempt.counts_against_budget
        and (released is None or released <= entered or attempt.requested_at > released)
    )


def released_after(snapshot: Snapshot, attempt: TicketAttempt) -> bool:
    """Whether an operator released the ticket after the attempt ended."""
    released = snapshot.releases.get(attempt.ticket)
    return released is not None and attempt.ended_at is not None and released >= attempt.ended_at


def is_held(snapshot: Snapshot, ticket: TicketKey, entered: datetime) -> bool:
    """Whether the ticket is held for the state entry `entered`, its current one."""
    hold = snapshot.holds.get(ticket)
    return hold is not None and hold.held_state_entered_at == entered
