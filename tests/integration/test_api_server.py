import asyncio
import errno
import os
import socket
import sqlite3
import stat
import struct
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import aiohttp
import pytest
from aiohttp import web

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.api.actions import Actions
from orchestrator.api.server import Server, _peer_uid
from orchestrator.config.model import Api
from orchestrator.config.units import Size
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.daemon.daemon import DaemonStopping
from orchestrator.redaction import Redactor
from support.daemon import INTERVAL, a_rig, json_log, until
from support.fakes import FakeTracker
from support.maintenance_api import response_errors
from support.reconcile_once import ALPHA

NOT_FOUND = {"error": "not_found", "message": "Path is not known", "details": {}}
FORBIDDEN = {"error": "forbidden", "message": "Caller is not allowed", "details": {}}


async def call(path: Path, method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
    """Status and JSON body of one request sent over the socket at `path`."""
    async with (
        aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
        client.request(method, f"http://localhost{url}", **kwargs) as response,
    ):
        return response.status, await response.json()


def test_the_contract_is_read_and_validated_once_for_all_the_servers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validating the contract takes a good part of a second and blocks the event loop; a daemon
    restarted many times in one process (as the chaos test does) must not pay it each time."""
    from openapi_core import OpenAPI

    from orchestrator.api import server as module

    module._contract.cache_clear()
    loaded: list[str] = []
    original = OpenAPI.from_file_path

    def counting(path: str) -> OpenAPI:
        loaded.append(path)
        return original(path)

    monkeypatch.setattr(OpenAPI, "from_file_path", counting)
    for name in ("one.sock", "two.sock"):
        Server(
            Api(socket=tmp_path / name), lambda: "ok", lambda *args: None, Redactor(frozenset(), ())
        )

    assert len(loaded) == 1


async def test_the_socket_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    try:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    finally:
        await server.close()


async def test_a_server_without_a_projects_provider_lists_no_project(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    try:
        status, body = await call(path, "GET", "/v1/projects")
    finally:
        await server.close()

    assert (status, body) == (200, {"projects": []})


async def test_health_reports_the_status_and_the_version(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    try:
        status, body = await call(path, "GET", "/v1/health")
        assert (status, body) == (200, {"status": "ok", "version": "0.1.0"})
        assert response_errors("get", "/v1/health", 200, body) == []
    finally:
        await server.close()


@pytest.mark.scenario("M3-S15")
async def test_another_local_user_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Another local user is refused."""
    caplog.set_level("INFO")
    path = tmp_path / "api.sock"
    server = Server(
        Api(socket=path, allowed_uids=()),
        lambda: "ok",
        lambda *args: None,
        Redactor(frozenset(), ()),
    )
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.get("http://localhost/v1/health") as response,
        ):
            body = await response.json()
            assert (response.status, body) == (403, FORBIDDEN)
            assert response_errors("get", "/v1/health", 403, body) == []
        assert [
            (r.getMessage(), r.__dict__["event"], r.__dict__["peer_uid"])
            for r in caplog.records
            if getattr(r, "event", None) == "api.request"
        ] == [("api.request", "api.request", os.getuid())]
    finally:
        await server.close()


