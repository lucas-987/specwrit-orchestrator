"""The circuit breaker of one peer, counting failed reconciles rather than failed calls."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.core.ports.runtime import Clock

logger = logging.getLogger(__name__)


class CircuitBreaker:
    """Closed until `failures` consecutive reconciles failed, then open for `cooldown`. The first
    reconcile after the cooldown is a trial: answered, it closes the breaker; failed, it opens it
    again.

    A reconcile fails when one of its calls failed after its retries. A reconcile that sent no
    call says nothing about the peer. Reconciles do not overlap on one breaker. A call made
    outside `reconcile()` is not counted, and is refused while the breaker is open.
    """

    def __init__(self, peer: str, *, failures: int, cooldown: timedelta, clock: Clock) -> None:
        self._peer = peer
        self._failures = failures
        self._cooldown = cooldown
        self._clock = clock
        self._failed_reconciles = 0
        self._opened_at: datetime | None = None
        self._trial = False
        self._called = False
        self._failed = False

    @contextmanager
    def reconcile(self) -> Iterator[None]:
        self._called = False
        self._failed = False
        self._trial = self._cooldown_elapsed()
        try:
            yield
        finally:
            self._settle()
            self._trial = False

    def _cooldown_elapsed(self) -> bool:
        if self._opened_at is None:
            return False
        return self._clock.now() - self._opened_at >= self._cooldown

    def before_call(self) -> None:
        if self._opened_at is not None and not self._trial:
            raise PeerUnavailable(self._peer, "circuit breaker open")

    def call_failed(self) -> None:
        self._called = True
        self._failed = True

    def call_answered(self) -> None:
        self._called = True

    def _settle(self) -> None:
        if not self._called:
            return
        if self._failed:
            self._failed_reconciles += 1
            if self._trial or self._failed_reconciles >= self._failures:
                self._open()
        else:
            if self._trial:
                self._opened_at = None
                logger.info("breaker.closed", extra={"event": "breaker.closed", "peer": self._peer})
            self._failed_reconciles = 0

    def _open(self) -> None:
        self._opened_at = self._clock.now()
        logger.warning(
            "breaker.opened",
            extra={
                "event": "breaker.opened",
                "peer": self._peer,
                "failures": self._failed_reconciles,
                "cooldown_s": self._cooldown.total_seconds(),
            },
        )
