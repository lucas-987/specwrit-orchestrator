from collections.abc import AsyncIterator
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from openapi_core.contrib.aiohttp import AIOHTTPOpenAPIWebRequest, AIOHTTPOpenAPIWebResponse
from openapi_core.validation.request.exceptions import InvalidRequestBody
from openapi_core.validation.response.exceptions import InvalidData

from support.maintenance_api import load_api

Seen = dict[str, list[type[Exception]]]

RECONCILE_ID = "0b6f4c1e-8a52-4d0e-9f3a-2c7d5e1a9b34"

NOT_RUN: list[type[Exception]] = [RuntimeError]


@pytest.fixture
def seen() -> Seen:
    return {"request": NOT_RUN, "response": NOT_RUN}


@pytest.fixture
async def client(seen: Seen) -> AsyncIterator[TestClient[web.Request, web.Application]]:
    api = load_api()

    async def pause(request: web.Request) -> web.Response:
        wrapped = AIOHTTPOpenAPIWebRequest(request, body=await request.read())
        seen["request"] = [type(error) for error in api.iter_request_errors(wrapped)]
        response = web.json_response({"project": request.match_info["project"], "paused": True})
        seen["response"] = [
            type(error)
            for error in api.iter_response_errors(wrapped, AIOHTTPOpenAPIWebResponse(response))
        ]
        return response

    async def reconcile(request: web.Request) -> web.Response:
        wrapped = AIOHTTPOpenAPIWebRequest(request, body=await request.read())
        seen["request"] = [type(error) for error in api.iter_request_errors(wrapped)]
        reply = web.json_response(
            {"id": RECONCILE_ID, "status": "queued"},
            status=202,
            headers={"Location": f"/v1/reconciles/{RECONCILE_ID}"},
        )
        seen["response"] = [
            type(error)
            for error in api.iter_response_errors(wrapped, AIOHTTPOpenAPIWebResponse(reply))
        ]
        return reply

    async def pause_without_state(request: web.Request) -> web.Response:
        wrapped = AIOHTTPOpenAPIWebRequest(request, body=await request.read())
        response = web.json_response({"project": request.match_info["project"]})
        seen["response"] = [
            type(error)
            for error in api.iter_response_errors(wrapped, AIOHTTPOpenAPIWebResponse(response))
        ]
        return response

    app = web.Application()
    app.router.add_post("/v1/projects/{project}/pause", pause)
    app.router.add_post("/v1/projects/{project}/resume", pause_without_state)
    app.router.add_post("/v1/reconcile", reconcile)
    async with TestClient(TestServer(app)) as test_client:
        yield test_client


async def test_a_request_and_a_response_of_pause_validate_through_the_aiohttp_wrappers(
    client: TestClient[web.Request, web.Application], seen: Seen
) -> None:
    reply = await client.post("/v1/projects/alpha/pause", json={"reason": "maintenance"})

    assert (reply.status, await reply.json()) == (200, {"project": "alpha", "paused": True})
    assert seen == {"request": [], "response": []}


async def test_a_request_with_an_unknown_field_is_refused_through_the_aiohttp_wrapper(
    client: TestClient[web.Request, web.Application], seen: Seen
) -> None:
    body: dict[str, Any] = {"reason": "maintenance", "until": "tomorrow"}

    await client.post("/v1/projects/alpha/pause", json=body)

    assert seen["request"] == [InvalidRequestBody]


async def test_a_reconcile_request_and_its_accepted_response_validate_through_the_aiohttp_wrappers(
    client: TestClient[web.Request, web.Application], seen: Seen
) -> None:
    reply = await client.post("/v1/reconcile?dry_run=true", json={"project": "alpha"})

    assert (reply.status, reply.headers["Location"], await reply.json()) == (
        202,
        f"/v1/reconciles/{RECONCILE_ID}",
        {"id": RECONCILE_ID, "status": "queued"},
    )
    assert seen == {"request": [], "response": []}


async def test_a_response_that_breaks_the_contract_is_refused_through_the_aiohttp_wrapper(
    client: TestClient[web.Request, web.Application], seen: Seen
) -> None:
    await client.post("/v1/projects/alpha/resume")

    assert seen["response"] == [InvalidData]
