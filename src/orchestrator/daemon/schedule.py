"""When each project is reconciled: its interval plus a jitter, brought forward on request."""

from collections.abc import Callable, Collection
from datetime import datetime, timedelta


def next_due(now: datetime, interval: timedelta, jitter_percent: int, draw: float) -> datetime:
    """`now` plus the interval and the share `draw` (from 0 up to 1) of `jitter_percent` of it."""
    return now + interval * (1 + jitter_percent / 100 * draw)


class Scheduler:
    """The next reconcile time of each project, and who is reconciling.

    A project reconciles once at a time: a request for a running project is kept and applied
    when its reconcile ends. A reconcile ends, whatever came of it, by scheduling the next one
    from its end. `draw` gives the jitter, a number from 0 up to 1."""

    def __init__(self, draw: Callable[[], float]) -> None:
        self._draw = draw
        self._next: dict[str, datetime] = {}
        self._running: set[str] = set()
        self._requested: set[str] = set()

    def sync(self, projects: Collection[str], now: datetime) -> None:
        """Keeps exactly `projects`: a new one is due at once, a known one keeps its time. A
        running project that is dropped is forgotten when its reconcile ends."""
        for project in projects:
            self._next.setdefault(project, now)
        for project in set(self._next) - set(projects):
            del self._next[project]
            self._requested.discard(project)

    def due(self, now: datetime) -> list[str]:
        """The idle projects whose time has come, the earliest first."""
        waiting = [
            (when, project)
            for project, when in self._next.items()
            if project not in self._running and when <= now
        ]
        return [project for _, project in sorted(waiting)]

    def next_wake(self) -> datetime | None:
        """The earliest time of an idle project."""
        times = [when for project, when in self._next.items() if project not in self._running]
        return min(times, default=None)

    def is_running(self, project: str) -> bool:
        return project in self._running

    def started(self, project: str) -> None:
        self._running.add(project)

    def finished(self, project: str, now: datetime, interval: timedelta, jitter: int) -> None:
        self._running.discard(project)
        if project not in self._next:
            return
        if project in self._requested:
            self._requested.discard(project)
            self._next[project] = now
        else:
            self._next[project] = next_due(now, interval, jitter, self._draw())

    def released(self, project: str, now: datetime) -> None:
        """Ends a reconcile that leaves the schedule as it was, apart from a request made while
        it ran."""
        self._running.discard(project)
        if project in self._requested:
            self._requested.discard(project)
            self._next[project] = now

    def bring_forward(self, project: str, now: datetime) -> None:
        if project not in self._next:
            return
        if project in self._running:
            self._requested.add(project)
        else:
            self._next[project] = min(self._next[project], now)
