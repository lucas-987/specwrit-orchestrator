import logging
from datetime import timedelta
from typing import Any

import pytest

from orchestrator.adapters.http.breaker import CircuitBreaker
from orchestrator.adapters.http.errors import PeerUnavailable
from support.fakes.misc import FakeClock

COOLDOWN = timedelta(minutes=5)


def breaker(clock: FakeClock, *, peer: str = "tracker", failures: int = 3) -> CircuitBreaker:
    return CircuitBreaker(peer, failures=failures, cooldown=COOLDOWN, clock=clock)


def failed_reconcile(b: CircuitBreaker) -> None:
    with b.reconcile():
        b.before_call()
        b.call_failed()


def answered_reconcile(b: CircuitBreaker) -> None:
    with b.reconcile():
        b.before_call()
        b.call_answered()


def refuses(b: CircuitBreaker) -> bool:
    with b.reconcile():
        try:
            b.before_call()
        except PeerUnavailable:
            return True
    return False


def open_it(b: CircuitBreaker, failures: int = 3) -> None:
    for _ in range(failures):
        failed_reconcile(b)


def test_the_breaker_stays_closed_below_the_failed_reconciles_it_tolerates() -> None:
    b = breaker(FakeClock())

    open_it(b, failures=2)

    assert not refuses(b)


def test_the_breaker_opens_at_the_failed_reconcile_that_reaches_the_threshold() -> None:
    b = breaker(FakeClock())

    open_it(b, failures=3)

    assert refuses(b)


def test_a_threshold_of_one_opens_on_the_first_failed_reconcile() -> None:
    b = breaker(FakeClock(), failures=1)

    failed_reconcile(b)

    assert refuses(b)


def test_a_refusal_says_the_peer_did_not_answer_because_the_breaker_is_open() -> None:
    b = breaker(FakeClock(), peer="codehost")
    open_it(b)

    with pytest.raises(PeerUnavailable) as raised, b.reconcile():
        b.before_call()

    assert (raised.value.peer, raised.value.reason, raised.value.status) == (
        "codehost",
        "circuit breaker open",
        None,
    )


def test_an_answered_reconcile_resets_the_count_of_failed_ones() -> None:
    b = breaker(FakeClock())
    open_it(b, failures=2)
    answered_reconcile(b)

    open_it(b, failures=2)

    assert not refuses(b)


def test_several_failed_calls_of_one_reconcile_count_once() -> None:
    b = breaker(FakeClock(), failures=2)

    with b.reconcile():
        for _ in range(3):
            b.before_call()
            b.call_failed()

    assert not refuses(b)


def test_a_reconcile_with_a_failed_call_counts_failed_even_when_a_later_call_is_answered() -> None:
    b = breaker(FakeClock(), failures=1)

    with b.reconcile():
        b.before_call()
        b.call_failed()
        b.before_call()
        b.call_answered()

    assert refuses(b)


def test_a_reconcile_that_leaves_through_an_exception_after_a_failed_call_counts() -> None:
    b = breaker(FakeClock(), failures=1)

    with pytest.raises(RuntimeError), b.reconcile():
        b.call_failed()
        raise RuntimeError

    assert refuses(b)


def test_a_reconcile_that_does_not_call_the_peer_neither_resets_nor_adds_to_the_count() -> None:
    b = breaker(FakeClock(), failures=2)
    failed_reconcile(b)
    with b.reconcile():
        pass

    failed_reconcile(b)

    assert refuses(b)


def test_the_breaker_refuses_calls_until_the_cooldown_has_elapsed() -> None:
    clock = FakeClock()
    b = breaker(clock)
    open_it(b)

    clock.advance(COOLDOWN - timedelta(seconds=1))

    assert refuses(b)


def test_one_reconcile_may_call_again_once_the_cooldown_has_elapsed() -> None:
    clock = FakeClock()
    b = breaker(clock)
    open_it(b)

    clock.advance(COOLDOWN)

    assert not refuses(b)