async def test_a_peer_uid_that_cannot_be_read_is_reported_without_audit(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(request: web.Request) -> int:
        raise OSError("secret connection closed")

    monkeypatch.setattr("orchestrator.api.server._peer_uid", unreadable)
    caplog.set_level("INFO")
    rows: list[tuple[object, ...]] = []
    path = tmp_path / "api.sock"
    server = Server(
        Api(socket=path),
        lambda: "ok",
        lambda *args: rows.append(args),
        Redactor(frozenset({"secret"}), ()),
    )
    await server.start()
    try:
        status, body = await call(path, "POST", "/v1/projects/alpha/pause", json={})
        assert (status, body) == (
            500,
            {"error": "500", "message": "Internal server error", "details": {}},
        )
        assert response_errors("post", "/v1/projects/alpha/pause", 500, body) == []
    finally:
        await server.close()
    assert rows == []
    assert [r.getMessage() for r in caplog.records if r.levelname == "ERROR"] == [
        "api.error: [redacted] connection closed"
    ]
    assert [
        (r.__dict__["status"], r.__dict__["peer_uid"])
        for r in caplog.records
        if r.getMessage() == "api.request"
    ] == [(500, None)]


async def test_unexpected_failure_is_reported_without_the_secret(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> str:
        raise ValueError("secret value")

    path = tmp_path / "api.sock"
    server = Server(
        Api(socket=path), broken, lambda *args: None, Redactor(frozenset({"secret"}), ())
    )
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.get("http://localhost/v1/health") as response,
        ):
            body = await response.json()
            assert (response.status, body) == (
                500,
                {"error": "500", "message": "Internal server error", "details": {}},
            )
            assert response_errors("get", "/v1/health", 500, body) == []
        assert caplog.messages == ["api.error: [redacted] value"]
    finally:
        await server.close()


@pytest.mark.parametrize(
    ("body", "content_type", "status", "code", "message"),
    [
        (b'{"reason":"x"}', "application/json", 404, "not_found", "Path is not known"),
        (
            b'{"reason":"xx"}',
            "application/json",
            413,
            "request_too_large",
            "Request body is too large",
        ),
        (b'{"extra":1}', "application/json", 400, "invalid_body", "Request is invalid"),
        (b"not json", "application/json", 400, "invalid_body", "Request body must be JSON"),
        (b"{}", "text/plain", 400, "invalid_body", "Request body must be JSON"),
    ],
    # A body exactly at the limit passes the size guard and the schema; the route has no handler
    # yet, so it is answered by the placeholder not_found.
    ids=["at the limit", "over the limit", "unknown field", "malformed", "wrong content type"],
)
async def test_body_is_guarded_and_validated(
    tmp_path: Path, body: bytes, content_type: str, status: int, code: str, message: str
) -> None:
    path = tmp_path / "api.sock"
    server = Server(
        Api(socket=path, max_request_size=Size(14)),
        lambda: "ok",
        lambda *args: None,
        Redactor(frozenset(), ()),
    )
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.post(
                "http://localhost/v1/projects/alpha/pause",
                data=body,
                headers={"Content-Type": content_type},
            ) as response,
        ):
            data = await response.json()
            assert (response.status, data) == (
                status,
                {"error": code, "message": message, "details": {}},
            )
            assert response_errors("post", "/v1/projects/alpha/pause", status, data) == []
    finally:
        await server.close()


async def test_post_is_audited_and_get_is_not(tmp_path: Path) -> None:
    rows: list[tuple[object, ...]] = []
    path = tmp_path / "api.sock"
    server = Server(
        Api(socket=path, allowed_uids=()),
        lambda: "ok",
        lambda *args: rows.append(args),
        Redactor(frozenset(), ()),
    )
    await server.start()
    try:
        async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client:
            async with client.post(
                "http://localhost/v1/projects/alpha/pause", json={"reason": "test"}
            ) as response:
                body = await response.json()
                assert (response.status, body) == (403, FORBIDDEN)
                assert response_errors("post", "/v1/projects/alpha/pause", 403, body) == []
            async with client.get("http://localhost/v1/health") as response:
                assert response.status == 403
        assert rows == [
            (os.getuid(), "POST", "/v1/projects/alpha/pause", {"reason": "test"}, 403, "forbidden")
        ]
    finally:
        await server.close()


