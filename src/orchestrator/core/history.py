"""Lookups in a snapshot shared by the steps of a decision."""

from datetime import datetime

from orchestrator.core.attempts import AttemptRecord
from orchestrator.core.snapshot import MilestoneSnapshot, Snapshot, Ticket
from orchestrator.core.values import SessionId, TicketKey


def in_order(snapshot: Snapshot) -> list[MilestoneSnapshot]:
    return sorted(snapshot.milestones, key=lambda m: int(m.key.text[1:]))


def ticket_session(ticket: TicketKey) -> SessionId:
    return SessionId(str(ticket))


def attempt_count(snapshot: Snapshot, session: SessionId) -> int:
    return sum(1 for attempt in snapshot.attempts if attempt.session == session)


def live_sessions(snapshot: Snapshot) -> set[SessionId]:
    return {attempt.session for attempt in snapshot.attempts if not attempt.state.is_terminal}


def ticket_of(snapshot: Snapshot, attempt: AttemptRecord) -> Ticket | None:
    return next(
        (
            ticket
            for milestone in snapshot.milestones
            for ticket in milestone.tickets
            if ticket.key == attempt.ticket
        ),
        None,
    )


def latest_attempt(snapshot: Snapshot, ticket: TicketKey) -> AttemptRecord | None:
    session = ticket_session(ticket)
    history = [attempt for attempt in snapshot.attempts if attempt.session == session]
    return max(history, key=lambda attempt: attempt.number.number, default=None)


def created_entry(attempt: AttemptRecord, entered: datetime) -> bool:
    """Whether the attempt made, or was requested in, the state entry `entered`."""
    return entered in (attempt.moved_state_entered_at, attempt.request_state_entered_at)


def resumptions(snapshot: Snapshot, session: SessionId, entered: datetime) -> int:
    """The attempts requested in the state entry `entered` that count against the budget."""
    return sum(
        1
        for attempt in snapshot.attempts
        if attempt.session == session
        and attempt.request_state_entered_at == entered
        and attempt.counts_against_budget
    )


def held_entries(snapshot: Snapshot) -> dict[TicketKey, datetime]:
    """The state entry each held ticket was held in."""
    return {hold.ticket: hold.held_state_entered_at for hold in snapshot.holds}


def held_in_entry(snapshot: Snapshot, ticket: TicketKey, entered: datetime) -> bool:
    return any(
        hold.ticket == ticket and hold.held_state_entered_at == entered for hold in snapshot.holds
    )
