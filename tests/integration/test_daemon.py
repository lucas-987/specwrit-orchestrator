"""`orchestrator run`: the daemon, over fakes behind the ports and a real store."""

import asyncio
import logging
import os
import signal
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.store_sqlite import StoreError
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.decision import Notify, StartSession
from orchestrator.core.model.snapshot import Pause, PauseCause
from orchestrator.core.model.values import Attempt, ProjectId
from orchestrator.core.ports.engine import ContainerRole, RunnerExit, container_name
from orchestrator.core.ports.store import NotificationPayload
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.daemon.daemon import Daemon, DaemonStopping, Wait
from support.daemon import (
    INTERVAL,
    WATCHDOG,
    HeldEngine,
    LiveExits,
    Rig,
    a_rig,
    actions_of,
    events,
    json_log,
    until,
    with_max_duration,
    without,
)
from support.fakes import FakeEngine, FakeTracker
from support.reconcile_once import ALPHA, _toml, config_file, with_ready_ticket
from support.records import ALPHA_10, NOW, SESSION

BETA = ProjectId("beta")


def beta(*, enabled: bool = True, interval: str | None = None) -> str:
    """The tables of a second project, merged into the minimal configuration."""
    reconcile = f'\n[projects.beta.reconcile]\ninterval = "{interval}"\n' if interval else ""
    return f"""
[projects.beta]
tracker_key = "BETA"
repositories = ["beta"]
enabled = {str(enabled).lower()}

[projects.beta.runner.profiles.work]
image = "agent-runner"

[projects.beta.runner.situations]
start_ticket = "work"
resume_ticket = "work"
address_review = "work"
publish_milestone = "work"
{reconcile}"""


@dataclass
class ObservedTracker(FakeTracker):
    """Counts the observations of each project, the ones in flight and the most at once; a
    project in `hanging` never answers; `gate`, when set, holds the observations of the project
    in `gated` until it is."""

    hanging: set[str] = field(default_factory=set)
    gated: set[str] = field(default_factory=set)
    gate: asyncio.Event = field(default_factory=asyncio.Event)
    observed: dict[str, int] = field(default_factory=dict)
    in_flight: int = 0
    most_in_flight: int = 0
    move_entered: asyncio.Event = field(default_factory=asyncio.Event)
    move_gate: asyncio.Event | None = None
    state_of_fails: int = 0
    timeouts: int = 0

    async def milestones(self, project_key: str) -> Sequence[TrackedMilestone]:
        self.observed[project_key] = self.observed.get(project_key, 0) + 1
        if self.timeouts:
            self.timeouts -= 1
            raise PeerUnavailable("jira", "timeout")
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            if project_key in self.hanging:
                await asyncio.Event().wait()
            if project_key in self.gated:
                await self.gate.wait()
            return list(await super().milestones(project_key))
        finally:
            self.in_flight -= 1

    async def move(self, ticket, transition):  # type: ignore[no-untyped-def]
        self.move_entered.set()
        if self.move_gate is not None:
            await self.move_gate.wait()
        return await super().move(ticket, transition)

    async def state_of(self, ticket):  # type: ignore[no-untyped-def]
        if self.state_of_fails:
            self.state_of_fails -= 1
            raise PeerUnavailable("jira", "network error")
        return await super().state_of(ticket)


@pytest.fixture(autouse=True)
def capture_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="orchestrator")


async def observed(tracker: ObservedTracker, project: str, count: int) -> None:
    await until(lambda: tracker.observed.get(project) == count)


async def watchdogs(rig: Rig, count: int) -> None:
    await until(lambda: rig.service.watchdogs >= count)


def a_ready_tracker() -> ObservedTracker:
    tracker = ObservedTracker()
    with_ready_ticket(tracker)
    return tracker


# --- the schedule


async def test_a_disabled_project_is_never_reconciled(tmp_path: Path, minimal_toml: str) -> None:
    tracker = ObservedTracker()
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        extra=beta(enabled=False),
    )
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 2)

    await rig.stop()

    assert (rig.decided(BETA), tracker.observed) == (0, {"ALPHA": 2})


async def test_two_projects_are_reconciled_on_their_own_schedules(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = ObservedTracker()
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        extra=beta() + '\n[projects.beta.reconcile]\ninterval = "1m"\n',
    )
    rig.run()
    await until(lambda: tracker.observed == {"ALPHA": 1, "BETA": 1})

    for minute in (1, 2):
        rig.clock.advance(timedelta(minutes=1))
        await observed(tracker, "BETA", 1 + minute)
    assert tracker.observed == {"ALPHA": 1, "BETA": 3}
    rig.clock.advance(timedelta(minutes=1))
    await until(lambda: tracker.observed == {"ALPHA": 2, "BETA": 4})

    await rig.stop()


async def test_a_request_for_a_project_whose_reconcile_runs_waits_for_it_to_end(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = ObservedTracker(gated={"ALPHA"})
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: tracker.in_flight == 1)

    rig.daemon.request_reconcile("alpha")
    await scheduler_turn(rig)
    assert tracker.observed == {"ALPHA": 1}
    tracker.gate.set()
    await until(lambda: tracker.observed.get("ALPHA") == 2)
    await rig.stop()

    assert tracker.most_in_flight == 1


