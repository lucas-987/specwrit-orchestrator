"""The operator's actions on a running daemon: pause, resume, stop, release, kill switch."""

import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from yarl import URL

from orchestrator.core.model.snapshot import Hold, HoldReason, Pause, PauseCause
from orchestrator.core.model.values import ProjectId, TicketKey
from support.daemon import INTERVAL, Rig, a_rig, actions_of, until
from support.fakes import FakeTracker
from support.maintenance_api import response_errors
from support.reconcile_once import ALPHA, with_ready_ticket
from support.records import ALPHA_10, ALPHA_11

SINCE = datetime(2026, 10, 15, 11, 0, tzinfo=UTC)
RESET = datetime(2026, 10, 15, 17, 10, tzinfo=UTC)
BETA = ProjectId("beta")
BETA_5 = TicketKey("BETA-5")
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


async def test_a_manual_pause_replaces_a_usage_limit_pause(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    with rig.store() as store:
        store.set_pause(
            ALPHA,
            Pause(cause=PauseCause.USAGE_LIMIT, since=SINCE, until=RESET, reason="limit reached"),
        )
    async with serving(rig):
        status, _ = await post(rig, "/v1/projects/alpha/pause", json={"reason": "maintenance"})
        pause = paused(rig)

    assert status == 200
    assert pause is not None
    assert (pause.cause, pause.since, pause.until, pause.reason) == (
        PauseCause.MANUAL,
        rig.clock.now(),
        None,
        "maintenance",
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


async def test_a_pause_body_with_an_unknown_field_is_refused_and_changes_nothing(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(
            rig, "/v1/projects/alpha/pause", json={"reason": "maintenance", "until": "tonight"}
        )
        pause = paused(rig)

    assert (status, valid("/v1/projects/alpha/pause", status, body)) == (
        400,
        {"error": "invalid_body", "message": "Request is invalid", "details": {}},
    )
    assert pause is None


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
    rig = a_rig(tmp_path, minimal_toml)
    async with serving(rig):
        status, body = await post(rig, path)
        with rig.store() as store:
            changed = (store.pause(ALPHA), store.holds(ALPHA), store.attempts(ALPHA))

    assert (status, valid(path, status, body, template)) == (
        400,
        {"error": "invalid_parameter", "message": "Request is invalid", "details": {}},
    )
    assert changed == (None, (), ())


# --- resume


def a_manual_pause(rig: Rig) -> None:
    with rig.store() as store:
        store.set_pause(ALPHA, Pause(cause=PauseCause.MANUAL, since=SINCE, reason="maintenance"))


def a_usage_limit_pause(rig: Rig) -> None:
    with rig.store() as store:
        store.set_pause(
            ALPHA,
            Pause(cause=PauseCause.USAGE_LIMIT, since=SINCE, until=RESET, reason="limit reached"),
        )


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
    assert (on[0], read_on, off[0], read_off) == (
        200,
        (200, {"enabled": True}),
        200,
        (200, {"enabled": False}),
    )


async def test_a_kill_switch_body_of_the_wrong_type_is_refused_and_changes_nothing(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(rig, "/v1/kill-switch", json={"enabled": "yes"})
        read = await call(rig, "GET", "/v1/kill-switch")

    assert (status, valid("/v1/kill-switch", status, body)) == (
        400,
        {"error": "invalid_body", "message": "Request is invalid", "details": {}},
    )
    assert read == (200, {"enabled": False})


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

    assert read == (200, {"enabled": True})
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
        status, _ = await post(rig, "/v1/tickets/BETA-5/release")
        with rig.store() as store:
            left = store.holds(BETA)

    assert (status, left) == (200, ())


async def test_releasing_a_ticket_without_a_hold_is_refused_as_not_found(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body = await post(rig, "/v1/tickets/ALPHA-10/release")

    assert (status, valid("/v1/tickets/ALPHA-10/release", status, body)) == (
        404,
        {"error": "not_found", "message": "ALPHA-10 is not held", "details": {}},
    )
