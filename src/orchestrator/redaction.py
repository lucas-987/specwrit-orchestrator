"""One redaction filter for every sink the orchestrator writes to."""

import logging
import re
from collections.abc import Iterator, Mapping
from dataclasses import fields, is_dataclass
from typing import Any

from orchestrator.config import Config

REDACTED = "[redacted]"

type Span = tuple[int, int]


def _env_names(node: object) -> Iterator[str]:
    if is_dataclass(node) and not isinstance(node, type):
        for item in fields(node):
            value = getattr(node, item.name)
            if item.name.endswith("_env") and isinstance(value, str):
                yield value
            else:
                yield from _env_names(value)
    elif isinstance(node, Mapping):
        for value in node.values():
            yield from _env_names(value)
    elif isinstance(node, list | tuple):
        for value in node:
            yield from _env_names(value)


def _merged(spans: list[Span]) -> list[Span]:
    merged: list[Span] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


class Redactor:
    """Replaces by `[redacted]` the secrets of the environment and the configured patterns."""

    def __init__(self, secrets: frozenset[str], patterns: tuple[re.Pattern[str], ...]) -> None:
        self._secrets = secrets
        self._patterns = patterns

    @classmethod
    def from_config(cls, config: Config, environ: Mapping[str, str]) -> "Redactor":
        values = {environ.get(name, "") for name in _env_names(config)}
        patterns = tuple(re.compile(pattern) for pattern in config.logs.redact_patterns)
        return cls(frozenset(value for value in values if value), patterns)

    def redact(self, text: str) -> str:
        spans: list[Span] = []
        for secret in self._secrets:
            spans += [(m.start(), m.end()) for m in re.finditer(re.escape(secret), text)]
        for pattern in self._patterns:
            spans += [(m.start(), m.end()) for m in pattern.finditer(text) if m.end() > m.start()]
        result: list[str] = []
        position = 0
        for start, end in _merged(spans):
            result += [text[position:start], REDACTED]
            position = end
        result.append(text[position:])
        return "".join(result)

    def redact_value(self, value: Any) -> Any:
        """The value with every string redacted; tuples come back as lists."""
        if isinstance(value, str):
            return self.redact(value)
        if isinstance(value, Mapping):
            return {self.redact_value(key): self.redact_value(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [self.redact_value(item) for item in value]
        return value


class RedactionFilter(logging.Filter):
    """Redacts the message, the arguments and the traceback of every record it sees.

    After a successful format the message holds the whole text and `args` is set to `None`.
    When the format itself is malformed, `msg` and the strings of `args` (also nested in
    lists and mappings) are redacted one by one; an argument that is not a string, list,
    tuple or mapping (an exception object) is left as is in that fallback.
    """

    def __init__(self, redactor: Redactor) -> None:
        super().__init__()
        self._redactor = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = self._redactor.redact(record.getMessage())
            record.args = None
        except (TypeError, ValueError, KeyError):
            record.msg = self._redactor.redact(str(record.msg))
            record.args = self._redacted_args(record.args)
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = self._redactor.redact(record.exc_text)
        if record.stack_info:
            record.stack_info = self._redactor.redact(record.stack_info)
        return True

    def _redacted_args(self, args: Any) -> Any:
        if isinstance(args, Mapping):
            return self._redactor.redact_value(args)
        return tuple(self._redactor.redact_value(args))
