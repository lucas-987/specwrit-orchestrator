import errno
import json
import logging
import os
import socket
import stat
import struct
from collections.abc import Callable
from functools import cache
from importlib import metadata, resources
from typing import Any

import yaml
from aiohttp import web
from openapi_core import OpenAPI
from openapi_core.contrib.aiohttp import AIOHTTPOpenAPIWebRequest
from openapi_core.validation.request.exceptions import RequestBodyValidationError

from orchestrator.api.actions import ActionRefused, Actions
from orchestrator.api.metrics import Metrics
from orchestrator.api.reconciles import request_view
from orchestrator.config.model import Api
from orchestrator.redaction import Redactor

logger = logging.getLogger(__name__)
type Audit = Callable[[int, str, str, object, int, str], None]

# What `_decode` returns for a body that is not JSON.
_NOT_JSON = object()


class ApiStartupError(Exception):
    pass


@cache
def _contract() -> tuple[OpenAPI, dict[str, Any]]:
    """The contract and its parsed text, read once per process: validating it is slow and blocks
    the event loop, and a daemon can be started many times."""
    contract = resources.files("orchestrator.api").joinpath("maintenance-api.yaml")
    return OpenAPI.from_file_path(str(contract)), yaml.safe_load(contract.read_bytes())


def _decode(raw: bytes | None) -> object:
    """The JSON value of a body: None for an absent or empty one, `_NOT_JSON` for one that is
    not JSON."""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return _NOT_JSON


