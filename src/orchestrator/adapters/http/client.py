"""A JSON client for one peer: a timeout on every call, reads retried, writes sent once, and the
peer's circuit breaker."""

import asyncio
import json
import logging
import random
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass

import aiohttp
from pydantic import JsonValue

from orchestrator.adapters.http.breaker import CircuitBreaker
from orchestrator.adapters.http.delays import backoff_delay, retry_after_delay
from orchestrator.adapters.http.errors import NETWORK_ERROR, TIMEOUT, PeerUnavailable
from orchestrator.core.ports.runtime import Clock

logger = logging.getLogger(__name__)

BACKOFF_BASE_SECONDS = 0.5
UNAUTHORIZED = 401
TOO_MANY_REQUESTS = 429
SERVER_ERROR = 500


@dataclass(frozen=True)
class Answer:
    """An HTTP answer the caller handles: its status and its JSON document, `None` when the body
    is empty or not JSON. `more` tells that the peer announced a further page of a listing."""

    status: int
    body: JsonValue
    more: bool = False


@dataclass(frozen=True)
class _Failure:
    reason: str
    status: int | None = None
    retry_after: str | None = None


class PeerClient:
    """Calls one peer under `breaker`. Calls are made inside `reconcile()`, which is the unit the
    breaker counts.

    A read is sent up to `retries` more times after a 429, a 5xx, a timeout or a network error,
    waiting a `Retry-After` when the peer sends one and an exponential backoff with jitter
    otherwise. A write is sent once. Both raise `PeerUnavailable` when the peer did not answer:
    after the retries, on a 401, or at once when the breaker is open. Any other status is
    returned as an `Answer`.
    """

    def __init__(
        self,
        peer: str,
        *,
        session: aiohttp.ClientSession,
        base_url: str,
        timeout: float,
        retries: int,
        breaker: CircuitBreaker,
        clock: Clock,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        self._peer = peer
        self._session = session
        self._base_url = base_url
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._retries = retries
        self._breaker = breaker
        self._clock = clock
        self._sleep = sleep
        self._jitter = jitter

    def reconcile(self) -> AbstractContextManager[None]:
        return self._breaker.reconcile()

    async def read(
        self,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        body: JsonValue = None,
        method: str = "GET",
    ) -> Answer:
        return await self._call(method, path, params, body, self._retries)

    async def write(self, path: str, *, body: JsonValue = None, method: str = "POST") -> Answer:
        return await self._call(method, path, None, body, 0)

    async def _call(
        self,
        method: str,
        path: str,
        params: Mapping[str, str] | None,
        body: JsonValue,
        retries: int,
    ) -> Answer:
        self._breaker.before_call()
        attempt = 0
        while True:
            attempt += 1
            outcome = await self._attempt(method, path, params, body)
            if isinstance(outcome, Answer):
                self._breaker.call_answered()
                return outcome
            failure = outcome
            self._log_failed(attempt, failure)
            if failure.status == UNAUTHORIZED or attempt > retries:
                self._breaker.call_failed()
                raise PeerUnavailable(self._peer, failure.reason, failure.status)
            await self._sleep(self._delay(attempt, failure))

    async def _attempt(
        self, method: str, path: str, params: Mapping[str, str] | None, body: JsonValue
    ) -> Answer | _Failure:
        try:
            async with self._session.request(
                method, self._base_url + path, params=params, json=body, timeout=self._timeout
            ) as response:
                raw = await response.read()
                status = response.status
                retry_after = response.headers.get("Retry-After")
                more = "next" in response.links
        except TimeoutError:
            return _Failure(TIMEOUT)
        except aiohttp.ClientError:
            return _Failure(NETWORK_ERROR)
        if status == UNAUTHORIZED:
            return _Failure("credentials refused (HTTP 401)", status)
        if status == TOO_MANY_REQUESTS or status >= SERVER_ERROR:
            return _Failure(f"HTTP {status}", status, retry_after)
        return Answer(status, _document(raw), more)

    def _delay(self, attempt: int, failure: _Failure) -> float:
        asked = retry_after_delay(failure.retry_after, self._clock.now())
        if asked is not None:
            return asked
        return backoff_delay(attempt, base=BACKOFF_BASE_SECONDS, jitter=self._jitter())

    def _log_failed(self, attempt: int, failure: _Failure) -> None:
        logger.warning(
            "adapter.call_failed",
            extra={
                "event": "adapter.call_failed",
                "peer": self._peer,
                "attempt": attempt,
                "status": failure.status,
                "reason": failure.reason,
            },
        )


def _document(raw: bytes) -> JsonValue:
    try:
        document: JsonValue = json.loads(raw)
    except ValueError:
        return None
    return document
