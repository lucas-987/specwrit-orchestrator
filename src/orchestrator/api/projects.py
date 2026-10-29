"""What `GET /v1/projects` answers: each project as the store and the daemon know it."""

from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from orchestrator.core.model.attempts import AttemptRecord, TicketAttempt
from orchestrator.core.model.snapshot import Hold, Pause
from orchestrator.core.model.values import ProjectId
from orchestrator.core.ports.store import Store


def _time(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _ticket_of(attempt: AttemptRecord) -> str | None:
    if isinstance(attempt, TicketAttempt):
        return str(attempt.ticket)
    return None


def _pause(pause: Pause | None) -> dict[str, Any] | None:
    if pause is None:
        return None
    return {
        "cause": pause.cause.value,
        "since": _time(pause.since),
        "until": None if pause.until is None else _time(pause.until),
        "reason": pause.reason,
    }


def _hold(hold: Hold) -> dict[str, Any]:
    return {"ticket": str(hold.ticket), "reason": hold.reason.value, "held_at": _time(hold.held_at)}


def _attempt(attempt: AttemptRecord) -> dict[str, Any]:
    return {
        "attempt": attempt.id,
        "ticket": _ticket_of(attempt),
        "milestone": str(attempt.milestone),
        "situation": attempt.situation.value,
        "state": attempt.state.value,
    }


def project_states(
    names: Iterable[str], store: Store, degraded: Callable[[str], str | None]
) -> list[dict[str, Any]]:
    """The state of each project of `names`, in order. The phases are those of the last
    decision of the journal; `degraded` gives the reason a project is held degraded, if any."""
    kill_switch = store.kill_switch()
    states = []
    for name in names:
        project = ProjectId(name)
        decisions = store.decisions(project)
        phases = decisions[-1].decision.phases if decisions else {}
        reason = degraded(name)
        states.append(
            {
                "project": name,
                "paused": _pause(store.pause(project)),
                "degraded": None if reason is None else {"reason": reason},
                "kill_switch": kill_switch,
                "milestones": [
                    {"milestone": str(milestone), "phase": phase.value}
                    for milestone, phase in phases.items()
                ],
                "held_tickets": [_hold(hold) for hold in store.holds(project)],
                "active_attempts": [
                    _attempt(attempt)
                    for attempt in store.attempts(project)
                    if not attempt.state.is_terminal
                ],
            }
        )
    return states
