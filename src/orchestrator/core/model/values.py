"""Typed values that fill the placeholders of a command template.

Each type accepts only its own well-formed shape, all within the character set
`[A-Za-z0-9._/-]`, so a value can neither add an argument nor carry shell syntax.
"""

import re
from dataclasses import dataclass
from typing import ClassVar


class InvalidValue(ValueError):
    """A raw input does not have the well-formed shape of the value type it was given to.

    `hint` says what the shape requires, when the type name does not."""

    def __init__(self, value: object, kind: type, hint: str | None = None) -> None:
        detail = "" if hint is None else f" ({hint})"
        super().__init__(f"{value!r} is not a valid {kind.__name__}{detail}")
        self.value = value
        self.kind = kind
        self.hint = hint


def _check(text: object, pattern: re.Pattern[str], kind: type) -> re.Match[str]:
    match = pattern.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise InvalidValue(text, kind)
    return match


_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_PATH = re.compile(r"/[A-Za-z0-9._/-]*")


@dataclass(frozen=True)
class TicketKey:
    text: str
    _PATTERN: ClassVar[re.Pattern[str]] = re.compile(r"[A-Z][A-Z0-9]+-([0-9]+)")

    def __post_init__(self) -> None:
        _check(self.text, self._PATTERN, TicketKey)

    @property
    def number(self) -> int:
        """The number after the dash: 12 for ALPHA-12."""
        return int(_check(self.text, self._PATTERN, TicketKey)[1])

    @property
    def project(self) -> str:
        """The tracker project before the last dash: ALPHA for ALPHA-12."""
        return self.text.rsplit("-", 1)[0]

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class Milestone:
    text: str
    _PATTERN: ClassVar[re.Pattern[str]] = re.compile(r"M([0-9]+)")

    def __post_init__(self) -> None:
        _check(self.text, self._PATTERN, Milestone)

    @property
    def number(self) -> int:
        """The number after the M: 3 for M3."""
        return int(_check(self.text, self._PATTERN, Milestone)[1])

    @property
    def lower(self) -> str:
        return self.text.lower()

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class ProjectId:
    text: str

    def __post_init__(self) -> None:
        _check(self.text, _NAME, ProjectId)

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class SessionId:
    text: str

    def __post_init__(self) -> None:
        _check(self.text, _NAME, SessionId)

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class Attempt:
    number: int

    def __post_init__(self) -> None:
        # bool is an int subclass: True must not pass as attempt 1.
        if type(self.number) is not int or self.number < 1:
            raise InvalidValue(self.number, Attempt, "a positive integer")

    def __str__(self) -> str:
        return str(self.number)


@dataclass(frozen=True)
class WorkspacePath:
    text: str

    def __post_init__(self) -> None:
        _check(self.text, _PATH, WorkspacePath)
        if ".." in self.text.split("/"):
            raise InvalidValue(self.text, WorkspacePath, "no '..' segment")

    def __str__(self) -> str:
        return self.text


@dataclass(frozen=True)
class SidecarName:
    text: str

    def __post_init__(self) -> None:
        _check(self.text, _NAME, SidecarName)

    def __str__(self) -> str:
        return self.text
