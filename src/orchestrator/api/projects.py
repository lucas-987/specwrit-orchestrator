"""What `GET /v1/projects` answers: each project as the store and the daemon know it."""

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from orchestrator.core.model.attempts import AttemptRecord, TicketAttempt
from orchestrator.core.model.values import ProjectId
from orchestrator.core.ports.store import Store


def _time(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _ticket_of(attempt: AttemptRecord) -> str | None:
    if isinstance(attempt, TicketAttempt):
        return str(attempt.ticket)
    return None


def project_states(
    names: Iterable[str], store: Store, degraded: Callable[[str], str | None]
) -> list[dict[str, Any]]:
    """The state of each project of `names`, in order. The phases are those of the last
    decision of the journal; `degraded` gives the reason a project is held degraded, if any."""
    kill_switch = store.kill_switch()
    states = []
    for name in names:
        project = ProjectId(name)
        pause = store.pause(project)
        decisions = store.decisions(project)
        reason = degraded(name)
        states.append(
            {
                "project": name,
                "paused": None
                if pause is None
                else {
                    "cause": pause.cause.value,
                    "since": _time(pause.since),
                    "until": None if pause.until is None else _time(pause.until),
                    "reason": pause.reason,
                },
                "degraded": None if reason is None else {"reason": reason},
                "kill_switch": kill_switch,
                "milestones": [
                    {"milestone": str(milestone), "phase": phase.value}
                    for milestone, phase in (decisions[-1].decision.phases.items())
                ]
                if decisions
                else [],
                "held_tickets": [
                    {
                        "ticket": str(hold.ticket),
                        "reason": hold.reason.value,
                        "held_at": _time(hold.held_at),
                    }
                    for hold in store.holds(project)
                ],
                "active_attempts": [
                    {
                        "attempt": attempt.id,
                        "ticket": _ticket_of(attempt),
                        "milestone": str(attempt.milestone),
                        "situation": attempt.situation.value,
                        "state": attempt.state.value,
                    }
                    for attempt in store.attempts(project)
                    if not attempt.state.is_terminal
                ],
            }
        )
    return states
