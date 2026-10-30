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

from orchestrator.core.model.snapshot import Pause, PauseCause
from support.daemon import Rig, a_rig, until
from support.maintenance_api import response_errors
from support.reconcile_once import ALPHA

SINCE = datetime(2026, 10, 15, 11, 0, tzinfo=UTC)
RESET = datetime(2026, 10, 15, 17, 10, tzinfo=UTC)
NOT_FOUND = "not_found"


@asynccontextmanager
async def serving(rig: Rig) -> AsyncIterator[Rig]:
    """The daemon of `rig` running, its first reconcile done; stopped on exit."""
    rig.run()
    try:
        await until(lambda: rig.decided(ALPHA) == 1)
        yield rig
    finally:
        await rig.stop()


async def post(rig: Rig, path: str, **kwargs: Any) -> tuple[int, Any]:
    """Status and JSON body of a POST sent over the socket; `path` is sent as written."""
    socket = rig.state.parent / "api.sock"
    async with (
        aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(socket))) as client,
        client.post(URL(f"http://localhost{path}", encoded=True), **kwargs) as response,
    ):
        return response.status, await response.json()


def valid(path: str, status: int, body: Any, template: str | None = None) -> Any:
    """`body`, after checking that the contract allows it as the answer of `status`."""
    assert response_errors("post", template or path, status, body) == []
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