def _peer_uid(request: web.Request) -> int:
    """The uid of the process on the other end of the connection, read from the kernel."""
    peer = request.get_extra_info("socket")
    _, uid, _ = struct.unpack("iII", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return int(uid)


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": code, "message": message, "details": {}}, status=status)


class Server:
    def __init__(
        self,
        config: Api,
        health: Callable[[], str],
        audit: Audit,
        redactor: Redactor,
        projects: Callable[[], list[dict[str, Any]]] = list,
        actions: Actions | None = None,
        metrics: Metrics | None = None,
    ) -> None:
        self._config = config
        self._health = health
        self._audit = audit
        self._redactor = redactor
        self._projects = projects
        self._actions = actions
        self._metrics = metrics
        self._runner: web.AppRunner | None = None
        self._openapi, data = _contract()
        app = web.Application(client_max_size=int(config.max_request_size))
        for path, methods in data["paths"].items():
            for method in methods:
                app.router.add_route(method, path, self._handle)
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self._app = app

    async def start(self) -> None:
        path = self._config.socket
        if path.exists() or path.is_symlink():
            if not stat.S_ISSOCK(path.lstat().st_mode):
                raise OSError(f"socket path is not a socket: {path}")
            with socket.socket(socket.AF_UNIX) as probe:
                result = probe.connect_ex(str(path))
            if result != errno.ECONNREFUSED:
                raise OSError(result or errno.EADDRINUSE, "socket is in use", str(path))
            path.unlink()
        sock = socket.socket(socket.AF_UNIX)
        old_mask = os.umask(0o177)
        try:
            sock.bind(str(path))
        except BaseException:
            sock.close()
            raise
        finally:
            os.umask(old_mask)
        runner = web.AppRunner(self._app, access_log=None)
        self._runner = runner
        try:
            sock.listen()
            await runner.setup()
            await web.SockSite(runner, sock).start()
        except BaseException:
            await runner.cleanup()
            self._runner = None
            sock.close()
            path.unlink(missing_ok=True)
            raise

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._config.socket.unlink(missing_ok=True)

    async def _handle(self, request: web.Request) -> web.Response:
        uid: int | None = None
        body: object = None
        try:
            uid = _peer_uid(request)
            try:
                raw: bytes | None = await request.read()
            except web.HTTPRequestEntityTooLarge:
                raw = None
            parsed = _decode(raw)
            if parsed is not _NOT_JSON:
                body = parsed
            if uid not in self._config.allowed_uids:
                response = _error(403, "forbidden", "Caller is not allowed")
            elif raw is None:
                response = _error(413, "request_too_large", "Request body is too large")
            else:
                response = await self._dispatch(request, raw, parsed)
        except Exception as error:
            logger.error("api.error: %s", self._redactor.redact(str(error)))
            response = _error(500, "500", "Internal server error")
        if request.method != "GET" and uid is not None:
            try:
                self._audit(
                    uid,
                    request.method,
                    request.path,
                    body,
                    response.status,
                    str(json.loads(response.text or "{}").get("error", "ok")),
                )
            except Exception as error:
                logger.error("api.error: %s", self._redactor.redact(str(error)))
                response = _error(500, "500", "Internal server error")
        logger.info(
            "api.request",
            extra={
                "event": "api.request",
                "method": request.method,
                "path": self._redactor.redact(request.path),
                "status": response.status,
                "peer_uid": uid,
            },
        )
        return response

    async def _dispatch(self, request: web.Request, raw: bytes, parsed: object) -> web.Response:
        if (
            request.match_info.route.resource
            and request.match_info.route.resource.canonical == "/{tail}"
        ):
            return _error(404, "not_found", "Path is not known")
        if raw and (request.content_type != "application/json" or parsed is _NOT_JSON):
            return _error(400, "invalid_body", "Request body must be JSON")
        wrapped = AIOHTTPOpenAPIWebRequest(request, body=raw)
        errors = list(self._openapi.iter_request_errors(wrapped))
        if errors:
            code = (
                "invalid_body"
                if any(isinstance(e, RequestBodyValidationError) for e in errors)
                else "invalid_parameter"
            )
            return _error(400, code, "Request is invalid")
        if request.method == "GET" and request.path == "/v1/health":
            return web.json_response(
                {"status": self._health(), "version": metadata.version("orchestrator")}
            )
        if request.method == "GET" and request.path == "/v1/projects":
            return web.json_response({"projects": self._projects()})
        try:
            return await self._act(request, parsed)
        except ActionRefused as refused:
            return _error(refused.status, refused.code, refused.message)

    async def _act(self, request: web.Request, parsed: object) -> web.Response:
        route = request.match_info.route.resource
        template = route.canonical if route else ""
        if (
            request.method == "GET"
            and template == "/v1/metrics/summary"
            and self._metrics is not None
        ):
            result = self._metrics.summary(
                request.query.get("project"), request.query.get("from"), request.query.get("to")
            )
            return web.json_response(self._redactor.redact_value(result))
        if (
            request.method == "GET"
            and template == "/v1/metrics/tickets/{key}"
            and self._metrics is not None
        ):
            result = await self._metrics.ticket(request.match_info["key"])
            return web.json_response(self._redactor.redact_value(result))
        if (
            request.method == "GET"
            and template == "/v1/metrics/milestones/{project}/{milestone}"
            and self._metrics is not None
        ):
            result = await self._metrics.milestone(
                request.match_info["project"], request.match_info["milestone"]
            )
            return web.json_response(self._redactor.redact_value(result))
        if self._actions is None:
            return _error(404, "not_found", "Path is not known")
        body = parsed if isinstance(parsed, dict) else {}
        match request.method, template:
            case "POST", "/v1/projects/{project}/pause":
                project = request.match_info["project"]
                await self._actions.pause(project, body.get("reason"))
                return web.json_response({"project": project, "paused": True})
            case "POST", "/v1/projects/{project}/resume":
                project = request.match_info["project"]
                await self._actions.resume(project)
                return web.json_response({"project": project, "paused": False})
            case "POST", "/v1/sessions/{attempt}/stop":
                attempt = request.match_info["attempt"]
                await self._actions.stop(attempt)
                return web.json_response({"attempt": attempt, "outcome": "cancelled"})
            case "POST", "/v1/tickets/{key}/release":
                ticket = request.match_info["key"]
                await self._actions.release(ticket)
                return web.json_response({"ticket": ticket, "held": False})
            case "POST", "/v1/reconcile":
                # The contract validation has refused any `dry_run` other than "true" or "false".
                queued = self._actions.request_reconcile(
                    body["project"], request.query.get("dry_run") == "true"
                )
                return web.json_response(
                    {"id": queued.id, "status": queued.status.value},
                    status=202,
                    headers={"Location": f"/v1/reconciles/{queued.id}"},
                )
            case "GET", "/v1/reconciles/{id}":
                found = self._actions.reconcile_request(request.match_info["id"])
                return web.json_response(request_view(found, self._redactor.redact))
            case "GET", "/v1/kill-switch":
                return web.json_response({"enabled": self._actions.kill_switch()})
            case "POST", "/v1/kill-switch":
                enabled = body["enabled"]
                await self._actions.set_kill_switch(enabled)
                return web.json_response({"enabled": enabled})
        return _error(404, "not_found", "Path is not known")
