"""Which rules stop a ticket from starting, and the order a milestone starts its tickets in."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from orchestrator.core.project_config import ProjectConfig
from orchestrator.core.snapshot import MilestoneSnapshot, Snapshot, Ticket
from orchestrator.core.values import TicketKey
from orchestrator.core.workflow import WorkflowState

_DELIVERED = frozenset((WorkflowState.AWAITING_REVIEW, WorkflowState.FINISHED))


class EligibilityRule(StrEnum):
    STATE = "eligible.state"
    SAME_MILESTONE_BLOCKERS = "eligible.same_milestone_blockers"
    OTHER_BLOCKERS = "eligible.other_blockers"
    MILESTONE_FREE = "eligible.milestone_free"
    NOT_HELD = "eligible.not_held"
    PROJECT_RUNNING = "eligible.project_running"
    CAPACITY = "eligible.capacity"


@dataclass(frozen=True, kw_only=True)
class DependencyOrder:
    tickets: tuple[TicketKey, ...]
    cycle: tuple[TicketKey, ...]


def failing_rules(
    snapshot: Snapshot, config: ProjectConfig
) -> Mapping[TicketKey, tuple[EligibilityRule, ...]]:
    held = {hold.ticket: hold.held_state_entered_at for hold in snapshot.holds}
    active = [attempt for attempt in snapshot.attempts if not attempt.state.is_terminal]
    sessions_running = len({attempt.session for attempt in active})
    project_stopped = (
        snapshot.pause is not None or snapshot.kill_switch or not snapshot.preconditions.satisfied
    )
    verdicts: dict[TicketKey, tuple[EligibilityRule, ...]] = {}
    for milestone in snapshot.milestones:
        milestone_busy = any(
            ticket.state is WorkflowState.BEING_WORKED for ticket in milestone.tickets
        ) or any(attempt.milestone == milestone.key for attempt in active)
        for ticket in milestone.tickets:
            tests = (
                (EligibilityRule.STATE, ticket.state is not WorkflowState.READY_TO_PICK),
                (
                    EligibilityRule.SAME_MILESTONE_BLOCKERS,
                    any(
                        dependency.milestone == milestone.key and dependency.state not in _DELIVERED
                        for dependency in ticket.dependencies
                    ),
                ),
                (
                    EligibilityRule.OTHER_BLOCKERS,
                    any(
                        dependency.milestone != milestone.key
                        and dependency.state is not WorkflowState.FINISHED
                        for dependency in ticket.dependencies
                    ),
                ),
                (EligibilityRule.MILESTONE_FREE, milestone_busy),
                (EligibilityRule.NOT_HELD, held.get(ticket.key) == ticket.state_entered_at),
                (EligibilityRule.PROJECT_RUNNING, project_stopped),
                (EligibilityRule.CAPACITY, sessions_running >= config.max_concurrent),
            )
            verdicts[ticket.key] = tuple(rule for rule, fails in tests if fails)
    return verdicts


def dependency_order(milestone: MilestoneSnapshot) -> DependencyOrder:
    """Tickets in a topological order of the milestone's own dependencies, ties broken by
    rank, then key number. Tickets in or behind a cycle are left out of `tickets`."""
    sort_key = {ticket.key: _sort_key(ticket) for ticket in milestone.tickets}
    blockers = {
        ticket.key: {
            dependency.key for dependency in ticket.dependencies if dependency.key in sort_key
        }
        for ticket in milestone.tickets
    }
    ordered: list[TicketKey] = []
    waiting = {key: set(needed) for key, needed in blockers.items()}
    while True:
        ready = [key for key, needed in waiting.items() if not needed]
        if not ready:
            break
        first = min(ready, key=sort_key.__getitem__)
        ordered.append(first)
        del waiting[first]
        for needed in waiting.values():
            needed.discard(first)
    cycle = sorted(
        (key for key in waiting if key in _reachable(blockers, key)),
        key=sort_key.__getitem__,
    )
    return DependencyOrder(tickets=tuple(ordered), cycle=tuple(cycle))


def _sort_key(ticket: Ticket) -> tuple[str, int, str]:
    return (ticket.rank, int(ticket.key.text.rsplit("-", 1)[1]), ticket.key.text)


def _reachable(blockers: Mapping[TicketKey, set[TicketKey]], start: TicketKey) -> set[TicketKey]:
    seen: set[TicketKey] = set()
    pending = list(blockers[start])
    while pending:
        key = pending.pop()
        if key not in seen:
            seen.add(key)
            pending.extend(blockers[key])
    return seen
