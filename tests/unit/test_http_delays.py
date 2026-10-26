from datetime import UTC, datetime

import pytest

from orchestrator.adapters.http.delays import backoff_delay, retry_after_delay

NOW = datetime(2026, 10, 15, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("attempt", "jitter", "expected"),
    [
        (1, 0.0, 0.5),
        (1, 1.0, 0.75),
        (1, 0.5, 0.625),
        (2, 0.0, 1.0),
        (2, 1.0, 1.5),
        (3, 0.0, 2.0),
        (3, 1.0, 3.0),
    ],
    ids=[
        "first-no-jitter",
        "first-full-jitter",
        "first-half-jitter",
        "second-no-jitter",
        "second-full-jitter",
        "third-no-jitter",
        "third-full-jitter",
    ],
)
def test_backoff_doubles_each_attempt_and_adds_up_to_half_in_jitter(
    attempt: int, jitter: float, expected: float
) -> None:
    assert backoff_delay(attempt, base=0.5, jitter=jitter) == expected


def test_the_shortest_delay_of_an_attempt_is_longer_than_the_longest_of_the_one_before() -> None:
    longest_first = backoff_delay(1, base=0.5, jitter=1.0)
    shortest_second = backoff_delay(2, base=0.5, jitter=0.0)

    assert shortest_second > longest_first


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("2", 2.0),
        ("0", 0.0),
        ("120", 120.0),
        ("Thu, 15 Oct 2026 12:00:02 GMT", 2.0),
        ("Thu, 15 Oct 2026 12:00:00 GMT", 0.0),
        ("Thu, 15 Oct 2026 11:59:00 GMT", 0.0),
    ],
    ids=["seconds", "zero", "minutes", "date-ahead", "date-now", "date-past"],
)
def test_retry_after_gives_the_seconds_to_wait(header: str, expected: float) -> None:
    assert retry_after_delay(header, NOW) == expected


@pytest.mark.parametrize(
    "header",
    [None, "", "soon", "-5", "1.5", "Thu, 99 Oct 2026 12:00:02 GMT", "2026-10-15T12:00:02", "٢"],
    ids=[
        "absent",
        "empty",
        "word",
        "negative",
        "decimal",
        "impossible-date",
        "iso-date",
        "non-ascii-digit",
    ],
)
def test_retry_after_that_is_not_seconds_nor_an_http_date_gives_nothing(header: str | None) -> None:
    assert retry_after_delay(header, NOW) is None
