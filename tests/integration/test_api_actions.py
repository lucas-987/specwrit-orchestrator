"""The operator's actions on a running daemon: pause, resume, stop, release, kill switch."""

import asyncio
import gc
import logging
import os
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from yarl import URL

from orchestrator.core.model.attempts import (
    AttemptRecord,
    AttemptState,
    Situation,
    StopCause,
    TicketSituation,
)
from orchestrator.core.model.snapshot import Hold, HoldReason, Pause, PauseCause
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey
from orchestrator.core.model.workflow import WorkflowState
from orchestrator.core.ports.engine import Container, ContainerRole, EngineUnavailable
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.daemon.daemon import DaemonStopping
from support.daemon import INTERVAL, HeldEngine, Rig, a_rig, actions_of, events, until
from support.fakes import FakeTracker, Stopped
from support.maintenance_api import response_errors
from support.reconcile_once import ALPHA, READY_SINCE, a_ticket, with_ready_ticket
from support.records import ALPHA_10, ALPHA_11, publishing, record

SINCE = datetime(2026, 10, 15, 11, 0, tzinfo=UTC)
RESET = datetime(2026, 10, 15, 17, 10, tzinfo=UTC)
BETA = ProjectId("beta")
BETA_5 = TicketKey("BETA-5")
ALPHA_20 = TicketKey("ALPHA-20")
BETA_TOML = """
[projects.beta]
tracker_key = "BETA"
repositories = ["beta"]
enabled = false

[projects.beta.runner.profiles.work]
image = "agent-runner"

[projects.beta.runner.situations]
start_ticket = "work"
resume_ticket = "work"
address_review = "work"
publish_milestone = "work"
"""


@asynccontextmanager
async def serving(rig: Rig, decisions: int = 1) -> AsyncIterator[Rig]:
    """The daemon of `rig` running, with `decisions` journaled; stopped on exit."""
    rig.run()
    try:
        await until(lambda: rig.decided(ALPHA) == decisions)
        yield rig
    finally:
        await rig.stop()


async def call(rig: Rig, method: str, path: str, **kwargs: Any) -> tuple[int, Any]:
    """Status and JSON body of a request sent over the socket; `path` is sent as written."""
    socket = rig.state.parent / "api.sock"
    async with (
        aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(socket))) as client,
        client.request(method, URL(f"http://localhost{path}", encoded=True), **kwargs) as response,
    ):
        return response.status, await response.json()


async def post(rig: Rig, path: str, **kwargs: Any) -> tuple[int, Any]:
    return await call(rig, "POST", path, **kwargs)


def valid(path: str, status: int, body: Any, template: str | None = None) -> Any:
    """`body`, after checking that the contract allows it as the answer of `status`."""
    assert response_errors("post", template or path, status, body) == []
    return body


def valid_get(path: str, status: int, body: Any) -> Any:
    assert response_errors("get", path, status, body) == []
    return body


def paused(rig: Rig) -> Pause | None:
    with rig.store() as store:
        return store.pause(ALPHA)


def audited(rig: Rig) -> list[tuple[Any, ...]]:
    with sqlite3.connect(rig.state / "orchestrator.db") as conn:
        return conn.execute(
            "SELECT peer_uid, method, path, body_json, status, result FROM audit ORDER BY id"
        ).fetchall()


# --- pause


def a_manual_pause(rig: Rig) -> None:
    with rig.store() as store:
        store.set_pause(ALPHA, Pause(cause=PauseCause.MANUAL, since=SINCE, reason="maintenance"))


def a_usage_limit_pause(rig: Rig) -> None:
    with rig.store() as store:
        store.set_pause(
            ALPHA,
            Pause(cause=PauseCause.USAGE_LIMIT, since=SINCE, until=RESET, reason="limit reached"),
        )