async def test_daemon_serves_health_after_opening_store(tmp_path: Path, minimal_toml: str) -> None:
    rig = a_rig(tmp_path, minimal_toml, extra=f'[api]\nsocket = "{tmp_path / "daemon.sock"}"\n')
    rig.run()
    try:
        await until(lambda: "READY=1" in rig.service.calls)
        async with (
            aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(path=str(tmp_path / "daemon.sock"))
            ) as client,
            client.get("http://localhost/v1/health") as response,
        ):
            assert (response.status, await response.json()) == (
                200,
                {"status": "ok", "version": "0.1.0"},
            )
    finally:
        await rig.stop()
    assert not (tmp_path / "daemon.sock").exists()


async def test_server_reports_a_missing_socket_directory(tmp_path: Path) -> None:
    path = tmp_path / "missing" / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    with pytest.raises(FileNotFoundError) as refusal:
        await server.start()
    assert (refusal.value.errno, refusal.value.strerror) == (
        errno.ENOENT,
        "No such file or directory",
    )


async def test_a_stale_socket_is_replaced(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(path))
    sock.close()
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.get("http://localhost/v1/health") as response,
        ):
            assert (response.status, await response.json()) == (
                200,
                {"status": "ok", "version": "0.1.0"},
            )
    finally:
        await server.close()


async def test_daemon_persists_forbidden_request(tmp_path: Path, minimal_toml: str) -> None:
    rig = a_rig(
        tmp_path,
        minimal_toml,
        extra=f'[api]\nsocket = "{tmp_path / "daemon.sock"}"\nallowed_uids = [{os.getuid() + 1}]\n',
    )
    rig.run()
    try:
        await until(lambda: "READY=1" in rig.service.calls)
        async with (
            aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(path=str(tmp_path / "daemon.sock"))
            ) as client,
            client.post(
                "http://localhost/v1/projects/alpha/pause", json={"reason": "maintenance"}
            ) as response,
        ):
            assert response.status == 403
        with sqlite3.connect(rig.state / "orchestrator.db") as conn:
            assert conn.execute(
                "SELECT peer_uid, method, path, body_json, status, result FROM audit"
            ).fetchall() == [
                (
                    os.getuid(),
                    "POST",
                    "/v1/projects/alpha/pause",
                    '{"reason":"maintenance"}',
                    403,
                    "forbidden",
                )
            ]
    finally:
        await rig.stop()


async def test_request_log_matches_the_schema(tmp_path: Path, minimal_toml: str) -> None:
    rig = a_rig(tmp_path, minimal_toml)
    with json_log(rig.daemon.config) as lines:
        rig.run()
        try:
            await until(lambda: "READY=1" in rig.service.calls)
            async with (
                aiohttp.ClientSession(
                    connector=aiohttp.UnixConnector(path=str(tmp_path / "api.sock"))
                ) as client,
                client.get("http://localhost/v1/health") as response,
            ):
                assert response.status == 200
            async with (
                aiohttp.ClientSession(
                    connector=aiohttp.UnixConnector(path=str(tmp_path / "api.sock"))
                ) as client,
                client.post(
                    "http://localhost/v1/projects/alpha/pause",
                    data="bad",
                    headers={"Content-Type": "application/json"},
                ) as response,
            ):
                assert response.status == 400
            records = [line for line in lines() if line["event"] == "api.request"]
            assert [
                (record["method"], record["path"], record["status"], record["peer_uid"])
                for record in records
            ] == [
                ("GET", "/v1/health", 200, os.getuid()),
                ("POST", "/v1/projects/alpha/pause", 400, os.getuid()),
            ]
        finally:
            await rig.stop()


async def test_invalid_path_parameter_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.post("http://localhost/v1/tickets/invalid/release") as response,
        ):
            body = await response.json()
            assert (response.status, body) == (
                400,
                {"error": "invalid_parameter", "message": "Request is invalid", "details": {}},
            )
            assert response_errors("post", "/v1/tickets/invalid/release", 400, body) == []
    finally:
        await server.close()


