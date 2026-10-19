from datetime import timedelta

import pytest

from orchestrator.config.units import (
    DurationTooLarge,
    MalformedDuration,
    MalformedSize,
    parse_duration,
    parse_size,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0s", timedelta(0)),
        ("90s", timedelta(seconds=90)),
        ("3m", timedelta(minutes=3)),
        ("2h", timedelta(hours=2)),
        ("30d", timedelta(days=30)),
        ("007s", timedelta(seconds=7)),
    ],
)
def test_a_duration_is_a_number_and_a_unit(text: str, expected: timedelta) -> None:
    assert parse_duration(text) == expected


@pytest.mark.parametrize(
    "text", ["", "10", "3 m", " 3m", "3m ", "3m\n", "-1s", "+1s", "1.5h", "3M", "3ms", "m", "٣m"]
)
def test_a_malformed_duration_is_refused(text: str) -> None:
    with pytest.raises(MalformedDuration) as refused:
        parse_duration(text)

    assert refused.value.text == text
    assert str(refused.value) == f"{text!r} is not a duration such as '90s', '3m', '2h' or '30d'"


def test_a_duration_too_large_to_represent_is_refused() -> None:
    text = "9" * 20 + "d"

    with pytest.raises(DurationTooLarge) as refused:
        parse_duration(text)

    assert refused.value.text == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0B", 0),
        ("512B", 512),
        ("64KB", 64 * 1024),
        ("5MB", 5 * 1024**2),
        ("10GB", 10 * 1024**3),
        ("2TB", 2 * 1024**4),
    ],
)
def test_a_size_is_a_number_and_a_unit_in_bytes(text: str, expected: int) -> None:
    assert parse_size(text) == expected


@pytest.mark.parametrize(
    "text", ["", "10", "10 GB", "-1GB", "1.5GB", "10gb", "10G", "10GiB", "GB", "10GB\n"]
)
def test_a_malformed_size_is_refused(text: str) -> None:
    with pytest.raises(MalformedSize) as refused:
        parse_size(text)

    assert refused.value.text == text
    assert str(refused.value) == f"{text!r} is not a size such as '64KB' or '10GB'"
