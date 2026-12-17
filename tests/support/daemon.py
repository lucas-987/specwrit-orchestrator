"""What running the daemon in the test process takes: fakes behind the ports, a clock the test
moves, and a service manager that counts what it is told."""

import asyncio
import io
import itertools
import logging
from collections.abc import AsyncGenerator, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.config import Config, load
from orchestrator.core.model.decision import Decision
from orchestrator.core.model.values import ProjectId
from orchestrator.core.ports.engine import RunnerExit
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import DecisionEntry
from orchestrator.daemon.daemon import Daemon, Wait
from orchestrator.logs import configure_logging
from orchestrator.runtime.shell import Shell
from support.fakes import FakeCodeHost, FakeEngine, FakeTracker, ManualTime
from support.json_log import written
from support.reconcile_once import ALPHA, a_shell, config_file, fake_peers, opened_store

WATCHDOG = timedelta(seconds=10)
INTERVAL = timedelta(minutes=3)


@dataclass
class FakeService:
    """The notifications the daemon sent, in order, as the service manager would read them."""

    calls: list[str] = field(default_factory=list)

    def ready(self) -> None:
        self.calls.append("READY=1")

    def watchdog(self) -> None:
        self.calls.append("WATCHDOG=1")

    def stopping(self) -> None:
        self.calls.append("STOPPING=1")

    def status(self, text: str) -> None:
        self.calls.append(f"STATUS={text}")

    @property
    def watchdogs(self) -> int:
        return self.calls.count("WATCHDOG=1")


@dataclass
class LiveExits(FakeEngine):
    """The runner exits the test pushes with `push` reach the daemon one by one, as they would
    from the engine; `settled` waits until the daemon handled every one pushed."""

    pushed: asyncio.Queue[RunnerExit] = field(default_factory=asyncio.Queue)

    async def exits(self) -> AsyncGenerator[RunnerExit]:
        while True:
            exit_ = await self.pushed.get()
            yield exit_
            self.pushed.task_done()

    async def settled(self) -> None:
        await asyncio.wait_for(self.pushed.join(), timeout=3)


@dataclass
class HeldEngine(LiveExits):
    """The runner's output never ends until `release` is set, so a started session keeps
    running."""

    release: asyncio.Event = field(default_factory=asyncio.Event)
    follow_entered: asyncio.Event = field(default_factory=asyncio.Event)
    follow_cancelled: asyncio.Event = field(default_factory=asyncio.Event)

    async def follow(
        self,
        session: object,
        role: object,
        on_line: Callable[[str], None],
        since: object = None,
    ) -> None:
        self.follow_entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.follow_cancelled.set()
            raise
        await super().follow(session, role, on_line, since)  # type: ignore[arg-type]


def polling_wait(waits: list[timedelta]) -> Wait:
    """The daemon's pause between two turns of its loop, noting the length it was given: the
    time is the test's, so a turn is a short real pause, and a wake-up cuts it short."""

    async def wait(timeout: timedelta, wake: asyncio.Event) -> None:
        waits.append(timeout)
        if not wake.is_set():
            await asyncio.sleep(0.001)

    return wait


async def until(condition: Callable[[], bool]) -> None:
    """Waits for `condition`, failing when the outcome never arrives."""
    async with asyncio.timeout(3):
        while not condition():
            await asyncio.sleep(0.001)


def a_clock_drawing_no_jitter() -> Callable[[], float]:
    return lambda: 0.0


@dataclass
class Rig:
    daemon: Daemon
    service: FakeService
    clock: ManualTime
    tracker: FakeTracker
    engine: FakeEngine
    config_path: Path
    state: Path
    ids: Iterator[int]
    waits: list[timedelta]
    connects: list[tuple[Config, str, Mapping[str, str], Clock]]
    shell: Shell
    task: "asyncio.Task[int] | None" = None

    def run(self) -> None:
        self.task = asyncio.create_task(self.daemon.run())

    async def stop(self) -> int:
        assert self.task is not None
        self.daemon.stop("SIGTERM")
        return await self.task

    def journal(self, project: ProjectId = ALPHA) -> tuple[DecisionEntry, ...]:
        with self.store() as store:
            return store.decisions(project)

    def decided(self, project: ProjectId = ALPHA) -> int:
        return len(self.journal(project))

    @contextmanager
    def store(self) -> Iterator[SqliteStore]:
        with opened_store(self.state.parent) as store:
            yield store


