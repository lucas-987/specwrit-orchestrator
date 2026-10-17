"""Typed values that fill the placeholders of a command template.

Each type accepts only its own well-formed shape, all within the character set
`[A-Za-z0-9._/-]`, so a value can neither add an argument nor carry shell syntax.
"""

import re
from dataclasses import dataclass
from typing import ClassVar


class InvalidValue(ValueError):
    """A raw input does not have the well-formed shape of the value type it was given to."""


def _check(text: object, pattern: re.Pattern[str], what: str) -> re.Match[str]:
    match = pattern.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise InvalidValue(f"{text!r} is not {what}")
    return match


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_PATH = re.compile(r"/[A-Za-z0-9._/-]*")


@dataclass(frozen=True)
class TicketKey:
    text: str
    _PATTERN: ClassVar[re.Pattern[str]] = re.compile(r"[A-Z][A-Z0-9]+-([0-9]+)")

    def __post_init__(self) -> None:
        _check(self.text, self._PATTERN, "a ticket key")

    @property
    def number(self) -> int:
        """The number after the dash: 12 for ALPHA-12."""
        return int(_check(self.text, self._PATTERN, "a ticket key")[1])

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class Milestone:
    text: str
    _PATTERN: ClassVar[re.Pattern[str]] = re.compile(r"M([0-9]+)")

    def __post_init__(self) -> None:
        _check(self.text, self._PATTERN, "a milestone")

    @property
    def number(self) -> int:
        """The number after the M: 3 for M3."""
        return int(_check(self.text, self._PATTERN, "a milestone")[1])

    @property
    def lower(self) -> str:
        return self.text.lower()

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class ProjectId:
    text: str

    def __post_init__(self) -> None:
        _check(self.text, _NAME, "a project id")

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class SessionId:
    text: str

    def __post_init__(self) -> None:
        _check(self.text, _NAME, "a session id")

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class Attempt:
    number: int

    def __post_init__(self) -> None:
        # bool is an int subclass: True must not pass as attempt 1.
        if type(self.number) is not int or self.number < 1:
            raise InvalidValue(f"{self.number!r} is not an attempt (a positive integer)")

    def __str__(self) -> str:
        return str(self.number)


@dataclass(frozen=True)
class WorkspacePath:
    text: str

    def __post_init__(self) -> None:
        _check(self.text, _PATH, "a workspace path")
        if ".." in self.text.split("/"):
            raise InvalidValue(f"{self.text!r} is not a workspace path (no '..' segment)")

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class SidecarName:
    text: str

    def __post_init__(self) -> None:
        _check(self.text, _NAME, "a sidecar name")

    def __str__(self) -> str:
        return self.text
