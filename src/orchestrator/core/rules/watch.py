"""What the orchestrator notices in the tracker: stale holds, orphaned tickets, unknown statuses."""

from collections.abc import Set

from orchestrator.core.model.decision import Action, HoldTicket, Notify, ReleaseHold, Severity
from orchestrator.core.model.snapshot import HoldReason, Snapshot, Ticket
from orchestrator.core.model.values import SessionId
from orchestrator.core.model.workflow import WorkflowState
from orchestrator.core.rules.history import (
    created_entry,
    in_order,
    is_held,
    live_sessions,
    ticket_session,
)


def release_holds(snapshot: Snapshot) -> list[Action]:
    entered = {
        ticket.key: ticket.state_entered_at
        for milestone in snapshot.milestones
        for ticket in milestone.tickets
    }
    return [
        ReleaseHold(
            rule="ticket.release",
            reason=f"{hold.ticket} left the state entry it was held in ({hold.reason.value})",
            ticket=hold.ticket,
            hold=hold.reason,
        )
        for hold in snapshot.holds.values()
        if hold.ticket in entered and entered[hold.ticket] != hold.held_state_entered_at
    ]


def hold_orphans(snapshot: Snapshot) -> list[Action]:
    live = snapshot.containers | live_sessions(snapshot)
    actions: list[Action] = []
    for milestone in in_order(snapshot):
        for ticket in milestone.tickets:
            if _is_orphan(snapshot, ticket, live):
                actions += _orphan(snapshot, ticket)
    return actions


def report_unknown(snapshot: Snapshot) -> list[Action]:
    return [
        Notify(
            rule="ticket.unknown_status",
            reason=(
                f'{ticket.key} is in the status "{ticket.status}", which the mapping does not list'
            ),
            event="ticket.unknown_status",
            severity=Severity.WARNING,
            subject=f"{snapshot.project}:{ticket.key}:{ticket.status}",
            one_time=True,
        )
        for milestone in in_order(snapshot)
        for ticket in milestone.tickets
        if ticket.state is WorkflowState.UNKNOWN
    ]


def _is_orphan(snapshot: Snapshot, ticket: Ticket, live: Set[SessionId]) -> bool:
    """A ticket being worked that neither a live session nor an attempt of its entry explains."""
    session = ticket_session(ticket.key)
    entered = ticket.state_entered_at
    ours = any(
        attempt.session == session and created_entry(attempt, entered)
        for attempt in snapshot.attempts
    )
    return (
        ticket.state is WorkflowState.BEING_WORKED
        and not is_held(snapshot, ticket.key, entered)
        and session not in live
        and not ours
    )


def _orphan(snapshot: Snapshot, ticket: Ticket) -> list[Action]:
    return [
        HoldTicket(
            rule="ticket.orphan",
            reason=(
                f"{ticket.key} is being worked and the orchestrator has no session of it "
                "in its current state entry"
            ),
            ticket=ticket.key,
            hold=HoldReason.ORPHAN,
            state_entered_at=ticket.state_entered_at,
        ),
        Notify(
            rule="ticket.orphan",
            reason=HoldReason.ORPHAN.value,
            event="ticket.held",
            severity=Severity.WARNING,
            subject=f"{snapshot.project}:{ticket.key}",
            one_time=False,
            message=f"{ticket.key} is held: it is being worked by nobody the orchestrator knows",
        ),
    ]