async def test_missing_required_body_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.post("http://localhost/v1/reconcile") as response,
        ):
            body = await response.json()
            assert (response.status, body) == (
                400,
                {"error": "invalid_body", "message": "Request is invalid", "details": {}},
            )
            assert response_errors("post", "/v1/reconcile", 400, body) == []
    finally:
        await server.close()


async def test_an_active_socket_is_not_replaced(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    first = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    second = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await first.start()
    try:
        with pytest.raises(OSError, match="socket is in use") as refusal:
            await second.start()
        assert (refusal.value.errno, refusal.value.strerror, refusal.value.filename) == (
            errno.EADDRINUSE,
            "socket is in use",
            str(path),
        )
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.get("http://localhost/v1/health") as response,
        ):
            assert response.status == 200
    finally:
        await first.close()


async def test_unknown_path_returns_not_found(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.get("http://localhost/v1/missing") as response,
        ):
            assert (response.status, await response.json()) == (
                404,
                {"error": "not_found", "message": "Path is not known", "details": {}},
            )
    finally:
        await server.close()


async def test_audit_failure_returns_contract_error_and_logs_request(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def fail(*args: object) -> None:
        raise RuntimeError("secret failure")

    caplog.set_level("INFO")
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", fail, Redactor(frozenset({"secret"}), ()))
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.post("http://localhost/v1/projects/alpha/pause", json={}) as response,
        ):
            assert (response.status, await response.json()) == (
                500,
                {"error": "500", "message": "Internal server error", "details": {}},
            )
        assert [
            (r.__dict__["status"], r.__dict__["peer_uid"])
            for r in caplog.records
            if r.__dict__.get("event") == "api.request"
        ] == [(500, os.getuid())]
        assert [r.message for r in caplog.records if r.levelname == "ERROR"] == [
            "api.error: [redacted] failure"
        ]
    finally:
        await server.close()


async def test_failed_site_start_cleans_socket_and_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(self: web.SockSite) -> None:
        raise OSError("cannot start")

    monkeypatch.setattr(web.SockSite, "start", fail)
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    with pytest.raises(OSError, match="cannot start"):
        await server.start()
    assert not path.exists()
    await server.close()


async def test_a_failed_start_survives_a_socket_removed_meanwhile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "api.sock"

    async def fail(self: web.SockSite) -> None:
        path.unlink()
        raise OSError("cannot start")

    monkeypatch.setattr(web.SockSite, "start", fail)
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    with pytest.raises(OSError, match="cannot start"):
        await server.start()


async def test_closing_after_the_socket_was_removed_is_safe(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    path.unlink()
    await server.close()
    assert not path.exists()


async def test_the_http_access_log_is_not_written(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    try:
        assert await call(path, "GET", "/v1/health") == (200, {"status": "ok", "version": "0.1.0"})
    finally:
        await server.close()
    assert [r.name for r in caplog.records if r.name == "aiohttp.access"] == []


async def test_the_request_log_redacts_the_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    path = tmp_path / "api.sock"
    server = Server(
        Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset({"secret"}), ())
    )
    await server.start()
    try:
        assert await call(path, "GET", "/v1/secret-token") == (404, NOT_FOUND)
    finally:
        await server.close()
    assert [r.__dict__["path"] for r in caplog.records if r.getMessage() == "api.request"] == [
        "/v1/[redacted]-token"
    ]


@pytest.mark.parametrize(
    ("method", "url"),
    [("GET", "/v1/metrics/summary"), ("POST", "/v1/health"), ("DELETE", "/v1/health")],
    ids=["registered path without a handler", "wrong method on health", "unlisted method"],
)
async def test_only_health_and_projects_are_served(tmp_path: Path, method: str, url: str) -> None:
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    try:
        assert await call(path, method, url) == (404, NOT_FOUND)
    finally:
        await server.close()


@pytest.mark.parametrize(
    ("answer_with", "status"),
    [
        (lambda: web.json_response({"done": True}), 200),
        (lambda: web.Response(status=204), 204),
    ],
    ids=["json without an error code", "no body"],
)
async def test_a_successful_post_is_audited_as_ok(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer_with: Callable[[], web.Response],
    status: int,
) -> None:
    async def dispatch(self: Server, request: web.Request, raw: bytes, parsed: object) -> Any:
        return answer_with()

    monkeypatch.setattr(Server, "_dispatch", dispatch)
    rows: list[tuple[object, ...]] = []
    path = tmp_path / "api.sock"
    server = Server(
        Api(socket=path), lambda: "ok", lambda *args: rows.append(args), Redactor(frozenset(), ())
    )
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.post("http://localhost/v1/projects/alpha/pause", json={"reason": "r"}) as got,
        ):
            assert got.status == status
        assert rows == [
            (os.getuid(), "POST", "/v1/projects/alpha/pause", {"reason": "r"}, status, "ok")
        ]
    finally:
        await server.close()


