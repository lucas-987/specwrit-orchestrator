import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any

import aiohttp
import pytest

from orchestrator.adapters.http.breaker import CircuitBreaker
from orchestrator.adapters.http.client import Answer, PeerClient
from orchestrator.adapters.http.errors import PeerUnavailable
from support.fakes.misc import FakeClock
from support.scripted_peer import Hang, Received, Reply, ScriptedPeer

COOLDOWN = timedelta(minutes=5)

Serve = Callable[..., Awaitable[ScriptedPeer]]


@pytest.fixture
async def serve() -> AsyncIterator[Serve]:
    started: list[ScriptedPeer] = []

    async def start(*script: Reply | Hang) -> ScriptedPeer:
        peer = ScriptedPeer(*script)
        await peer.start()
        started.append(peer)
        return peer

    yield start
    for peer in started:
        await peer.stop()


@pytest.fixture
async def session() -> AsyncIterator[aiohttp.ClientSession]:
    async with aiohttp.ClientSession() as opened:
        yield opened


@dataclass
class Harness:
    client: PeerClient
    clock: FakeClock
    sleeps: list[float] = field(default_factory=list)


@pytest.fixture
def harness(session: aiohttp.ClientSession) -> Callable[..., Harness]:
    def build(
        peer: ScriptedPeer,
        *,
        retries: int = 2,
        timeout: float = 5.0,
        failures: int = 5,
        jitter: float = 0.0,
    ) -> Harness:
        clock = FakeClock()
        sleeps: list[float] = []

        async def sleep(seconds: float) -> None:
            sleeps.append(seconds)

        client = PeerClient(
            "tracker",
            session=session,
            base_url=peer.url,
            timeout=timeout,
            retries=retries,
            breaker=CircuitBreaker("tracker", failures=failures, cooldown=COOLDOWN, clock=clock),
            clock=clock,
            sleep=sleep,
            jitter=lambda: jitter,
        )
        return Harness(client, clock, sleeps)

    return build


Build = Callable[..., Harness]


def peer_unavailable(raised: pytest.ExceptionInfo[PeerUnavailable]) -> tuple[str, str, int | None]:
    return (raised.value.peer, raised.value.reason, raised.value.status)


async def test_a_read_answered_429_with_retry_after_in_seconds_is_retried_after_that_long(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(429, headers={"Retry-After": "2"}), Reply(200, body={"ok": True}))
    h = harness(peer)

    answer = await h.client.read("/issues")

    assert (answer, h.sleeps, len(peer.requests)) == (Answer(200, {"ok": True}), [2.0], 2)


async def test_a_read_answered_429_with_retry_after_as_an_http_date_waits_until_that_date(
    serve: Serve, harness: Build
) -> None:
    now = datetime(2026, 11, 2, 8, 30, tzinfo=UTC)
    date = format_datetime(now + timedelta(seconds=3), usegmt=True)
    peer = await serve(Reply(429, headers={"Retry-After": date}), Reply(200, body={}))
    h = harness(peer)
    h.clock.set(now)

    await h.client.read("/issues")

    assert h.sleeps == [3.0]


async def test_a_read_answered_503_with_retry_after_waits_that_long(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(503, headers={"Retry-After": "4"}), Reply(200, body={}))
    h = harness(peer)

    await h.client.read("/issues")

    assert h.sleeps == [4.0]


async def test_a_read_answered_429_without_retry_after_waits_the_backoff(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(429), Reply(200, body={}))
    h = harness(peer)

    await h.client.read("/issues")

    assert h.sleeps == [0.5]


async def test_a_retry_after_that_is_not_valid_is_replaced_by_the_backoff(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(429, headers={"Retry-After": "soon"}), Reply(200, body={}))
    h = harness(peer)

    await h.client.read("/issues")

    assert h.sleeps == [0.5]


async def test_a_read_answered_429_with_retry_after_is_retried_at_most_retries_times(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(429, headers={"Retry-After": "2"}))
    h = harness(peer, retries=2)

    with pytest.raises(PeerUnavailable) as raised:
        await h.client.read("/issues")

    assert (peer_unavailable(raised), h.sleeps, len(peer.requests)) == (
        ("tracker", "HTTP 429", 429),
        [2.0, 2.0],
        3,
    )


@pytest.mark.parametrize("status", [500, 502, 503])
async def test_a_read_answered_5xx_is_retried_with_growing_delays_then_reported(
    serve: Serve, harness: Build, status: int
) -> None:
    peer = await serve(Reply(status))
    h = harness(peer)

    with pytest.raises(PeerUnavailable) as raised:
        await h.client.read("/issues")

    assert (peer_unavailable(raised), h.sleeps, len(peer.requests)) == (
        ("tracker", f"HTTP {status}", status),
        [0.5, 1.0],
        3,
    )


