"""Views of stored metrics for the maintenance API."""

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.api.actions import ActionRefused
from orchestrator.config import Config
from orchestrator.core.metrics.milestone_metrics import milestone_metrics
from orchestrator.core.metrics.period_metrics import period_metrics
from orchestrator.core.metrics.ticket_metrics import ticket_metrics
from orchestrator.core.metrics.totals import Total, sum_known
from orchestrator.core.model.attempts import Situation, TicketAttempt
from orchestrator.core.model.metrics import AttemptWithMetrics
from orchestrator.core.model.tracker_actions import Refused, StatusEntry
from orchestrator.core.model.values import Milestone, ProjectId, TicketKey
from orchestrator.core.ports.store import Store
from orchestrator.runtime.shell import Shell


def _total(total: Total[Any]) -> dict[str, Any]:
    return {"total": total.value, "unreported": total.unreported}


def totals_view(attempts: Sequence[AttemptWithMetrics]) -> dict[str, Any]:
    measures = [item.metrics for item in attempts]
    situations = Counter(item.attempt.situation for item in attempts)
    outcomes = Counter(
        item.attempt.state.value for item in attempts if item.attempt.state.is_terminal
    )
    builds = [build for metrics in measures for build in (metrics.builds or ())]
    return {
        "attempts": len(attempts),
        "attempts_by_situation": {s.value: situations[s] for s in Situation},
        "outcomes": dict(outcomes),
        **{
            name: _total(sum_known(getattr(m, attr) for m in measures))
            for name, attr in (
                ("input_tokens", "input_tokens"),
                ("output_tokens", "output_tokens"),
                ("cache_read_tokens", "cache_read_tokens"),
                ("cache_creation_tokens", "cache_creation_tokens"),
                ("cost", "cost"),
                ("turns", "turns"),
                ("wall_time_seconds", "wall_time_s"),
                ("api_time_seconds", "api_time_s"),
            )
        },
        "build_count": _total(
            sum_known(None if m.builds is None else len(m.builds) for m in measures)
        ),
        "build_time_seconds": _total(
            sum_known(
                [build.duration_s for build in builds]
                + [None for m in measures if m.builds is None]
            )
        ),
    }


def attempt_view(item: AttemptWithMetrics) -> dict[str, Any]:
    attempt, m = item.attempt, item.metrics
    return {
        "attempt": attempt.id,
        "ticket": str(attempt.ticket) if isinstance(attempt, TicketAttempt) else None,
        "milestone": str(attempt.milestone),
        "situation": attempt.situation.value,
        "outcome": attempt.state.value if attempt.state.is_terminal else None,
        "partial": m.partial if item.reported else None,
        "queue_wait_seconds": m.queue_wait_s,
        "prepare_seconds": m.prepare_duration_s,
        "sidecar_ready_seconds": m.sidecar_ready_duration_s,
        "wall_time_seconds": m.wall_time_s,
        "input_tokens": m.input_tokens,
        "output_tokens": m.output_tokens,
        "cache_read_tokens": m.cache_read_tokens,
        "cache_creation_tokens": m.cache_creation_tokens,
        "cost": m.cost,
        "turns": m.turns,
        "api_time_seconds": m.api_time_s,
        "tool_calls": dict(m.tool_calls) if item.reported else None,
        "builds": None
        if m.builds is None
        else [
            {
                "command": b.command,
                "started_at": _time(b.started_at),
                "duration_seconds": b.duration_s,
                "succeeded": b.succeeded,
            }
            for b in m.builds
        ],
        "usage_windows": [
            {
                "window": name,
                "utilization": window.utilization,
                "resets_at": _time(window.resets_at),
            }
            for name, window in m.usage_windows.items()
        ],
    }


