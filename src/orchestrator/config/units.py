"""Parsing of the duration and size strings of the configuration file."""

import re
from datetime import timedelta
from typing import NewType

Size = NewType("Size", int)

_DURATION = re.compile(r"([0-9]+)([smhd])", re.ASCII)
_SIZE = re.compile(r"([0-9]+)(B|KB|MB|GB|TB)", re.ASCII)

_DURATION_UNITS = {
    "s": timedelta(seconds=1),
    "m": timedelta(minutes=1),
    "h": timedelta(hours=1),
    "d": timedelta(days=1),
}
_SIZE_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}


def parse_duration(text: str) -> timedelta:
    match = _DURATION.fullmatch(text)
    if match is None:
        raise ValueError(f"{text!r} is not a duration such as '90s', '3m', '2h' or '30d'")
    try:
        return int(match[1]) * _DURATION_UNITS[match[2]]
    except OverflowError:
        raise ValueError(f"{text!r} is too large a duration") from None


def parse_size(text: str) -> int:
    match = _SIZE.fullmatch(text)
    if match is None:
        raise ValueError(f"{text!r} is not a size such as '64KB' or '10GB'")
    return int(match[1]) * _SIZE_UNITS[match[2]]
