"""What the orchestrator notices in the tracker: stale holds, orphaned tickets, unknown statuses."""

from orchestrator.core.decision import (
    Action,
    HoldTicket,
    Notify,
    ReleaseHold,
    Severity,
)
from orchestrator.core.history import created_entry, in_order
from orchestrator.core.snapshot import HoldReason, Snapshot, Ticket
from orchestrator.core.values import SessionId
from orchestrator.core.workflow import WorkflowState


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
        for hold in snapshot.holds
        if hold.ticket in entered and entered[hold.ticket] != hold.held_state_entered_at
    ]


def hold_orphans(snapshot: Snapshot) -> list[Action]:
    held = {hold.ticket: hold.held_state_entered_at for hold in snapshot.holds}
    live = snapshot.containers | {a.session for a in snapshot.attempts if not a.state.is_terminal}
    actions: list[Action] = []
    for milestone in in_order(snapshot):
        for ticket in milestone.tickets:
            session = SessionId(str(ticket.key))
            entered = ticket.state_entered_at
            ours = any(
                attempt.session == session and created_entry(attempt, entered)
                for attempt in snapshot.attempts
            )
            if (
                ticket.state is WorkflowState.BEING_WORKED
                and held.get(ticket.key) != entered
                and session not in live
                and not ours
            ):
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
