"""A local HTTP server that answers with a script, standing in for the tracker or the code host."""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer


@dataclass(frozen=True)
class Reply:
    status: int = 200
    body: Any = None
    text: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


class Hang:
    """Never answers until the server is stopped."""


@dataclass(frozen=True)
class Received:
    method: str
    path: str
    query: dict[str, str]
    body: Any


class ScriptedPeer:
    """Answers its requests with `script` in order and repeats the last entry once the script
    is used up. `requests` lists what it received.
    """

    def __init__(self, *script: Reply | Hang) -> None:
        self._script = list(script)
        self.requests: list[Received] = []
        self.url = ""
        self._release = asyncio.Event()
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handle)
        self._server = TestServer(app)

    async def start(self) -> None:
        await self._server.start_server()
        self.url = str(self._server.make_url("")).rstrip("/")

    async def stop(self) -> None:
        self._release.set()
        await self._server.close()

    async def _handle(self, request: web.Request) -> web.StreamResponse:
        raw = await request.read()
        self.requests.append(
            Received(request.method, request.path, dict(request.query), json.loads(raw or "null"))
        )
        entry = self._script.pop(0) if len(self._script) > 1 else self._script[0]
        if isinstance(entry, Hang):
            await self._release.wait()
            return web.Response(status=500)
        if entry.text is not None:
            return web.Response(status=entry.status, text=entry.text, headers=entry.headers)
        if entry.body is None:
            return web.Response(status=entry.status, headers=entry.headers)
        return web.json_response(entry.body, status=entry.status, headers=entry.headers)
