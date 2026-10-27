import time
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from orchestrator.parsers.timestamps import split_timestamp


@pytest.fixture
def paris_clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param(
            "2026-10-27T10:00:00.123456789Z hello world",
            (datetime(2026, 10, 27, 10, 0, 0, 123456, tzinfo=UTC), "hello world"),
            id="docker-nanoseconds",
        ),
        pytest.param(
            "2026-10-27T10:00:00+02:00 {}",
            (datetime(2026, 10, 27, 8, 0, 0, tzinfo=UTC), "{}"),
            id="offset-converted-to-utc",
        ),
        pytest.param(
            "2026-10-27T10:00:00Z a b", (datetime(2026, 10, 27, 10, tzinfo=UTC), "a b"), id="spaces"
        ),
        pytest.param(
            "2026-10-27T10:00:00Z ", (datetime(2026, 10, 27, 10, tzinfo=UTC), ""), id="no-content"
        ),
    ],
)
def test_a_timestamped_line_is_split_into_its_utc_instant_and_its_content(
    line: str, expected: tuple[datetime, str], paris_clock: None
) -> None:
    split = split_timestamp(line)

    assert split == expected
    assert split is not None and split[0].tzinfo is UTC


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("", id="empty"),
        pytest.param("2026-10-27T10:00:00Z", id="no-content"),
        pytest.param("2026-10-27T10:00:00 content", id="no-zone"),
        pytest.param("hello world", id="no-time"),
        pytest.param("0001-01-01T00:00:00+23:00 content", id="out-of-range"),
    ],
)
def test_a_line_without_a_timestamp_with_a_zone_is_not_split(line: str) -> None:
    assert split_timestamp(line) is None
