"""The error raised when a configuration file is refused."""

from dataclasses import dataclass
from enum import StrEnum


class Kind(StrEnum):
    MISSING = "missing"
    UNKNOWN_KEY = "unknown key"
    WRONG_TYPE = "wrong type"
    OUT_OF_RANGE = "out of range"
    INVALID_FORMAT = "invalid format"
    UNKNOWN_REFERENCE = "unknown reference"
    UNKNOWN_PLACEHOLDER = "unknown placeholder"
    DUPLICATE = "duplicate"
    MISDIRECTED = "misdirected"
    UNREADABLE = "unreadable file"
    SYNTAX_ERROR = "syntax error"


@dataclass(frozen=True)
class Problem:
    path: str
    kind: Kind
    message: str

    def __str__(self) -> str:
        where = self.path or "(file)"
        return f"{where}: {self.kind}: {self.message}"


class ConfigError(Exception):
    def __init__(self, problems: list[Problem]) -> None:
        self.problems = tuple(problems)
        lines = "\n".join(f"- {problem}" for problem in self.problems)
        super().__init__(f"the configuration is refused, {len(self.problems)} problem(s):\n{lines}")