async def test_the_jitter_draw_lengthens_each_backoff(serve: Serve, harness: Build) -> None:
    peer = await serve(Reply(503))
    h = harness(peer, jitter=1.0)

    with pytest.raises(PeerUnavailable):
        await h.client.read("/issues")

    assert h.sleeps == [0.75, 1.5]


async def test_a_read_that_fails_then_succeeds_returns_the_answer(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(503), Reply(200, body={"issues": []}))
    h = harness(peer)

    assert await h.client.read("/issues") == Answer(200, {"issues": []})


@pytest.mark.parametrize(
    ("headers", "more"),
    [
        ({}, False),
        ({"Link": '<https://peer.example/issues?page=1>; rel="prev"'}, False),
        ({"Link": '<https://peer.example/issues?page=1>; rel="prev", <?page=3>; rel="next"'}, True),
    ],
    ids=["no-link", "no-next", "next"],
)
async def test_an_answer_tells_whether_the_peer_announced_a_next_page(
    serve: Serve, harness: Build, headers: dict[str, str], more: bool
) -> None:
    peer = await serve(Reply(200, body={"issues": []}, headers=headers))
    h = harness(peer)

    assert await h.client.read("/issues") == Answer(200, {"issues": []}, more)


async def test_retries_zero_sends_a_single_call(serve: Serve, harness: Build) -> None:
    peer = await serve(Reply(503))
    h = harness(peer, retries=0)

    with pytest.raises(PeerUnavailable):
        await h.client.read("/issues")

    assert (h.sleeps, len(peer.requests)) == ([], 1)


@pytest.mark.parametrize("status", [400, 403, 404])
async def test_a_4xx_other_than_401_is_not_retried_and_reaches_the_caller_as_an_answer(
    serve: Serve, harness: Build, status: int
) -> None:
    peer = await serve(Reply(status, body={"errorMessages": ["no"]}))
    h = harness(peer)

    answer = await h.client.read("/issues/X-1")

    assert (answer, h.sleeps, len(peer.requests)) == (
        Answer(status, {"errorMessages": ["no"]}),
        [],
        1,
    )


async def test_a_409_on_a_write_reaches_the_caller_as_an_answer(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(409, body={"conflict": True}))
    h = harness(peer)

    answer = await h.client.write("/issues/X-1/transitions", body={"id": "31"})

    assert (answer, len(peer.requests)) == (Answer(409, {"conflict": True}), 1)


@pytest.mark.parametrize("method", ["read", "write"])
async def test_a_401_is_reported_as_the_peer_not_answering_without_a_retry(
    serve: Serve, harness: Build, method: str
) -> None:
    peer = await serve(Reply(401, body={"message": "bad credentials"}))
    h = harness(peer)

    with pytest.raises(PeerUnavailable) as raised:
        await getattr(h.client, method)("/issues")

    assert (peer_unavailable(raised), h.sleeps, len(peer.requests)) == (
        ("tracker", "credentials refused (HTTP 401)", 401),
        [],
        1,
    )


async def test_a_read_that_times_out_is_retried_then_reported(serve: Serve, harness: Build) -> None:
    peer = await serve(Hang())
    h = harness(peer, timeout=0.05)

    with pytest.raises(PeerUnavailable) as raised:
        await h.client.read("/issues")

    assert (peer_unavailable(raised), h.sleeps, len(peer.requests)) == (
        ("tracker", "timeout", None),
        [0.5, 1.0],
        3,
    )


async def test_a_read_whose_connection_is_refused_is_retried_then_reported(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(200))
    await peer.stop()
    h = harness(peer)

    with pytest.raises(PeerUnavailable) as raised:
        await h.client.read("/issues")

    assert (peer_unavailable(raised), h.sleeps) == (("tracker", "network error", None), [0.5, 1.0])