# --- the exit of a runner


@pytest.mark.parametrize(
    ("on_container_exit", "second_reconcile"),
    [(True, True), (False, False)],
    ids=["on", "off"],
)
async def test_a_runner_exit_brings_its_project_forward_when_the_setting_is_on(
    tmp_path: Path, minimal_toml: str, on_container_exit: bool, second_reconcile: bool
) -> None:
    engine = LiveExits()
    tracker = ObservedTracker()
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        engine=engine,
        extra=f"[reconcile]\non_container_exit = {str(on_container_exit).lower()}\n",
    )
    rig.run()
    await until(lambda: tracker.observed == {"ALPHA": 1})

    engine.pushed.put_nowait(RunnerExit(session=SESSION, attempt=Attempt(1), project=ALPHA))
    await engine.settled()
    if second_reconcile:
        await until(lambda: tracker.observed == {"ALPHA": 2})
    else:
        await scheduler_turn(rig)
    await rig.stop()

    assert tracker.observed == {"ALPHA": 2 if second_reconcile else 1}


# --- the watchdog and the limit of a reconcile


async def test_the_watchdog_keeps_being_notified_while_one_of_two_projects_hangs(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = ObservedTracker(hanging={"BETA"})
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, extra=beta())
    rig.run()
    await until(lambda: tracker.observed == {"ALPHA": 1, "BETA": 1})
    await until(lambda: rig.decided(ALPHA) == 1)

    for turn in range(1, 4):
        rig.clock.advance(WATCHDOG)
        await watchdogs(rig, turn + 1)
    await rig.stop()

    assert rig.decided(BETA) == 0


@pytest.mark.scenario("M3-S03")
async def test_a_reconcile_that_takes_too_long_is_abandoned(
    tmp_path: Path,
    minimal_toml: str,
    caplog: pytest.LogCaptureFixture,
    advance_deadline: Callable[[], None],
) -> None:
    """A reconcile that takes too long is abandoned."""
    tracker = ObservedTracker(hanging={"ALPHA"})
    tracker.add_issue(ALPHA_10, "Ready", NOW)
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        configure=with_max_duration(timedelta(seconds=50)),
    )
    rig.run()
    await until(lambda: tracker.observed == {"ALPHA": 1})

    for turn in range(1, 3):
        rig.clock.advance(WATCHDOG)
        await watchdogs(rig, turn + 1)
    advance_deadline()
    await until(lambda: len(events(caplog, "reconcile.abandoned")) == 1)
    assert tracker.observed == {"ALPHA": 1}
    rig.clock.advance(INTERVAL)
    await until(lambda: tracker.observed == {"ALPHA": 2})
    advance_deadline()
    await until(lambda: len(events(caplog, "reconcile.abandoned")) == 2)
    await rig.stop()

    assert (rig.decided(ALPHA), tracker.written, rig.engine.calls) == (0, [], [])
    abandoned = events(caplog, "reconcile.abandoned")
    assert [without(a, "duration_ms") for a in abandoned] == [
        {"level": "error", "event": "reconcile.abandoned", "project": "alpha", "stage": "observing"}
    ] * 2
    assert all(60000 <= a["duration_ms"] < 65000 for a in abandoned)


async def test_a_reconcile_that_overruns_while_acting_executes_no_action_after_the_deadline(
    tmp_path: Path,
    minimal_toml: str,
    caplog: pytest.LogCaptureFixture,
    advance_deadline: Callable[[], None],
) -> None:
    tracker = a_ready_tracker()
    tracker.move_gate = asyncio.Event()
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        engine=HeldEngine(),
        configure=with_max_duration(timedelta(seconds=50)),
    )
    rig.run()
    await until(tracker.move_entered.is_set)
    advance_deadline()

    tracker.move_gate.set()
    await until(lambda: len(events(caplog, "reconcile.abandoned")) == 1)
    await rig.stop()

    abandoned = events(caplog, "reconcile.abandoned")
    assert [without(a, "duration_ms") for a in abandoned] == [
        {"level": "error", "event": "reconcile.abandoned", "project": "alpha", "stage": "acting"}
    ]
    assert 60000 <= abandoned[0]["duration_ms"] < 65000
    assert rig.engine.calls == ["start runner"]
    with rig.store() as store:
        assert store.unsent() == ()
    assert actions_of(rig.journal()[0].decision) == ["ticket.start", "milestone.started"]


# --- stopping


