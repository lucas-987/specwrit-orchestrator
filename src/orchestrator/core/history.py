"""Lookups in a snapshot shared by the steps of a decision."""

from datetime import datetime

from orchestrator.core.attempts import (
    AttemptRecord,
)
from orchestrator.core.snapshot import MilestoneSnapshot, Snapshot, Ticket
from orchestrator.core.values import SessionId, TicketKey


def in_order(snapshot: Snapshot) -> list[MilestoneSnapshot]:
    return sorted(snapshot.milestones, key=lambda m: int(m.key.text[1:]))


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
    history = [a for a in snapshot.attempts if a.session == SessionId(str(ticket))]
    return max(history, key=lambda a: a.number.number, default=None)


def created_entry(attempt: AttemptRecord, entered: datetime) -> bool:
    return entered in (attempt.moved_state_entered_at, attempt.request_state_entered_at)


def resumptions(snapshot: Snapshot, session: SessionId, entered: datetime) -> int:
    return sum(
        1
        for attempt in snapshot.attempts
        if attempt.session == session
        and attempt.request_state_entered_at == entered
        and attempt.counts_against_budget
    )