async def test_a_write_whose_connection_is_refused_is_sent_once_then_reported(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(200))
    await peer.stop()
    h = harness(peer)

    with pytest.raises(PeerUnavailable) as raised:
        await h.client.write("/issues/X-1/transitions", body={"id": "31"})

    assert (peer_unavailable(raised), h.sleeps) == (("tracker", "network error", None), [])


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (Reply(503), ("HTTP 503", 503)),
        (Reply(429, headers={"Retry-After": "1"}), ("HTTP 429", 429)),
        (Hang(), ("timeout", None)),
    ],
    ids=["503", "429", "timeout"],
)
async def test_a_write_that_fails_is_sent_exactly_once(
    serve: Serve, harness: Build, reply: Reply | Hang, expected: tuple[str, int | None]
) -> None:
    peer = await serve(reply)
    h = harness(peer, timeout=0.05)

    with pytest.raises(PeerUnavailable) as raised:
        await h.client.write("/issues/X-1/transitions", body={"id": "31"})

    assert (peer_unavailable(raised), h.sleeps, len(peer.requests)) == (
        ("tracker", *expected),
        [],
        1,
    )


async def test_a_read_sends_its_method_path_query_and_json_body(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(200, body={}))
    h = harness(peer)

    await h.client.read("/search", params={"jql": "project = X"}, body={"max": 50}, method="POST")

    assert peer.requests == [Received("POST", "/search", {"jql": "project = X"}, {"max": 50})]


async def test_a_write_sends_its_method_path_and_json_body(serve: Serve, harness: Build) -> None:
    peer = await serve(Reply(204))
    h = harness(peer)

    await h.client.write("/issues/X-1/comment", body={"body": "done"})

    assert peer.requests == [Received("POST", "/issues/X-1/comment", {}, {"body": "done"})]


async def test_a_write_can_use_another_method(serve: Serve, harness: Build) -> None:
    peer = await serve(Reply(204))
    h = harness(peer)

    await h.client.write("/issues/X-1", body={"fields": {}}, method="PUT")

    assert peer.requests == [Received("PUT", "/issues/X-1", {}, {"fields": {}})]


@pytest.mark.parametrize(
    "reply",
    [Reply(200), Reply(200, text="<html>not json</html>")],
    ids=["empty", "not-json"],
)
async def test_an_answer_without_a_json_document_has_no_body(
    serve: Serve, harness: Build, reply: Reply
) -> None:
    peer = await serve(reply)
    h = harness(peer)

    assert await h.client.read("/issues") == Answer(200, None)


async def test_a_503_then_a_200_is_one_failed_call_logged_and_one_answer(
    serve: Serve, harness: Build, caplog: pytest.LogCaptureFixture
) -> None:
    peer = await serve(Reply(503), Reply(200, body={}))
    h = harness(peer)

    await h.client.read("/issues")

    assert _failed_calls(caplog) == [("tracker", 1, 503, "HTTP 503")]


def _failed_calls(caplog: pytest.LogCaptureFixture) -> list[tuple[Any, ...]]:
    return [
        (r.peer, r.attempt, r.status, r.reason)  # type: ignore[attr-defined]
        for r in caplog.records
        if r.getMessage() == "adapter.call_failed"
    ]


async def test_every_failed_attempt_is_logged_as_a_warning_with_peer_attempt_and_status(
    serve: Serve, harness: Build, caplog: pytest.LogCaptureFixture
) -> None:
    peer = await serve(Reply(503))
    h = harness(peer)

    with pytest.raises(PeerUnavailable):
        await h.client.read("/issues")

    assert [(r.levelname, r.event) for r in caplog.records] == [  # type: ignore[attr-defined]
        ("WARNING", "adapter.call_failed")
    ] * 3
    assert _failed_calls(caplog) == [
        ("tracker", 1, 503, "HTTP 503"),
        ("tracker", 2, 503, "HTTP 503"),
        ("tracker", 3, 503, "HTTP 503"),
    ]


async def test_a_timeout_is_logged_without_a_status(
    serve: Serve, harness: Build, caplog: pytest.LogCaptureFixture
) -> None:
    peer = await serve(Hang())
    h = harness(peer, timeout=0.05, retries=0)

    with pytest.raises(PeerUnavailable):
        await h.client.read("/issues")

    assert _failed_calls(caplog) == [("tracker", 1, None, "timeout")]


async def test_a_refused_connection_is_logged_without_a_status(
    serve: Serve, harness: Build, caplog: pytest.LogCaptureFixture
) -> None:
    peer = await serve(Reply(200))
    await peer.stop()
    h = harness(peer, retries=0)

    with pytest.raises(PeerUnavailable):
        await h.client.read("/issues")

    assert _failed_calls(caplog) == [("tracker", 1, None, "network error")]


async def test_a_401_is_logged_as_a_failed_call(
    serve: Serve, harness: Build, caplog: pytest.LogCaptureFixture
) -> None:
    peer = await serve(Reply(401))
    h = harness(peer)

    with pytest.raises(PeerUnavailable):
        await h.client.write("/issues", body={})

    assert _failed_calls(caplog) == [("tracker", 1, 401, "credentials refused (HTTP 401)")]