async def test_non_socket_path_is_not_replaced(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    path.write_text("keep", encoding="utf-8")
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    with pytest.raises(OSError, match="socket path is not a socket"):
        await server.start()
    assert path.read_text(encoding="utf-8") == "keep"


@dataclass
class DownTracker(FakeTracker):
    """A tracker that does not answer once `down`."""

    down: bool = False

    async def milestones(self, project_key: str) -> list[TrackedMilestone]:
        if self.down:
            raise PeerUnavailable("jira", "timeout")
        return list(await super().milestones(project_key))


async def test_daemon_health_is_degraded_when_the_tracker_is_down(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = DownTracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, extra="[health]\ndegraded_after = 1\n")
    rig.run()
    try:
        await until(lambda: rig.decided(ALPHA) == 1)
        tracker.down = True
        rig.clock.advance(INTERVAL)
        async with asyncio.timeout(3):
            while True:
                status, body = await call(tmp_path / "api.sock", "GET", "/v1/health")
                if body["status"] == "degraded":
                    break
                await asyncio.sleep(0.01)
        assert (status, body) == (200, {"status": "degraded", "version": "0.1.0"})
    finally:
        await rig.stop()


async def test_audit_persists_redacted_body_and_null_for_bad_json(
    tmp_path: Path, minimal_toml: str
) -> None:
    rig = a_rig(tmp_path, minimal_toml, extra='[logs]\nredact_patterns = ["secret"]\n')
    rig.run()
    try:
        await until(lambda: "READY=1" in rig.service.calls)
        async with aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(path=str(tmp_path / "api.sock"))
        ) as client:
            async with client.post(
                "http://localhost/v1/projects/alpha/pause", json={"reason": "secret"}
            ) as response:
                assert response.status == 200
            async with client.post(
                "http://localhost/v1/projects/alpha/pause",
                data="bad",
                headers={"Content-Type": "application/json"},
            ) as response:
                assert response.status == 400
        with sqlite3.connect(rig.state / "orchestrator.db") as conn:
            assert conn.execute(
                "SELECT body_json, status, result FROM audit ORDER BY id"
            ).fetchall() == [
                ('{"reason":"[redacted]"}', 200, "ok"),
                (None, 400, "invalid_body"),
            ]
    finally:
        await rig.stop()


@pytest.mark.parametrize("body", [b"bad", b"x" * 15], ids=["malformed", "oversized"])
async def test_disallowed_peer_with_unreadable_body_is_audited_without_body(
    tmp_path: Path, body: bytes
) -> None:
    rows: list[tuple[object, ...]] = []
    path = tmp_path / "api.sock"
    server = Server(
        Api(socket=path, allowed_uids=(), max_request_size=Size(14)),
        lambda: "ok",
        lambda *args: rows.append(args),
        Redactor(frozenset(), ()),
    )
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.post(
                "http://localhost/v1/projects/alpha/pause",
                data=body,
                headers={"Content-Type": "application/json"},
            ) as response,
        ):
            assert (response.status, await response.json()) == (
                403,
                {"error": "forbidden", "message": "Caller is not allowed", "details": {}},
            )
        assert rows == [(os.getuid(), "POST", "/v1/projects/alpha/pause", None, 403, "forbidden")]
    finally:
        await server.close()