def a_rig(
    tmp_path: Path,
    minimal_toml: str,
    *,
    extra: str = "",
    tracker: FakeTracker | None = None,
    engine: FakeEngine | None = None,
    code_host: FakeCodeHost | None = None,
    clock: ManualTime | None = None,
    configure: Callable[[Config], Config] = lambda config: config,
    handle_signals: bool = False,
    ids: Iterator[int] | None = None,
    watchdog_interval: timedelta = WATCHDOG,
    wait: Callable[[list[timedelta]], Wait] = polling_wait,
    service: FakeService | None = None,
) -> Rig:
    """A daemon over the minimal configuration with the tables of `extra` merged in, reconciling
    every 3 minutes without jitter and notifying its watchdog every 10 seconds of the clock;
    decision ids come from `ids`."""
    path = config_file(tmp_path, minimal_toml, extra, socket=tmp_path / "api.sock")
    config = configure(load(path))
    tracker = tracker or FakeTracker()
    engine = engine or LiveExits()
    time = clock or ManualTime()
    service = service or FakeService()
    ids = ids or itertools.count(1)
    waits: list[timedelta] = []
    connects: list[tuple[Config, str, Mapping[str, str], Clock]] = []
    shell = a_shell(
        fake_peers(tracker, engine, code_host),
        clock=time,
        new_id=lambda: f"d-{next(ids)}",
        engine=engine,
        connects=connects,
    )
    daemon = Daemon(
        config=config,
        path=path,
        shell=shell,
        service=service,
        watchdog_interval=watchdog_interval,
        draw=a_clock_drawing_no_jitter(),
        wait=wait(waits),
        exits_retry=timedelta(milliseconds=1),
        handle_signals=handle_signals,
    )
    return Rig(
        daemon,
        service,
        time,
        tracker,
        engine,
        path,
        tmp_path / "state",
        ids,
        waits,
        connects,
        shell,
    )


def with_max_duration(duration: timedelta) -> Callable[[Config], Config]:
    def configure(config: Config) -> Config:
        return replace(config, reconcile=replace(config.reconcile, max_duration=duration))

    return configure


def with_degraded_after(failures: int) -> Callable[[Config], Config]:
    def configure(config: Config) -> Config:
        return replace(config, health=replace(config.health, degraded_after=failures))

    return configure


@contextmanager
def json_log(config: Config) -> Iterator[Callable[[], list[dict[str, Any]]]]:
    """Installs the JSON log on a buffer; the reader gives the lines, each validated."""
    stream = io.StringIO()
    configure_logging(config, {}, stream)
    logging.getLogger("orchestrator").setLevel(logging.DEBUG)
    yield lambda: written(stream)


_STANDARD = frozenset(logging.makeLogRecord({}).__dict__) | {"message"}


def events(caplog: pytest.LogCaptureFixture, *names: str) -> list[dict[str, Any]]:
    """The records of the events `names`, in order, each as its level and the extra fields it
    carries (`traceback` flags an exception), the way a line of the JSON log would show them."""
    found: list[dict[str, Any]] = []
    for record in caplog.records:
        if getattr(record, "event", None) in names:
            assert record.getMessage() == record.event  # type: ignore[attr-defined]
            fields = {k: v for k, v in record.__dict__.items() if k not in _STANDARD}
            found.append({"level": record.levelname.lower(), **fields})
            if record.exc_info:
                found[-1]["traceback"] = True
    return found


def without(line: dict[str, Any], *names: str) -> dict[str, Any]:
    """`line` less the fields `names`, which the test cannot predict."""
    return {k: v for k, v in line.items() if k not in names}


def actions_of(decision: Decision) -> list[str]:
    return [action.rule for action in decision.actions]