async def test_a_4xx_answer_is_not_logged_as_a_failed_call(
    serve: Serve, harness: Build, caplog: pytest.LogCaptureFixture
) -> None:
    peer = await serve(Reply(404))
    h = harness(peer)

    await h.client.read("/issues/X-1")

    assert _failed_calls(caplog) == []


async def reconcile_read(h: Harness, path: str = "/issues") -> Answer:
    with h.client.reconcile():
        return await h.client.read(path)


async def failed_reconcile(h: Harness) -> None:
    with pytest.raises(PeerUnavailable), h.client.reconcile():
        await h.client.read("/issues")


async def test_no_call_is_sent_while_the_breaker_is_open_and_a_success_after_the_cooldown_closes_it(
    serve: Serve, harness: Build, caplog: pytest.LogCaptureFixture
) -> None:
    peer = await serve(Reply(503), Reply(503), Reply(200, body={"back": True}))
    h = harness(peer, retries=0, failures=2)
    caplog.set_level(logging.INFO)

    await failed_reconcile(h)
    await failed_reconcile(h)
    with pytest.raises(PeerUnavailable) as refused, h.client.reconcile():
        await h.client.read("/issues")
    sent_while_open = len(peer.requests)
    h.clock.advance(COOLDOWN)
    trial = await reconcile_read(h)

    assert (
        peer_unavailable(refused),
        sent_while_open,
        trial,
        len(peer.requests),
        [r.getMessage() for r in caplog.records if r.getMessage().startswith("breaker.")],
    ) == (
        ("tracker", "circuit breaker open", None),
        2,
        Answer(200, {"back": True}),
        3,
        ["breaker.opened", "breaker.closed"],
    )


async def test_a_reconcile_whose_call_failed_after_its_retries_counts_once_for_the_breaker(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(503), Reply(503), Reply(200, body={}))
    h = harness(peer, retries=1, failures=2)

    await failed_reconcile(h)
    answer = await reconcile_read(h)

    assert answer == Answer(200, {})


async def test_a_call_that_succeeds_after_a_retry_does_not_count_as_failed(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(503), Reply(200, body={}))
    h = harness(peer, retries=1, failures=1)

    await reconcile_read(h)

    assert await reconcile_read(h) == Answer(200, {})


@pytest.mark.parametrize("method", ["read", "write"])
async def test_a_401_counts_as_a_failed_reconcile_for_the_breaker(
    serve: Serve, harness: Build, method: str
) -> None:
    peer = await serve(Reply(401))
    h = harness(peer, failures=1)
    with pytest.raises(PeerUnavailable), h.client.reconcile():
        await getattr(h.client, method)("/issues")

    with pytest.raises(PeerUnavailable) as raised, h.client.reconcile():
        await h.client.read("/issues")

    assert (peer_unavailable(raised), len(peer.requests)) == (
        ("tracker", "circuit breaker open", None),
        1,
    )


@pytest.mark.parametrize("status", [400, 403, 404, 409])
async def test_a_4xx_answer_does_not_count_as_a_failure_for_the_breaker(
    serve: Serve, harness: Build, status: int
) -> None:
    peer = await serve(Reply(status))
    h = harness(peer, failures=1)
    await reconcile_read(h)

    assert await reconcile_read(h) == Answer(status, None)


async def test_a_write_that_fails_counts_as_a_failed_reconcile_for_the_breaker(
    serve: Serve, harness: Build
) -> None:
    peer = await serve(Reply(503))
    h = harness(peer, failures=1)
    with pytest.raises(PeerUnavailable), h.client.reconcile():
        await h.client.write("/issues/X-1/transitions", body={})

    with pytest.raises(PeerUnavailable) as raised, h.client.reconcile():
        await h.client.read("/issues")

    assert (peer_unavailable(raised), len(peer.requests)) == (
        ("tracker", "circuit breaker open", None),
        1,
    )


async def test_a_call_refused_by_the_open_breaker_is_not_logged_as_a_failed_call(
    serve: Serve, harness: Build, caplog: pytest.LogCaptureFixture
) -> None:
    peer = await serve(Reply(503))
    h = harness(peer, retries=0, failures=1)
    await failed_reconcile(h)
    caplog.clear()

    with pytest.raises(PeerUnavailable), h.client.reconcile():
        await h.client.write("/issues", body={})

    assert _failed_calls(caplog) == []