async def test_closing_an_unstarted_server_is_safe(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.close()
    assert not path.exists()


async def test_daemon_closes_store_if_api_start_is_interrupted(
    tmp_path: Path, minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(self: Server) -> None:
        raise RuntimeError("interrupted")

    monkeypatch.setattr(Server, "start", fail)
    rig = a_rig(tmp_path, minimal_toml)
    with pytest.raises(RuntimeError, match="interrupted"):
        await rig.daemon.run()
    with rig.store() as store:
        assert store.decisions(ALPHA) == ()


async def test_daemon_closes_the_socket_if_the_signal_handlers_fail(
    tmp_path: Path, minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(daemon: object) -> None:
        raise RuntimeError("no signal handlers")

    monkeypatch.setattr("orchestrator.daemon.daemon.install_signal_handlers", fail)
    rig = a_rig(tmp_path, minimal_toml, handle_signals=True)
    with pytest.raises(RuntimeError, match="no signal handlers"):
        await rig.daemon.run()
    assert not (tmp_path / "api.sock").exists()
    assert rig.service.calls == ["STOPPING=1"]


async def test_an_action_waiting_when_the_signal_handlers_fail_is_settled_as_stopping(
    tmp_path: Path, minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = a_rig(tmp_path, minimal_toml, handle_signals=True)
    waiting: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def fail(daemon: object) -> None:
        # What an `apply` call that the API accepted just before leaves behind.
        rig.daemon._waiting.add(waiting)
        raise RuntimeError("no signal handlers")

    monkeypatch.setattr("orchestrator.daemon.daemon.install_signal_handlers", fail)
    with pytest.raises(RuntimeError, match="no signal handlers"):
        await rig.daemon.run()
    error = waiting.exception()
    assert isinstance(error, DaemonStopping)
    assert str(error) == "the daemon is stopping"


async def test_health_invalid_body_conforms_to_contract(tmp_path: Path) -> None:
    path = tmp_path / "api.sock"
    server = Server(Api(socket=path), lambda: "ok", lambda *args: None, Redactor(frozenset(), ()))
    await server.start()
    try:
        async with (
            aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(path))) as client,
            client.get(
                "http://localhost/v1/health",
                data="bad",
                headers={"Content-Type": "application/json"},
            ) as response,
        ):
            body = await response.json()
            assert (response.status, body) == (
                400,
                {"error": "invalid_body", "message": "Request body must be JSON", "details": {}},
            )
            assert response_errors("get", "/v1/health", response.status, body) == []
    finally:
        await server.close()


@pytest.mark.parametrize(
    "url",
    ["/v1/metrics/summary", "/v1/metrics/tickets/ALPHA-10", "/v1/metrics/milestones/alpha/M1"],
    ids=["summary", "ticket", "milestone"],
)
async def test_metrics_routes_are_not_found_without_metrics_provider(
    tmp_path: Path, url: str
) -> None:
    path = tmp_path / "api.sock"
    server = Server(
        Api(socket=path),
        lambda: "ok",
        lambda *args: None,
        Redactor(frozenset(), ()),
        actions=Mock(spec=Actions),
    )
    await server.start()
    try:
        assert await call(path, "GET", url) == (404, NOT_FOUND)
    finally:
        await server.close()


def test_peer_uid_preserves_the_full_unsigned_linux_uid_range() -> None:
    request = Mock(spec=web.Request)
    request.get_extra_info.return_value.getsockopt.return_value = struct.pack(
        "3I", 42, 0x80000000, 13
    )

    assert _peer_uid(request) == 2147483648