@pytest.mark.scenario("M3-S02")
async def test_stopping_the_daemon_leaves_the_sessions_running(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Stopping the daemon leaves the sessions running."""
    tracker = a_ready_tracker()
    tracker.move_gate = asyncio.Event()
    engine = HeldEngine()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, engine=engine, handle_signals=True)
    rig.run()
    await until(tracker.move_entered.is_set)

    os.kill(os.getpid(), signal.SIGTERM)
    await until(lambda: bool(events(caplog, "daemon.stopping")))
    assert rig.task is not None and not rig.task.done()
    tracker.move_gate.set()
    code = await rig.task

    assert code == 0
    runner = container_name(SESSION, ContainerRole.RUNNER)
    assert (runner in engine.running_names, engine.stopped, engine.removed) == (True, [], [])
    with rig.store() as store:
        [attempt] = store.attempts(ALPHA)
    assert attempt.state is AttemptState.RUNNING
    assert rig.service.calls[0] == "READY=1"
    assert rig.service.calls[-1] == "STOPPING=1"


async def test_a_stop_cancels_the_observation_of_a_hanging_reconcile(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = ObservedTracker(hanging={"ALPHA"})
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: tracker.observed == {"ALPHA": 1})

    code = await rig.stop()

    assert (code, tracker.in_flight) == (0, 0)


async def test_stopping_is_logged_with_its_reason(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)

    await rig.stop()

    assert events(caplog, "daemon.started", "daemon.stopping") == [
        {"level": "info", "event": "daemon.started", "projects": ["alpha"]},
        {"level": "info", "event": "daemon.stopping", "reason": "SIGTERM"},
    ]


# --- starting paused and in shadow mode


@pytest.mark.scenario("M3-S07")
async def test_the_daemon_can_start_paused(tmp_path: Path, minimal_toml: str) -> None:
    """The daemon can start paused."""
    tracker = a_ready_tracker()
    rig = a_rig(
        tmp_path, minimal_toml, tracker=tracker, extra="[orchestrator]\nstart_paused = true\n"
    )
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    await rig.stop()

    with rig.store() as store:
        pause = store.pause(ALPHA)
    assert pause is not None
    assert (pause.cause, pause.until, pause.reason) == (
        PauseCause.MANUAL,
        None,
        "orchestrator.start_paused",
    )
    [entry] = rig.journal()
    assert [a for a in entry.decision.actions if isinstance(a, StartSession)] == []
    assert (tracker.written, rig.engine.calls, entry.dry_run) == ([], [], False)


async def test_start_paused_replaces_the_pause_of_a_usage_limit_with_a_manual_one(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml, extra="[orchestrator]\nstart_paused = true\n")
    with rig.store() as store:
        store.set_pause(
            ALPHA,
            Pause(
                cause=PauseCause.USAGE_LIMIT,
                since=NOW,
                until=NOW + timedelta(hours=3),
                reason="limit",
            ),
        )

    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    await rig.stop()

    with rig.store() as store:
        pause = store.pause(ALPHA)
    assert pause is not None
    assert (pause.cause, pause.until) == (PauseCause.MANUAL, None)


async def test_without_start_paused_nothing_is_paused(tmp_path: Path, minimal_toml: str) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    await rig.stop()

    with rig.store() as store:
        assert store.pause(ALPHA) is None


async def test_shadow_mode_journals_a_dry_run_and_executes_only_the_notifications(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = a_ready_tracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, extra="[orchestrator]\ndry_run = true\n")
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    await rig.stop()

    [entry] = rig.journal()
    assert entry.dry_run is True
    assert [type(a) for a in entry.decision.actions] == [StartSession, Notify]
    assert (tracker.written, rig.engine.calls) == ([], [])
    with rig.store() as store:
        assert store.attempts(ALPHA) == ()
        [queued] = store.unsent()
    assert (queued.event, queued.payload) == (
        "milestone.started",
        NotificationPayload("[dry-run] first session of M1"),
    )


# --- the reload


CHANGED = "\n[reconcile]\njitter = 20\non_container_exit = false\n"


def audit_rows(rig: Rig) -> list[tuple[str, str, str]]:
    with rig.store() as store:
        return store._conn.execute(
            "SELECT method, result, body_json FROM audit ORDER BY id"
        ).fetchall()


async def test_a_sighup_with_a_valid_changed_file_applies_the_hot_keys_and_audits_the_reload(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml, handle_signals=True)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)

    rig.config_path.write_text(
        rig.config_path.read_text(encoding="utf-8") + CHANGED, encoding="utf-8"
    )
    os.kill(os.getpid(), signal.SIGHUP)
    await until(lambda: len(audit_rows(rig)) == 1)
    await rig.stop()

    assert rig.daemon.config.reconcile.jitter == 20
    assert rig.daemon.config.reconcile.on_container_exit is False
    [(method, result, body)] = audit_rows(rig)
    assert (method, result) == ("RELOAD", "accepted")
    assert body == (
        '{"changes":[{"key":"reconcile.jitter","old":10,"new":20,"mode":"hot"},'
        '{"key":"reconcile.on_container_exit","old":true,"new":false,"mode":"hot"}],'
        '"pending":[]}'
    )


async def test_a_sighup_with_an_invalid_file_keeps_the_running_configuration(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml, handle_signals=True)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    before = rig.daemon.config

    rig.config_path.write_text("[reconcile]\njitter = 99\n", encoding="utf-8")
    os.kill(os.getpid(), signal.SIGHUP)
    await until(lambda: len(audit_rows(rig)) == 1)
    await rig.stop()

    assert rig.daemon.config is before
    [(method, result, _)] = audit_rows(rig)
    assert (method, result) == ("RELOAD", "refused")


async def test_a_reload_whose_tracker_check_fails_for_the_network_keeps_the_configuration(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = UnreachableForChecks()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    before = rig.daemon.config
    rig.config_path.write_text(
        rig.config_path.read_text(encoding="utf-8") + CHANGED, encoding="utf-8"
    )
    tracker.unreachable = True

    rig.daemon.reload()
    await until(lambda: len(events(caplog, "config.reload_unchecked")) == 1)
    await rig.stop()

    assert rig.daemon.config is before
    assert audit_rows(rig) == []
    assert events(caplog, "config.reload_unchecked") == [
        {
            "level": "warning",
            "event": "config.reload_unchecked",
            "error": "jira did not answer: network error",
        }
    ]


async def test_a_reload_whose_tracker_check_hangs_is_given_up_at_the_limit_of_a_reconcile(
    tmp_path: Path,
    minimal_toml: str,
    caplog: pytest.LogCaptureFixture,
    advance_deadline: Callable[[], None],
) -> None:
    tracker = UnreachableForChecks(hang=True)
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        configure=with_max_duration(timedelta(seconds=50)),
    )
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    tracker.unreachable = True

    rig.daemon.reload()
    await until(lambda: tracker.checks_started == 1)
    advance_deadline()
    await until(lambda: len(events(caplog, "config.reload_unchecked")) == 1)
    await rig.stop()

    assert events(caplog, "config.reload_unchecked") == [
        {
            "level": "warning",
            "event": "config.reload_unchecked",
            "error": "the tracker check took longer than 0:00:50",
        }
    ]


@dataclass
class UnreachableForChecks(ObservedTracker):
    """The tracker's workflow reads, which a reload makes, fail or hang once `unreachable`."""

    unreachable: bool = False
    hang: bool = False
    breaks: bool = False
    checks_started: int = 0
    checks_cancelled: bool = False

    async def statuses(self, project_key: str) -> list[str]:
        if self.breaks:
            raise RuntimeError("a bug")
        if self.unreachable:
            self.checks_started += 1
            if self.hang:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    self.checks_cancelled = True
                    raise
            raise PeerUnavailable("jira", "network error")
        return list(await super().statuses(project_key))


async def test_the_reconciles_after_a_reload_use_the_new_configuration(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = LiveExits()
    tracker = ObservedTracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, engine=engine)
    rig.run()
    await until(lambda: tracker.observed == {"ALPHA": 1})
    rig.config_path.write_text(
        rig.config_path.read_text(encoding="utf-8") + CHANGED, encoding="utf-8"
    )
    rig.daemon.reload()
    await until(lambda: len(audit_rows(rig)) == 1)

    engine.pushed.put_nowait(RunnerExit(session=SESSION, attempt=Attempt(1), project=ALPHA))
    await engine.settled()
    await scheduler_turn(rig)
    await rig.stop()

    assert tracker.observed == {"ALPHA": 1}


# --- the wait of a ticket in the queue


async def test_the_queue_wait_runs_from_the_first_reconcile_that_found_the_ticket_eligible(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = a_ready_tracker()
    tracker.state_of_fails = 1
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: tracker.state_of_fails == 0)
    await until(lambda: rig.decided(ALPHA) == 1)

    rig.clock.advance(INTERVAL)
    await until(lambda: queue_waits(rig) != [])
    await rig.stop()

    assert queue_waits(rig) == [180.0]


async def test_the_queue_wait_is_unknown_after_a_restart(tmp_path: Path, minimal_toml: str) -> None:
    tracker = a_ready_tracker()
    tracker.state_of_fails = 1
    first = a_rig(tmp_path, minimal_toml, tracker=tracker)
    first.run()
    await until(lambda: tracker.state_of_fails == 0 and first.decided(ALPHA) == 1)
    await first.stop()

    second = a_rig(tmp_path, minimal_toml, tracker=tracker, clock=first.clock, ids=first.ids)
    second.clock.advance(INTERVAL)
    second.run()
    await until(lambda: queue_waits(second) != [])
    await second.stop()

    assert queue_waits(second) == [None]


def queue_waits(rig: Rig) -> list[float | None]:
    with rig.store() as store:
        return [found.metrics.queue_wait_s for found in store.metrics_of_ticket(ALPHA_10)]


# --- what a reconcile can fail on


async def test_a_peer_that_does_not_answer_fails_the_reconcile_and_the_next_one_goes_on(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path, minimal_toml, tracker=ObservedTracker(timeouts=1))
    rig.run()
    await until(lambda: len(events(caplog, "reconcile.failed")) == 1)
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 1)
    await rig.stop()

    assert events(caplog, "reconcile.failed") == [
        {
            "level": "error",
            "event": "reconcile.failed",
            "project": "alpha",
            "error": "observation of alpha failed: jira did not answer: timeout",
        }
    ]