def _time(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def ticket_view(
    key: TicketKey,
    attempts: Sequence[AttemptWithMetrics],
    history: Sequence[StatusEntry] | None,
    *,
    now: datetime,
) -> dict[str, Any]:
    flow = None if history is None else ticket_metrics(attempts, history, now=now)
    return {
        "ticket": str(key),
        "attempts": [attempt_view(item) for item in attempts],
        "totals": totals_view(attempts),
        "lead_time_seconds": None
        if flow is None or flow.lead_time is None
        else flow.lead_time.total_seconds(),
        "review_rounds": None if flow is None else flow.review_rounds,
        "awaiting_human_seconds": None if flow is None else flow.needs_human_time.total_seconds(),
    }


class Metrics:
    def __init__(self, store: Store, config: Callable[[], Config], shell: Shell) -> None:
        self._store = store
        self._config = config
        self._shell = shell

    def summary(self, project: str | None, start: str | None, end: str | None) -> dict[str, Any]:
        projects = self._config().projects
        if project is not None and project not in projects:
            raise ActionRefused(404, "not_found", "Project is not known")
        begin = (
            datetime.fromisoformat(start.replace("z", "Z"))
            if start
            else datetime.min.replace(tzinfo=UTC)
        )
        finish = (
            datetime.fromisoformat(end.replace("z", "Z"))
            if end
            else datetime.max.replace(tzinfo=UTC)
        )
        if begin > finish:
            raise ActionRefused(400, "invalid_parameter", "Start is after end")
        attempts = [
            item
            for name in ([project] if project else projects)
            for item in self._store.metrics_between(ProjectId(name), begin, finish)
        ]
        period = period_metrics(attempts)
        return {
            "project": project,
            "from": start,
            "to": end,
            "totals": totals_view(attempts),
            "usage_limit_pauses": period.usage_limit_pauses,
            "timeouts": period.timeouts,
            "peak_utilization": dict(period.peak_utilization),
        }

    async def ticket(self, key: str) -> dict[str, Any]:
        ticket = TicketKey(key)
        config = self._config()
        project = next(
            (
                name
                for name, value in config.projects.items()
                if value.tracker_key == ticket.project
            ),
            None,
        )
        if project is None:
            raise ActionRefused(404, "not_found", "Ticket is not known")
        attempts = self._store.metrics_of_ticket(ticket)
        try:
            async with self._shell.connect(
                config, project, self._shell.environ, self._shell.clock
            ) as peers:
                history = await peers.tracker.history_of(ticket)
        except PeerUnavailable:
            history = None
        if isinstance(history, Refused):
            raise ActionRefused(404, "not_found", "Ticket is not known")
        return ticket_view(ticket, attempts, history, now=self._shell.clock.now())

    async def milestone(self, project: str, name: str) -> dict[str, Any]:
        config = self._config()
        if project not in config.projects:
            raise ActionRefused(404, "not_found", "Project is not known")
        milestone = Milestone(name)
        attempts = self._store.metrics_of_milestone(ProjectId(project), milestone)
        histories: dict[TicketKey, Sequence[StatusEntry]] = {}
        available = True
        try:
            async with self._shell.connect(
                config, project, self._shell.environ, self._shell.clock
            ) as peers:
                found = await peers.tracker.milestone(
                    config.projects[project].tracker_key, milestone
                )
                if found is not None:
                    for ticket in found.tickets:
                        history = await peers.tracker.history_of(ticket.key)
                        if isinstance(history, Refused):
                            available = False
                            break
                        histories[ticket.key] = history
        except PeerUnavailable:
            available = False
        flow = (
            None
            if not available
            else milestone_metrics(attempts, histories, now=self._shell.clock.now())
        )
        return {
            "project": project,
            "milestone": name,
            "tickets": None if flow is None else flow.tickets,
            "totals": totals_view(attempts),
            "lead_time_seconds": None
            if flow is None or flow.lead_time is None
            else flow.lead_time.total_seconds(),
            "awaiting_human_seconds": None
            if flow is None
            else flow.needs_human_time.total_seconds(),
        }