def test_refused_calls_do_not_restart_the_cooldown() -> None:
    clock = FakeClock()
    b = breaker(clock)
    open_it(b)
    clock.advance(COOLDOWN - timedelta(seconds=1))
    refuses(b)

    clock.advance(timedelta(seconds=1))

    assert not refuses(b)


def test_an_answered_reconcile_after_the_cooldown_closes_the_breaker() -> None:
    clock = FakeClock()
    b = breaker(clock)
    open_it(b)
    clock.advance(COOLDOWN)
    answered_reconcile(b)

    open_it(b, failures=2)

    assert not refuses(b)


def test_a_failed_reconcile_after_the_cooldown_opens_the_breaker_again_at_once() -> None:
    clock = FakeClock()
    b = breaker(clock)
    open_it(b)
    clock.advance(COOLDOWN)
    failed_reconcile(b)

    assert refuses(b)


def test_a_call_outside_a_reconcile_is_refused_while_the_breaker_is_open_after_a_failed_trial() -> (
    None
):
    clock = FakeClock()
    b = breaker(clock)
    open_it(b)
    clock.advance(COOLDOWN)
    failed_reconcile(b)

    with pytest.raises(PeerUnavailable) as raised:
        b.before_call()

    assert (raised.value.peer, raised.value.reason) == ("tracker", "circuit breaker open")


def test_the_cooldown_restarts_when_the_breaker_opens_again() -> None:
    clock = FakeClock()
    b = breaker(clock)
    open_it(b)
    clock.advance(COOLDOWN)
    failed_reconcile(b)

    clock.advance(COOLDOWN - timedelta(seconds=1))

    assert refuses(b)


def test_a_reconcile_that_sends_no_call_after_the_cooldown_does_not_close_the_breaker() -> None:
    clock = FakeClock()
    b = breaker(clock)
    open_it(b)
    clock.advance(COOLDOWN)
    with b.reconcile():
        pass

    failed_reconcile(b)

    assert refuses(b)


def test_the_failures_of_one_peer_do_not_open_the_breaker_of_another() -> None:
    clock = FakeClock()
    tracker = breaker(clock, peer="tracker")
    codehost = breaker(clock, peer="codehost")

    open_it(tracker)

    assert (refuses(tracker), refuses(codehost)) == (True, False)


@pytest.fixture(autouse=True)
def _capture_info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)


def logged(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    keys = ("event", "peer", "failures", "cooldown_s")
    return [
        {"level": r.levelname} | {k: vars(r)[k] for k in keys if k in vars(r)}
        for r in caplog.records
    ]


def test_opening_is_logged_as_a_warning_with_the_peer_the_failures_and_the_cooldown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    b = breaker(FakeClock(), peer="codehost")

    open_it(b)

    assert logged(caplog) == [
        {
            "level": "WARNING",
            "event": "breaker.opened",
            "peer": "codehost",
            "failures": 3,
            "cooldown_s": 300.0,
        }
    ]


def test_opening_again_after_a_failed_trial_is_logged_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FakeClock()
    b = breaker(clock)
    open_it(b)
    clock.advance(COOLDOWN)
    caplog.clear()

    failed_reconcile(b)

    assert [r["event"] for r in logged(caplog)] == ["breaker.opened"]


def test_closing_is_logged_as_info_with_the_peer(caplog: pytest.LogCaptureFixture) -> None:
    clock = FakeClock()
    b = breaker(clock, peer="codehost")
    open_it(b)
    clock.advance(COOLDOWN)
    caplog.clear()

    answered_reconcile(b)

    assert logged(caplog) == [{"level": "INFO", "event": "breaker.closed", "peer": "codehost"}]


def test_an_answered_reconcile_of_a_closed_breaker_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    b = breaker(FakeClock())

    answered_reconcile(b)

    assert logged(caplog) == []