async def test_a_failure_nobody_expected_is_logged_with_its_traceback_and_the_daemon_goes_on(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = BrokenOnce()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: len(events(caplog, "reconcile.failed")) == 1)
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 1)
    await rig.stop()

    assert events(caplog, "reconcile.failed") == [
        {
            "level": "error",
            "event": "reconcile.failed",
            "project": "alpha",
            "error": "RuntimeError: a bug",
            "traceback": True,
        }
    ]


@dataclass
class BrokenOnce(ObservedTracker):
    broken: bool = True

    async def milestones(self, project_key: str) -> Sequence[TrackedMilestone]:
        if self.broken:
            self.broken = False
            raise RuntimeError("a bug")
        return await super().milestones(project_key)


async def test_a_reconcile_that_goes_through_is_logged_with_its_decision(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path, minimal_toml, tracker=a_ready_tracker())
    rig.run()
    await until(lambda: len(events(caplog, "reconcile.finished")) == 1)
    await rig.stop()

    [started, finished] = events(caplog, "reconcile.started", "reconcile.finished")
    assert 0 <= finished["duration_ms"] < 5000
    assert started == {"level": "debug", "event": "reconcile.started", "project": "alpha"}
    assert without(finished, "duration_ms") == {
        "level": "info",
        "event": "reconcile.finished",
        "project": "alpha",
        "decision_id": "d-1",
        "actions": 2,
        "phase": {"M1": "implementing"},
        "dry_run": False,
    }