async def test_pausing_a_project_pauses_it_for_the_operator_with_the_reason_given(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(rig, "/v1/projects/alpha/pause", json={"reason": "maintenance"})
        pause = paused(rig)

    assert (status, valid("/v1/projects/alpha/pause", status, body)) == (
        200,
        {"project": "alpha", "paused": True},
    )
    assert pause is not None
    assert (pause.cause, pause.until, pause.reason) == (PauseCause.MANUAL, None, "maintenance")


async def test_pausing_without_a_body_leaves_the_reason_empty(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(rig, "/v1/projects/alpha/pause")
        pause = paused(rig)

    assert (status, valid("/v1/projects/alpha/pause", status, body)) == (
        200,
        {"project": "alpha", "paused": True},
    )
    assert pause is not None
    assert (pause.cause, pause.until, pause.reason) == (PauseCause.MANUAL, None, None)


@pytest.mark.parametrize("given", [a_manual_pause, a_usage_limit_pause], ids=["manual", "usage"])
async def test_a_manual_pause_replaces_the_pause_there_is(
    tmp_path: Path, minimal_toml: str, given: Callable[[Rig], None]
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    given(rig)
    async with serving(rig):
        status, body = await post(rig, "/v1/projects/alpha/pause", json={"reason": "again"})
        pause = paused(rig)

    assert (status, valid("/v1/projects/alpha/pause", status, body)) == (
        200,
        {"project": "alpha", "paused": True},
    )
    assert pause is not None
    assert (pause.cause, pause.since, pause.until, pause.reason) == (
        PauseCause.MANUAL,
        rig.clock.now(),
        None,
        "again",
    )


async def test_pausing_an_unknown_project_is_refused_as_not_found(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(rig, "/v1/projects/beta/pause")

    assert (status, valid("/v1/projects/beta/pause", status, body)) == (
        404,
        {"error": "not_found", "message": "no project beta", "details": {}},
    )


@pytest.mark.scenario("M3-S16")
@pytest.mark.parametrize(
    ("path", "template"),
    [
        ("/v1/projects/..%2Falpha/pause", "/v1/projects/{project}/pause"),
        ("/v1/sessions/ALPHA-10%3Brm/stop", "/v1/sessions/{attempt}/stop"),
        ("/v1/tickets/alpha-10/release", "/v1/tickets/{key}/release"),
    ],
    ids=["project", "attempt", "ticket"],
)
async def test_malformed_identifiers_are_refused_before_anything_is_done(
    tmp_path: Path, minimal_toml: str, path: str, template: str
) -> None:
    """Malformed identifiers are refused before anything is done."""
    engine = HeldEngine()
    engine.leave(runner_of_alpha_10())
    rig = a_rig(tmp_path, minimal_toml, tracker=worked_tracker(), engine=engine)
    with rig.store() as store:
        store.put_hold(ALPHA, held(ALPHA_11))
        store.save_attempt(ALPHA, first_attempt())
    async with serving(rig):
        with rig.store() as store:
            before = (store.pause(ALPHA), store.holds(ALPHA), store.attempts(ALPHA))
        status, body = await post(rig, path)
        with rig.store() as store:
            after = (store.pause(ALPHA), store.holds(ALPHA), store.attempts(ALPHA))
        engine.release.set()

    assert (status, valid(path, status, body, template)) == (
        400,
        {"error": "invalid_parameter", "message": "Request is invalid", "details": {}},
    )
    assert (after, engine.stopped) == (before, [])
    assert before[1:] == ((held(ALPHA_11),), (first_attempt(),))


# --- the logs of pause and resume


async def test_pausing_a_project_logs_a_manual_pause_with_no_end(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        await post(rig, "/v1/projects/alpha/pause", json={"reason": "maintenance"})

    assert events(caplog, "project.paused", "project.resumed") == [
        {
            "level": "warning",
            "event": "project.paused",
            "project": "alpha",
            "until": None,
            "cause": "manual",
        }
    ]


@pytest.mark.parametrize(
    ("given", "logged"),
    [(a_manual_pause, True), (a_usage_limit_pause, True), (lambda rig: None, False)],
    ids=["manual", "usage", "not-paused"],
)
async def test_resuming_a_project_logs_only_when_a_pause_was_lifted(
    tmp_path: Path,
    minimal_toml: str,
    caplog: pytest.LogCaptureFixture,
    given: Callable[[Rig], None],
    logged: bool,
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    given(rig)
    caplog.set_level(logging.INFO)
    async with serving(rig):
        await post(rig, "/v1/projects/alpha/resume")

    assert events(caplog, "project.paused", "project.resumed") == (
        [{"level": "info", "event": "project.resumed", "project": "alpha"}] if logged else []
    )


# --- bodies the contract refuses


@pytest.mark.parametrize(
    ("path", "kwargs"),
    [
        ("/v1/projects/alpha/pause", {"json": {"reason": "maintenance", "until": "tonight"}}),
        ("/v1/projects/alpha/pause", {"json": {"reason": 5}}),
        ("/v1/projects/alpha/pause", {"json": {"reason": None}}),
        ("/v1/kill-switch", {"json": {"enabled": "yes"}}),
        ("/v1/kill-switch", {"json": {}}),
        ("/v1/kill-switch", {}),
    ],
    ids=[
        "pause-extra-field",
        "pause-reason-number",
        "pause-reason-null",
        "kill-wrong-type",
        "kill-empty-object",
        "kill-no-body",
    ],
)
async def test_a_body_the_contract_refuses_is_answered_as_invalid_and_changes_nothing(
    tmp_path: Path, minimal_toml: str, path: str, kwargs: dict[str, Any]
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(rig, path, **kwargs)
        pause = paused(rig)
        switch = await call(rig, "GET", "/v1/kill-switch")

    assert (status, valid(path, status, body)) == (
        400,
        {"error": "invalid_body", "message": "Request is invalid", "details": {}},
    )
    assert (pause, switch[0], valid_get("/v1/kill-switch", *switch)) == (
        None,
        200,
        {"enabled": False},
    )


# --- resume


@pytest.mark.parametrize("given", [a_manual_pause, a_usage_limit_pause], ids=["manual", "usage"])
async def test_resuming_a_paused_project_lifts_its_pause(
    tmp_path: Path, minimal_toml: str, given: Callable[[Rig], None]
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    given(rig)
    async with serving(rig):
        status, body = await post(rig, "/v1/projects/alpha/resume")
        pause = paused(rig)

    assert (status, valid("/v1/projects/alpha/resume", status, body)) == (
        200,
        {"project": "alpha", "paused": False},
    )
    assert pause is None


async def test_resuming_a_project_that_is_not_paused_answers_its_unchanged_state(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(rig, "/v1/projects/alpha/resume")
        pause = paused(rig)

    assert (status, valid("/v1/projects/alpha/resume", status, body)) == (
        200,
        {"project": "alpha", "paused": False},
    )
    assert pause is None


async def test_resuming_an_unknown_project_is_refused_as_not_found(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(rig, "/v1/projects/beta/resume")

    assert (status, valid("/v1/projects/beta/resume", status, body)) == (
        404,
        {"error": "not_found", "message": "no project beta", "details": {}},
    )


# --- kill switch


async def test_the_kill_switch_is_off_by_default(tmp_path: Path, minimal_toml: str) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await call(rig, "GET", "/v1/kill-switch")

    assert (status, valid_get("/v1/kill-switch", status, body)) == (200, {"enabled": False})


async def test_the_kill_switch_read_back_after_turning_it_on_and_off(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        on = await post(rig, "/v1/kill-switch", json={"enabled": True})
        read_on = await call(rig, "GET", "/v1/kill-switch")
        off = await post(rig, "/v1/kill-switch", json={"enabled": False})
        read_off = await call(rig, "GET", "/v1/kill-switch")

    assert [valid("/v1/kill-switch", status, body) for status, body in (on, off)] == [
        {"enabled": True},
        {"enabled": False},
    ]
    assert (
        on[0],
        read_on[0],
        valid_get("/v1/kill-switch", *read_on),
        off[0],
        read_off[0],
        valid_get("/v1/kill-switch", *read_off),
    ) == (200, 200, {"enabled": True}, 200, 200, {"enabled": False})


@pytest.mark.scenario("M3-S06")
async def test_the_kill_switch_survives_a_restart(tmp_path: Path, minimal_toml: str) -> None:
    """The kill switch survives a restart."""
    first = a_rig(tmp_path, minimal_toml)
    async with serving(first):
        await post(first, "/v1/kill-switch", json={"enabled": True})

    tracker = FakeTracker()
    with_ready_ticket(tracker)
    second = a_rig(tmp_path, minimal_toml, tracker=tracker, clock=first.clock, ids=first.ids)
    async with serving(second, decisions=2) as rig:
        read = await call(rig, "GET", "/v1/kill-switch")
        entry = rig.journal()[-1]
        rig.clock.advance(INTERVAL)
        rig.daemon.request_reconcile("alpha")
        await until(lambda: rig.decided() == 3)
        started_while_on = list(rig.engine.started)
        await post(rig, "/v1/kill-switch", json={"enabled": False})
        rig.clock.advance(INTERVAL)
        rig.daemon.request_reconcile("alpha")
        await until(lambda: len(rig.engine.started) == 1)

    assert (read[0], valid_get("/v1/kill-switch", *read)) == (200, {"enabled": True})
    assert (actions_of(entry.decision), started_while_on) == ([], [])


# --- release


def held(ticket: TicketKey = ALPHA_10, reason: HoldReason = HoldReason.BUDGET_EXHAUSTED) -> Hold:
    return Hold(ticket=ticket, reason=reason, held_at=SINCE, held_state_entered_at=SINCE)


async def test_releasing_a_held_ticket_removes_its_hold_and_no_other(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    with rig.store() as store:
        store.put_hold(ALPHA, held(ALPHA_10))
        store.put_hold(ALPHA, held(ALPHA_11, HoldReason.TIMED_OUT))
    async with serving(rig):
        status, body = await post(rig, "/v1/tickets/ALPHA-10/release")
        with rig.store() as store:
            left = store.holds(ALPHA)

    assert (status, valid("/v1/tickets/ALPHA-10/release", status, body)) == (
        200,
        {"ticket": "ALPHA-10", "held": False},
    )
    assert left == (held(ALPHA_11, HoldReason.TIMED_OUT),)


async def test_releasing_a_ticket_held_in_another_project_removes_its_hold(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml, extra=BETA_TOML)
    with rig.store() as store:
        store.put_hold(BETA, held(BETA_5))
    async with serving(rig):
        status, body = await post(rig, "/v1/tickets/BETA-5/release")
        with rig.store() as store:
            left = store.holds(BETA)

    assert (status, valid("/v1/tickets/BETA-5/release", status, body), left) == (
        200,
        {"ticket": "BETA-5", "held": False},
        (),
    )


async def test_releasing_a_ticket_without_a_hold_is_refused_as_not_found(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(rig, "/v1/tickets/ALPHA-10/release")

    assert (status, valid("/v1/tickets/ALPHA-10/release", status, body)) == (
        404,
        {"error": "not_found", "message": "ALPHA-10 is not held", "details": {}},
    )


async def test_releasing_a_held_ticket_records_the_time_of_the_release(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    with rig.store() as store:
        store.put_hold(ALPHA, held(ALPHA_10))
    async with serving(rig):
        await post(rig, "/v1/tickets/ALPHA-10/release")
        with rig.store() as store:
            releases = store.releases(ALPHA)

    assert releases == {ALPHA_10: rig.clock.now()}


async def test_a_refused_release_records_nothing(tmp_path: Path, minimal_toml: str) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        await post(rig, "/v1/tickets/ALPHA-10/release")
        with rig.store() as store:
            releases = store.releases(ALPHA)

    assert releases == {}


# --- stop

BEFORE_START = READY_SINCE - timedelta(days=1)


def worked_tracker() -> FakeTracker:
    """ALPHA-10, being worked since READY_SINCE, in the milestone M1 of ALPHA."""
    tracker = FakeTracker()
    tracker.add_issue(ALPHA_10, "In Progress", READY_SINCE)
    tracker.milestones_of = {
        "ALPHA": [
            TrackedMilestone(
                key=Milestone("M1"),
                issue=TicketKey("ALPHA-900"),
                tickets=(a_ticket("ALPHA-10", WorkflowState.BEING_WORKED, "In Progress"),),
            )
        ]
    }
    return tracker


def first_attempt(state: AttemptState = AttemptState.RUNNING) -> AttemptRecord:
    """The first attempt of ALPHA-10, which started the state entry it is worked in."""
    return replace(
        record(1, state=state),
        request_state_entered_at=BEFORE_START,
        moved_state_entered_at=READY_SINCE,
    )


def runner_of_alpha_10() -> Container:
    return Container(
        session=SessionId("ALPHA-10"),
        attempt=Attempt(1),
        project=ALPHA,
        situation=Situation.START_TICKET,
        role=ContainerRole.RUNNER,
    )


def stored_attempts(rig: Rig) -> tuple[AttemptRecord, ...]:
    with rig.store() as store:
        return store.attempts(ALPHA)


def held_tickets(rig: Rig) -> list[tuple[TicketKey, HoldReason]]:
    with rig.store() as store:
        return [(hold.ticket, hold.reason) for hold in store.holds(ALPHA)]


@pytest.mark.scenario("M3-S10")
async def test_stopping_a_session_cancels_it_and_holds_the_ticket_without_touching_the_tracker(
    tmp_path: Path, minimal_toml: str
) -> None:
    """Stopping a session cancels it and holds the ticket without touching the tracker."""
    engine = HeldEngine()
    engine.leave(runner_of_alpha_10())
    tracker = worked_tracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, engine=engine)
    with rig.store() as store:
        store.save_attempt(ALPHA, first_attempt())
    async with serving(rig):
        status, body = await post(rig, "/v1/sessions/ALPHA-10-a1/stop")
        [saved] = stored_attempts(rig)
        engine.release.set()
        await until(lambda: stored_attempts(rig)[0].state is AttemptState.COLLECTING)
        rig.clock.advance(INTERVAL)
        rig.daemon.request_reconcile("alpha")
        await until(lambda: held_tickets(rig) != [])
        [ended] = stored_attempts(rig)

    assert (status, valid("/v1/sessions/ALPHA-10-a1/stop", status, body)) == (
        200,
        {"attempt": "ALPHA-10-a1", "outcome": "cancelled"},
    )
    assert (saved.state, saved.stop_cause) == (AttemptState.RUNNING, StopCause.OPERATOR)
    assert engine.stopped == [
        Stopped(SessionId("ALPHA-10"), ContainerRole.RUNNER, rig.daemon.config.sessions.stop_grace)
    ]
    assert ended.state is AttemptState.CANCELLED
    assert held_tickets(rig) == [(ALPHA_10, HoldReason.CANCELLED)]
    assert (tracker.written, tracker.status_of(ALPHA_10)) == ([], "In Progress")


async def test_stopping_an_unknown_attempt_is_refused_as_not_found(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(rig, "/v1/sessions/ALPHA-10-a1/stop")

    assert (status, valid("/v1/sessions/ALPHA-10-a1/stop", status, body)) == (
        404,
        {"error": "not_found", "message": "no attempt ALPHA-10-a1", "details": {}},
    )


async def test_stopping_another_attempt_of_a_known_session_is_refused_as_not_found(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    with rig.store() as store:
        store.save_attempt(ALPHA, record(1, state=AttemptState.FAILED))
    async with serving(rig):
        status, body = await post(rig, "/v1/sessions/ALPHA-10-a2/stop")

    assert (status, valid("/v1/sessions/ALPHA-10-a2/stop", status, body)) == (
        404,
        {"error": "not_found", "message": "no attempt ALPHA-10-a2", "details": {}},
    )


@pytest.mark.parametrize(
    "state",
    [state for state in AttemptState if state is not AttemptState.RUNNING],
    ids=lambda state: state.value,
)
async def test_stopping_an_attempt_that_is_not_running_is_refused_with_its_state(
    tmp_path: Path, minimal_toml: str, state: AttemptState
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    async with serving(rig):
        with rig.store() as store:
            store.save_attempt(ALPHA, record(1, state=state))
        status, body = await post(rig, "/v1/sessions/ALPHA-10-a1/stop")
        [kept] = stored_attempts(rig)

    assert (status, valid("/v1/sessions/ALPHA-10-a1/stop", status, body)) == (
        409,
        {
            "error": "conflict",
            "message": f"attempt ALPHA-10-a1 is {state.value}, not running",
            "details": {},
        },
    )
    assert (kept.state, kept.stop_cause, rig.engine.stopped) == (state, None, [])


async def test_stopping_the_publication_of_a_milestone_stops_its_session(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = HeldEngine()
    rig = a_rig(tmp_path, minimal_toml, engine=engine)
    engine.leave(
        Container(
            session=SessionId("alpha-m1-publish"),
            attempt=Attempt(1),
            project=ALPHA,
            situation=Situation.PUBLISH_MILESTONE,
            role=ContainerRole.RUNNER,
        )
    )
    with rig.store() as store:
        store.save_attempt(ALPHA, publishing())
    async with serving(rig):
        status, body = await post(rig, "/v1/sessions/alpha-m1-publish-a1/stop")
        [saved] = stored_attempts(rig)
        engine.release.set()

    assert (status, valid("/v1/sessions/alpha-m1-publish-a1/stop", status, body)) == (
        200,
        {"attempt": "alpha-m1-publish-a1", "outcome": "cancelled"},
    )
    assert (saved.stop_cause, [stop.session for stop in engine.stopped]) == (
        StopCause.OPERATOR,
        [SessionId("alpha-m1-publish")],
    )


async def test_stopping_a_session_of_a_disabled_project_stops_it(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = HeldEngine()
    rig = a_rig(tmp_path, minimal_toml, extra=BETA_TOML, engine=engine)
    engine.leave(replace(runner_of_alpha_10(), project=BETA))
    with rig.store() as store:
        store.save_attempt(BETA, first_attempt())
    async with serving(rig):
        status, body = await post(rig, "/v1/sessions/ALPHA-10-a1/stop")
        with rig.store() as store:
            [saved] = store.attempts(BETA)
        engine.release.set()

    assert (status, valid("/v1/sessions/ALPHA-10-a1/stop", status, body)) == (
        200,
        {"attempt": "ALPHA-10-a1", "outcome": "cancelled"},
    )
    assert (saved.stop_cause, len(engine.stopped)) == (StopCause.OPERATOR, 1)


async def test_stopping_a_session_whose_container_is_gone_still_cancels_it(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    async with serving(rig):
        with rig.store() as store:
            store.save_attempt(ALPHA, first_attempt())
        status, body = await post(rig, "/v1/sessions/ALPHA-10-a1/stop")
        [saved] = stored_attempts(rig)

    assert (status, valid("/v1/sessions/ALPHA-10-a1/stop", status, body)) == (
        200,
        {"attempt": "ALPHA-10-a1", "outcome": "cancelled"},
    )
    assert saved.stop_cause is StopCause.OPERATOR


@dataclass
class DeafEngine(HeldEngine):
    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None:
        raise EngineUnavailable("the engine went away")


async def test_stopping_a_session_while_the_engine_does_not_answer_is_refused_as_unavailable(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = DeafEngine()
    engine.leave(runner_of_alpha_10())
    rig = a_rig(tmp_path, minimal_toml, tracker=worked_tracker(), engine=engine)
    with rig.store() as store:
        store.save_attempt(ALPHA, first_attempt())
    async with serving(rig):
        status, body = await post(rig, "/v1/sessions/ALPHA-10-a1/stop")
        [saved] = stored_attempts(rig)
        engine.release.set()

    assert (status, valid("/v1/sessions/ALPHA-10-a1/stop", status, body)) == (
        503,
        {
            "error": "peer_unavailable",
            "message": "the container engine did not answer",
            "details": {},
        },
    )
    assert (saved.state, saved.stop_cause) == (AttemptState.RUNNING, StopCause.OPERATOR)


@pytest.mark.scenario("M3-S09")
async def test_pausing_a_project_stops_new_starts_not_the_running_session(
    tmp_path: Path, minimal_toml: str
) -> None:
    """Pausing a project stops new starts, not the running session."""
    engine = HeldEngine()
    engine.leave(runner_of_alpha_10())
    tracker = worked_tracker()
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        engine=engine,
        extra="[sessions]\nmax_concurrent = 2\n",
    )
    with rig.store() as store:
        store.save_attempt(ALPHA, first_attempt())
    async with serving(rig):
        tracker.add_issue(ALPHA_20, "Ready", READY_SINCE)
        tracker.milestones_of = {
            "ALPHA": [
                *tracker.milestones_of["ALPHA"],
                TrackedMilestone(
                    key=Milestone("M4"),
                    issue=TicketKey("ALPHA-904"),
                    tickets=(a_ticket("ALPHA-20", WorkflowState.READY_TO_PICK, "Ready"),),
                ),
            ]
        }
        pausing = await post(rig, "/v1/projects/alpha/pause", json={"reason": "maintenance"})
        pause = paused(rig)
        rig.clock.advance(INTERVAL)
        rig.daemon.request_reconcile("alpha")
        await until(lambda: rig.decided() == 2)
        while_paused = (list(engine.started), list(engine.stopped), stored_attempts(rig)[0].state)
        await post(rig, "/v1/projects/alpha/resume")
        rig.clock.advance(INTERVAL)
        rig.daemon.request_reconcile("alpha")
        await until(lambda: len(engine.started) == 1)
        engine.release.set()

    assert pausing[0] == 200
    assert pause is not None
    assert (pause.cause, pause.reason) == (PauseCause.MANUAL, "maintenance")
    assert while_paused == ([], [], AttemptState.RUNNING)
    assert [spec.container.session for spec in engine.started] == [SessionId("ALPHA-20")]


# --- the daemon stops


@dataclass
class GatedTracker(FakeTracker):
    """A tracker whose milestones are not answered until `open` is set."""

    open: asyncio.Event = field(default_factory=asyncio.Event)

    async def milestones(self, project_key: str) -> list[TrackedMilestone]:
        await self.open.wait()
        return list(await super().milestones(project_key))


def spying_on_apply(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> list[Callable[[], Any]]:
    """The works the actions submit to the daemon, in order; set before the daemon runs. A work
    is listed in the step that queues it, so a listed work is waiting for the loop."""
    submitted: list[Callable[[], Any]] = []
    original = rig.daemon.apply

    async def apply(work: Callable[[], Awaitable[None]]) -> None:
        submitted.append(work)
        await original(work)

    monkeypatch.setattr(rig.daemon, "apply", apply)
    return submitted


INTERNAL_ERROR = {"error": "500", "message": "Internal server error", "details": {}}


async def test_an_action_still_waiting_for_the_loop_when_the_daemon_stops_is_answered_with_an_error(
    tmp_path: Path, minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracker = GatedTracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    submitted = spying_on_apply(rig, monkeypatch)
    rig.run()
    await until(lambda: "READY=1" in rig.service.calls)
    waiting = asyncio.create_task(post(rig, "/v1/projects/alpha/pause"))
    await until(lambda: len(submitted) == 1)

    await rig.stop()
    status, body = await asyncio.wait_for(waiting, timeout=3)

    assert (status, valid("/v1/projects/alpha/pause", status, body)) == (500, INTERNAL_ERROR)
    assert paused(rig) is None
    assert [(row[1], row[2], row[4], row[5]) for row in audited(rig)] == [
        ("POST", "/v1/projects/alpha/pause", 500, "500")
    ]


async def test_the_daemon_applies_no_action_once_it_is_stopping(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    async with serving(rig):
        rig.daemon.stop()

        async def work() -> None:
            raise AssertionError("applied")

        with pytest.raises(DaemonStopping):
            await rig.daemon.apply(work)


async def test_commands_are_applied_in_the_order_they_were_submitted(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = GatedTracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    applied: list[str] = []

    def writing(name: str) -> Callable[[], Awaitable[None]]:
        async def work() -> None:
            applied.append(name)

        return work

    rig.run()
    await until(lambda: "READY=1" in rig.service.calls)
    tasks = [asyncio.create_task(rig.daemon.apply(writing(name))) for name in ("first", "second")]
    await asyncio.sleep(0)
    assert applied == []
    tracker.open.set()
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=3)
    await rig.stop()

    assert applied == ["first", "second"]


async def test_a_caller_that_gives_up_before_its_command_runs_does_not_break_the_command(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    tracker = GatedTracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    ran: list[str] = []

    async def work() -> None:
        ran.append("ran")

    rig.run()
    await until(lambda: "READY=1" in rig.service.calls)
    caller = asyncio.create_task(rig.daemon.apply(work))
    await asyncio.sleep(0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    tracker.open.set()
    await until(lambda: ran == ["ran"])
    after = await rig.stop()

    assert (ran, after, events(caplog, "command.failed")) == (["ran"], 0, [])


async def test_a_caller_that_gives_up_before_the_daemon_stops_does_not_break_the_stop(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = GatedTracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    loop = asyncio.get_running_loop()
    unretrieved: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _, context: unretrieved.append(context))
    ran: list[str] = []

    async def work() -> None:
        ran.append("ran")

    rig.run()
    await until(lambda: "READY=1" in rig.service.calls)
    caller = asyncio.create_task(rig.daemon.apply(work))
    await asyncio.sleep(0)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    after = await rig.stop()
    del caller
    gc.collect()

    assert (ran, after, unretrieved) == ([], 0, [])


# --- the audit


@pytest.mark.scenario("M3-S17")
async def test_every_action_is_audited(tmp_path: Path, minimal_toml: str) -> None:
    """Every action is audited."""
    rig = a_rig(tmp_path, minimal_toml)
    with rig.store() as store:
        store.put_hold(ALPHA, held())
    async with serving(rig):
        await post(rig, "/v1/projects/alpha/pause", json={"reason": "maintenance"})
        await post(rig, "/v1/tickets/ALPHA-10/release")
        await post(rig, "/v1/kill-switch", json={"enabled": True})

    uid = os.getuid()
    assert audited(rig) == [
        (uid, "POST", "/v1/projects/alpha/pause", '{"reason":"maintenance"}', 200, "ok"),
        (uid, "POST", "/v1/tickets/ALPHA-10/release", None, 200, "ok"),
        (uid, "POST", "/v1/kill-switch", '{"enabled":true}', 200, "ok"),
    ]


@pytest.mark.parametrize(
    ("path", "kwargs", "audit"),
    [
        ("/v1/projects/alpha/resume", {}, (None, 200, "ok")),
        ("/v1/sessions/ALPHA-10-a1/stop", {}, (None, 200, "ok")),
        ("/v1/sessions/ALPHA-10-a2/stop", {}, (None, 404, "not_found")),
        ("/v1/sessions/ALPHA-11-a1/stop", {}, (None, 409, "conflict")),
        (
            "/v1/projects/beta/pause",
            {"json": {"reason": "x"}},
            ('{"reason":"x"}', 404, "not_found"),
        ),
    ],
    ids=["resume", "stop", "stop-unknown", "stop-not-running", "pause-unknown"],
)
async def test_every_other_action_and_refusal_is_audited(
    tmp_path: Path,
    minimal_toml: str,
    path: str,
    kwargs: dict[str, Any],
    audit: tuple[str | None, int, str],
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    async with serving(rig):
        with rig.store() as store:
            store.save_attempt(ALPHA, record(1, state=AttemptState.RUNNING))
            store.save_attempt(
                ALPHA,
                record(1, SessionId("ALPHA-11"), AttemptState.FAILED, ticket=ALPHA_11),
            )
        await post(rig, path, **kwargs)

    assert audited(rig) == [(os.getuid(), "POST", path, *audit)]


async def test_a_refused_action_is_audited_with_its_status_and_code(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        await post(rig, "/v1/tickets/ALPHA-10/release")

    assert audited(rig) == [
        (os.getuid(), "POST", "/v1/tickets/ALPHA-10/release", None, 404, "not_found")
    ]


async def test_an_operation_without_a_handler_is_still_not_found(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        # `/v1/metrics/summary` is in the contract but no handler serves it yet, so its 404
        # is not a contract response and is not validated.
        status, body = await call(rig, "GET", "/v1/metrics/summary")

    assert (status, body) == (
        404,
        {"error": "not_found", "message": "Path is not known", "details": {}},
    )


# --- the resumption after a release


def stopped_attempt(number: int, situation: TicketSituation) -> AttemptRecord:
    """An attempt of ALPHA-10 in the state entry it is worked in, ended `agent_stopped` long ago."""
    return replace(
        record(number, state=AttemptState.AGENT_STOPPED, situation=situation),
        requested_at=SINCE,
        ended_at=SINCE,
        request_state_entered_at=READY_SINCE if number > 1 else BEFORE_START,
        moved_state_entered_at=READY_SINCE if number == 1 else None,
    )


@pytest.mark.scenario("M3-S21")
async def test_a_held_ticket_can_be_released(tmp_path: Path, minimal_toml: str) -> None:
    """A held ticket can be released."""
    engine = HeldEngine()
    rig = a_rig(tmp_path, minimal_toml, tracker=worked_tracker(), engine=engine)
    with rig.store() as store:
        store.save_attempt(ALPHA, stopped_attempt(1, Situation.START_TICKET))
        store.save_attempt(ALPHA, stopped_attempt(2, Situation.RESUME_TICKET))
        store.put_hold(
            ALPHA,
            Hold(
                ticket=ALPHA_10,
                reason=HoldReason.BUDGET_EXHAUSTED,
                held_at=SINCE,
                held_state_entered_at=READY_SINCE,
            ),
        )
    async with serving(rig):
        status, body = await post(rig, "/v1/tickets/ALPHA-10/release")
        with rig.store() as store:
            holds = store.holds(ALPHA)
        rig.clock.advance(INTERVAL)
        rig.daemon.request_reconcile("alpha")
        await until(lambda: len(engine.started) == 1)

    assert (status, valid("/v1/tickets/ALPHA-10/release", status, body)) == (
        200,
        {"ticket": "ALPHA-10", "held": False},
    )
    assert holds == ()
    [resumed] = engine.started
    assert (resumed.container.session, resumed.container.attempt, resumed.container.situation) == (
        SessionId("ALPHA-10"),
        Attempt(3),
        Situation.RESUME_TICKET,
    )
