"""A local server that replays recorded Jira exchanges: each request is answered by the first
exchange with the same method, path, query and body."""

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import web
from aiohttp.test_utils import TestServer

FIXTURES = Path(__file__).parent.parent / "fixtures" / "jira"


@dataclass
class Exchange:
    """`times` bounds how often the exchange answers; None means every time. With `hang`, the
    request is held until the replay stops and never answered; with `drop`, the connection is
    closed without an answer."""

    path: str
    status: int = 200
    body: Any = None
    method: str = "GET"
    query: dict[str, str] = field(default_factory=dict)
    request_body: Any = None
    times: int | None = None
    hang: bool = False
    drop: bool = False
    link: str | None = None

    @staticmethod
    def recorded(name: str, folder: Path = FIXTURES) -> "Exchange":
        document = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
        request = document["request"]
        return Exchange(
            path=request["path"],
            method=request["method"],
            query=request["query"],
            request_body=request["body"],
            status=document["response"]["status"],
            body=document["response"]["body"],
            link=document["response"].get("headers", {}).get("link"),
        )

    def matches(self, method: str, path: str, query: dict[str, str], body: Any) -> bool:
        return (self.method, self.path, self.query, self.request_body) == (
            method,
            path,
            query,
            body,
        ) and self.times != 0


@dataclass(frozen=True)
class Seen:
    method: str
    path: str
    query: dict[str, str]
    body: Any
    authorization: str | None
    headers: dict[str, str | None] = field(default_factory=dict)


class JiraReplay:
    """Answers 501 to a request no exchange matches. `requests` lists what it received, with the
    path as sent (percent-encoding kept). `watch` names the other headers recorded in
    `Seen.headers` (None when a request lacks one)."""

    def __init__(self, *exchanges: Exchange, watch: tuple[str, ...] = ()) -> None:
        self._exchanges = list(exchanges)
        self._watch = watch
        self.requests: list[Seen] = []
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
        path = request.rel_url.raw_path
        query = dict(request.query)
        body = json.loads(raw or "null")
        self.requests.append(
            Seen(
                request.method,
                path,
                query,
                body,
                request.headers.get("Authorization"),
                {name: request.headers.get(name) for name in self._watch},
            )
        )
        for exchange in self._exchanges:
            if exchange.matches(request.method, path, query, body):
                if exchange.times is not None:
                    exchange.times -= 1
                if exchange.drop:
                    assert request.transport is not None
                    request.transport.close()
                    return web.Response(status=500)
                if exchange.hang:
                    await self._release.wait()
                    return web.Response(status=500)
                headers = {} if exchange.link is None else {"Link": exchange.link}
                return web.json_response(exchange.body, status=exchange.status, headers=headers)
        return web.Response(status=501, text=f"no exchange for {request.method} {path}")