# --- what the daemon does with the rest


async def test_a_second_stop_changes_nothing(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)

    rig.daemon.stop("SIGTERM")
    rig.daemon.stop("SIGINT")
    assert rig.task is not None
    await rig.task

    assert [e["reason"] for e in events(caplog, "daemon.stopping")] == ["SIGTERM"]


async def test_a_timeout_of_a_peer_is_no_abandoned_reconcile(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path, minimal_toml, tracker=TimingOut())
    rig.run()
    await until(lambda: len(events(caplog, "reconcile.failed")) == 1)
    await rig.stop()

    assert [e["error"] for e in events(caplog, "reconcile.failed")] == ["TimeoutError"]
    assert events(caplog, "reconcile.abandoned") == []


@dataclass
class TimingOut(ObservedTracker):
    async def milestones(self, project_key: str) -> Sequence[TrackedMilestone]:
        raise TimeoutError


async def test_a_reload_that_breaks_is_logged_and_the_daemon_goes_on(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = UnreachableForChecks()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    tracker.breaks = True

    rig.daemon.reload()
    await until(lambda: len(events(caplog, "command.failed")) == 1)
    rig.clock.advance(INTERVAL)
    await until(lambda: rig.decided(ALPHA) == 2)
    await rig.stop()

    assert events(caplog, "command.failed") == [
        {
            "level": "error",
            "event": "command.failed",
            "error": "RuntimeError: a bug",
            "traceback": True,
        }
    ]


async def test_a_stop_cancels_a_reload_that_has_not_ended(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = UnreachableForChecks(hang=True)
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    tracker.unreachable = True
    rig.daemon.reload()
    await until(lambda: tracker.checks_started == 1)

    code = await rig.stop()

    assert (code, tracker.checks_cancelled, events(caplog, "config.reload_unchecked")) == (
        0,
        True,
        [],
    )


async def test_an_engine_that_stops_answering_is_subscribed_to_again(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path, minimal_toml, engine=FakeEngine())
    rig.run()
    await until(lambda: len(events(caplog, "engine.exits_unavailable")) >= 2)
    await rig.stop()

    assert {e["error"] for e in events(caplog, "engine.exits_unavailable")} == {
        "the fake engine does not answer"
    }


# --- the log


async def test_every_event_of_the_daemon_validates_against_the_log_schema(
    tmp_path: Path,
    minimal_toml: str,
    advance_deadline: Callable[[], None],
) -> None:
    tracker = UnreachableForChecks()
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        extra="[orchestrator]\nstart_paused = true\n",
        configure=with_max_duration(timedelta(seconds=50)),
    )
    valid = rig.config_path.read_text(encoding="utf-8")
    with json_log(rig.daemon.config) as lines:
        rig.run()
        await until(lambda: rig.decided(ALPHA) == 1)
        tracker.hanging.add("ALPHA")
        rig.clock.advance(INTERVAL)
        await until(lambda: tracker.observed.get("ALPHA") == 2)
        advance_deadline()
        await until(lambda: "reconcile.abandoned" in {line["event"] for line in lines()})
        tracker.hanging.clear()
        tracker.timeouts = 1
        rig.clock.advance(INTERVAL)
        await until(lambda: "reconcile.failed" in {line["event"] for line in lines()})
        rig.config_path.write_text(valid + CHANGED, encoding="utf-8")
        rig.daemon.reload()
        await until(lambda: len(audit_rows(rig)) == 1)
        rig.config_path.write_text("[reconcile]\njitter = 99\n", encoding="utf-8")
        rig.daemon.reload()
        await until(lambda: len(audit_rows(rig)) == 2)
        rig.config_path.write_text(valid, encoding="utf-8")
        tracker.unreachable = True
        rig.daemon.reload()
        await until(lambda: "config.reload_unchecked" in {line["event"] for line in lines()})
        await rig.stop()
        seen = {line["event"] for line in lines()}

    assert seen >= {
        "daemon.started",
        "daemon.stopping",
        "config.loaded",
        "config.reloaded",
        "config.refused",
        "config.reload_unchecked",
        "project.paused",
        "reconcile.started",
        "reconcile.finished",
        "reconcile.failed",
        "reconcile.abandoned",
    }


async def test_the_daemon_tells_the_service_manager_it_is_ready_once_it_has_started(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    await rig.stop()

    assert rig.service.calls == ["READY=1", "STATUS=running", "WATCHDOG=1", "STOPPING=1"]


async def test_the_start_is_logged_with_the_file_and_the_pauses_with_their_cause(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path, minimal_toml, extra="[orchestrator]\nstart_paused = true\n")
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    await rig.stop()

    assert events(caplog, "config.loaded", "project.paused") == [
        {
            "level": "warning",
            "event": "project.paused",
            "project": "alpha",
            "until": None,
            "cause": "manual",
        },
        {"level": "info", "event": "config.loaded", "file": str(rig.config_path)},
    ]


async def test_every_peer_is_connected_for_the_project_with_the_running_configuration(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    running = rig.daemon.config
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    rig.daemon.reload()
    await until(lambda: len(rig.connects) == 2)
    await rig.stop()

    assert [
        (c[0] is running, c[1], c[2] is rig.shell.environ, c[3] is rig.clock) for c in rig.connects
    ] == [(True, "alpha", True, True)] * 2


async def test_the_daemon_wakes_up_for_the_watchdog_while_projects_run(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = ObservedTracker(gated={"ALPHA"})
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: tracker.in_flight == 1)
    await until(lambda: len(rig.waits) >= 1)
    await rig.stop()

    assert rig.waits[-1] == WATCHDOG


async def test_the_daemon_wakes_up_for_the_next_project_when_it_comes_before_the_watchdog(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml, watchdog_interval=timedelta(hours=1))
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    await until(lambda: bool(rig.waits) and rig.waits[-1] == INTERVAL)
    await rig.stop()

    assert rig.waits[-1] == INTERVAL


async def test_the_daemon_does_not_wake_up_for_a_project_while_a_command_holds_the_reconciles(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = UnreachableForChecks(hang=True)
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, watchdog_interval=timedelta(hours=1))
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    tracker.unreachable = True
    rig.daemon.reload()
    await until(lambda: tracker.checks_started == 1)
    rig.clock.advance(INTERVAL)
    waited = len(rig.waits)
    await until(lambda: len(rig.waits) > waited)
    await rig.stop()

    assert rig.waits[-1] == timedelta(hours=1) - INTERVAL


async def test_a_stop_without_a_reason_is_a_sigterm(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)

    rig.daemon.stop()
    assert rig.task is not None
    await rig.task

    assert [e["reason"] for e in events(caplog, "daemon.stopping")] == ["SIGTERM"]


async def test_a_daemon_told_not_to_handle_signals_leaves_them_alone(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    before = signal.getsignal(signal.SIGHUP)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)

    during = signal.getsignal(signal.SIGHUP)
    await rig.stop()

    assert during is before


async def test_a_loop_that_fails_stops_the_reconcile_that_acts_after_its_action(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = a_ready_tracker()
    tracker.move_gate = asyncio.Event()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, wait=failing_when_acting(tracker))
    rig.run()
    assert rig.task is not None
    with pytest.raises(RuntimeError, match="the loop broke"):
        while not rig.task.done():
            await asyncio.sleep(0.001)
        await rig.task

    assert rig.service.calls[-1] == "STOPPING=1"
    with rig.store() as store:
        assert store.unsent() == ()


def failing_when_acting(tracker: ObservedTracker) -> Callable[[list[timedelta]], Wait]:
    """A pause that breaks the loop once the reconcile is acting, then lets the action end."""

    def build(waits: list[timedelta]) -> Wait:
        async def wait(timeout: timedelta, wake: asyncio.Event) -> None:
            if tracker.move_entered.is_set():
                assert tracker.move_gate is not None
                asyncio.get_running_loop().call_soon(tracker.move_gate.set)
                raise RuntimeError("the loop broke")
            await asyncio.sleep(0.001)

        return wait

    return build


async def scheduler_turn(rig: Rig) -> None:
    before = len(rig.waits)
    await until(lambda: len(rig.waits) > before)


@pytest.mark.parametrize("stage", ["observing", "acting"], ids=["observing", "acting"])
async def test_reload_waits_for_reconciles_and_removes_the_project_between_them(
    tmp_path: Path, minimal_toml: str, stage: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = a_ready_tracker()
    tracker.gated = {"ALPHA"} if stage == "observing" else set()
    tracker.move_gate = asyncio.Event() if stage == "acting" else None
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, engine=HeldEngine(), extra=beta())
    rig.run()
    if stage == "observing":
        await until(lambda: tracker.in_flight == 1 and rig.decided(BETA) == 1)
    else:
        await until(tracker.move_entered.is_set)
        await until(lambda: rig.decided(BETA) == 1)
    data = tomllib.loads(minimal_toml)
    del data["projects"]["alpha"]
    config_file(tmp_path, _toml(data), beta() + "\n[orchestrator]\ndry_run = true\n")
    rig.daemon.reload()
    rig.daemon.request_reconcile("beta")
    await scheduler_turn(rig)
    assert (audit_rows(rig), rig.daemon.config.orchestrator.dry_run, rig.decided(BETA)) == (
        [],
        False,
        1,
    )
    tracker.gate.set()
    if tracker.move_gate is not None:
        tracker.move_gate.set()
    await until(lambda: len(audit_rows(rig)) == 1 and rig.decided(BETA) == 2)
    await rig.stop()
    assert list(rig.daemon.config.projects) == ["beta"]
    assert rig.daemon.config.orchestrator.dry_run is True
    assert (rig.decided(ALPHA), rig.engine.calls, events(caplog, "reconcile.failed")) == (
        1,
        ["start runner"],
        [],
    )


async def test_a_final_action_crossing_the_deadline_is_abandoned(
    tmp_path: Path,
    minimal_toml: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    advance_deadline: Callable[[], None],
) -> None:
    original = SqliteStore.enqueue

    def enqueue(self: SqliteStore, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        advance_deadline()

    monkeypatch.setattr(SqliteStore, "enqueue", enqueue)
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=a_ready_tracker(),
        engine=HeldEngine(),
        configure=with_max_duration(timedelta(seconds=50)),
    )
    rig.run()
    await until(lambda: bool(events(caplog, "reconcile.abandoned", "reconcile.finished")))
    await rig.stop()
    assert events(caplog, "reconcile.finished") == []
    assert [without(e, "duration_ms") for e in events(caplog, "reconcile.abandoned")] == [
        {"level": "error", "event": "reconcile.abandoned", "project": "alpha", "stage": "acting"}
    ]
    with rig.store() as store:
        assert len(store.unsent()) == 1


async def test_a_later_action_failure_keeps_earlier_followers_owned_until_shutdown(
    tmp_path: Path,
    minimal_toml: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(self: SqliteStore, *args: Any, **kwargs: Any) -> None:
        raise StoreError("notification storage failed")

    monkeypatch.setattr(SqliteStore, "enqueue", fail)
    engine = HeldEngine()
    rig = a_rig(tmp_path, minimal_toml, tracker=a_ready_tracker(), engine=engine)
    rig.run()
    await until(lambda: bool(events(caplog, "reconcile.failed")))
    await engine.follow_entered.wait()
    await rig.stop()
    assert engine.follow_cancelled.is_set()
    assert (engine.stopped, engine.removed) == ([], [])


@pytest.mark.parametrize(
    "boundary",
    ["before action", "final action", "finished duration"],
    ids=["before-action", "final-action", "finished-duration"],
)
async def test_deadline_boundaries_and_durations_use_the_exact_monotonic_time(
    tmp_path: Path,
    minimal_toml: str,
    boundary: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracker = a_ready_tracker()
    engine = HeldEngine()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, engine=engine)
    instant = 0.0
    original_observe = tracker.milestones
    original_enqueue = SqliteStore.enqueue

    async def observe(project_key: str) -> Sequence[TrackedMilestone]:
        nonlocal instant
        result = await original_observe(project_key)
        if boundary == "before action":
            instant = 10.0
        return result

    def enqueue(self: SqliteStore, *args: Any, **kwargs: Any) -> None:
        nonlocal instant
        original_enqueue(self, *args, **kwargs)
        instant = 1.25 if boundary == "finished duration" else 10.0

    monkeypatch.setattr(tracker, "milestones", observe)
    monkeypatch.setattr(SqliteStore, "enqueue", enqueue)
    with rig.store() as store:
        with monkeypatch.context() as timing:
            timing.setattr(asyncio.get_running_loop(), "time", lambda: instant)
            await rig.daemon._reconcile_within("alpha", store, rig.daemon.config, 10.0, 0.0)
        for steps in rig.daemon._steps:
            await steps.abandon_followers()
        assert len(store.unsent()) == (0 if boundary == "before action" else 1)
    assert engine.calls == ([] if boundary == "before action" else ["start runner"])
    if boundary == "finished duration":
        assert events(caplog, "reconcile.abandoned") == []
        assert events(caplog, "reconcile.finished") == [
            {
                "level": "info",
                "event": "reconcile.finished",
                "project": "alpha",
                "decision_id": "d-1",
                "actions": 2,
                "phase": {"M1": "implementing"},
                "dry_run": False,
                "duration_ms": 1250.0,
            }
        ]
    else:
        assert events(caplog, "reconcile.finished") == []
        assert events(caplog, "reconcile.abandoned") == [
            {
                "level": "error",
                "event": "reconcile.abandoned",
                "project": "alpha",
                "stage": "acting",
                "duration_ms": 10000.0,
            }
        ]


async def test_shutdown_waits_for_a_cancelled_commands_cleanup_acknowledgement(
    tmp_path: Path,
    minimal_toml: str,
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    @dataclass
    class CleaningTracker(UnreachableForChecks):
        async def statuses(self, project_key: str) -> list[str]:
            try:
                return await super().statuses(project_key)
            except asyncio.CancelledError:
                entered.set()
                await release.wait()
                finished.set()
                raise

    tracker = CleaningTracker(hang=True)
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    tracker.unreachable = True
    rig.daemon.reload()
    await until(lambda: tracker.checks_started == 1)
    rig.daemon.stop()
    await until(entered.is_set)
    for _ in range(3):
        await asyncio.sleep(0)
    assert rig.task is not None and not rig.task.done()
    assert rig.service.calls == ["READY=1", "STATUS=running", "WATCHDOG=1"]
    release.set()
    assert await rig.task == 0
    assert finished.is_set()


async def test_reload_connects_with_the_running_project_and_shell(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    rig.run()
    await until(lambda: rig.decided(ALPHA) == 1)
    rig.connects.clear()

    rig.daemon.reload()
    await until(lambda: len(audit_rows(rig)) == 1)
    await rig.stop()

    assert rig.connects == [(rig.daemon.config, "alpha", rig.shell.environ, rig.shell.clock)]


async def test_a_stopped_daemon_refuses_new_commands_with_its_reason(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    rig.daemon.stop()

    async def work() -> None:
        raise AssertionError("work must not run")

    with pytest.raises(DaemonStopping) as caught:
        await rig.daemon.apply(work)
    assert str(caught.value) == "the daemon is stopping"


async def test_the_daemon_installs_signal_handlers_by_default_and_removes_them(
    tmp_path: Path, minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    daemon = Daemon(
        config=rig.daemon.config, path=rig.config_path, shell=rig.shell, service=rig.service
    )
    calls: list[str] = []

    def install(found: Daemon) -> Callable[[], None]:
        assert found is daemon
        calls.append("installed")
        return lambda: calls.append("removed")

    monkeypatch.setattr("orchestrator.daemon.daemon.install_signal_handlers", install)
    task = asyncio.create_task(daemon.run())
    await until(lambda: calls == ["installed"])
    daemon.stop()
    assert await task == 0
    assert calls == ["installed", "removed"]


def test_a_degraded_project_retains_the_failure_reason(tmp_path: Path, minimal_toml: str) -> None:
    from orchestrator.daemon.health import Reason

    rig = a_rig(tmp_path, minimal_toml)
    with rig.store() as store:
        rig.daemon._degrade("alpha", Reason.TRACKER_UNREACHABLE, "tracker offline", store)

    assert rig.daemon._reason_of("alpha") == "tracker_unreachable"
    assert rig.daemon._api_health() == "degraded"


async def test_reconcile_does_not_settle_a_result_when_interrupted_by_a_base_exception(
    tmp_path: Path, minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    outcomes: list[object] = []

    class Interrupted(BaseException):
        pass

    async def interrupt(*args: Any, **kwargs: Any) -> Any:
        raise Interrupted()

    monkeypatch.setattr(rig.daemon, "_reconcile_within", interrupt)
    monkeypatch.setattr(rig.daemon, "_settle", lambda project, outcome: outcomes.append(outcome))
    monkeypatch.setattr(rig.daemon, "_finished", lambda project: None)
    task = asyncio.current_task()
    assert task is not None
    rig.daemon._tasks["alpha"] = task
    with rig.store() as store, pytest.raises(Interrupted):
        await rig.daemon._reconcile("alpha", store)
    assert outcomes == [None]


async def test_a_cancelled_command_caller_does_not_leave_its_failure_unobserved(
    tmp_path: Path, minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    observed: list[BaseException | None] = []

    class ObservedFuture(asyncio.Future[None]):
        def exception(self) -> BaseException | None:
            result = super().exception()
            observed.append(result)
            return result

    async def work() -> None:
        raise ValueError("work failed")

    loop = asyncio.get_running_loop()
    original = loop.create_future
    settled = ObservedFuture()
    with monkeypatch.context() as patch:
        first = True

        def future() -> asyncio.Future[Any]:
            nonlocal first
            if first:
                first = False
                return settled
            return original()

        patch.setattr(loop, "create_future", future)
        caller = asyncio.create_task(rig.daemon.apply(work))
        await asyncio.sleep(0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    rig.daemon._take_command()
    command = rig.daemon._command
    assert command is not None
    await command
    await asyncio.sleep(0)
    assert len(observed) == 1
    assert isinstance(observed[0], ValueError)
    assert str(observed[0]) == "work failed"


async def test_failure_to_create_exit_watcher_still_closes_api_and_stops_service(
    tmp_path: Path, minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = a_rig(tmp_path, minimal_toml)

    def fail_to_create(coro: Any, *args: Any, **kwargs: Any) -> Any:
        coro.close()
        raise RuntimeError("cannot create exit watcher")

    monkeypatch.setattr(asyncio, "create_task", fail_to_create)
    with pytest.raises(RuntimeError, match=r"^cannot create exit watcher$"):
        await rig.daemon.run()
    assert not (tmp_path / "api.sock").exists()
    assert rig.service.calls == ["STOPPING=1"]


def test_a_reconcile_requested_during_a_dry_run_is_due_when_the_dry_run_finishes(
    tmp_path: Path, minimal_toml: str
) -> None:
    from orchestrator.api.reconciles import ReconcileRequest

    rig = a_rig(tmp_path, minimal_toml)
    scheduler = rig.daemon._scheduler
    scheduler.sync(["alpha"], rig.clock.now())
    scheduler.started("alpha")
    rig.daemon._serving["alpha"] = ReconcileRequest("request-1", "alpha", True)
    rig.daemon.request_reconcile("alpha")
    rig.clock.advance(timedelta(seconds=5))

    rig.daemon._finished("alpha")

    assert scheduler.next_wake() == rig.clock.now()
    assert scheduler.due(rig.clock.now()) == ["alpha"]
