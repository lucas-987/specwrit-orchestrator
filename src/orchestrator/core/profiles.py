"""Placeholder substitution of the command templates.

A template is an argument list. Each placeholder is replaced inside the element it
appears in, by the text of a typed value, in a single pass: the result never has more
elements than the template and a substituted value is never scanned again.
"""

import re
from collections.abc import Mapping, Sequence

from orchestrator.core.values import (
    Attempt,
    InvalidValue,
    Milestone,
    ProjectId,
    SessionId,
    SidecarName,
    TicketKey,
    WorkspacePath,
)

type Value = TicketKey | Milestone | ProjectId | SessionId | Attempt | WorkspacePath | SidecarName

_VALUE_TYPES: dict[str, type] = {
    "ticket": TicketKey,
    "project": ProjectId,
    "milestone": Milestone,
    "session": SessionId,
    "attempt": Attempt,
    "workspace": WorkspacePath,
    "sidecar": SidecarName,
}

PLACEHOLDERS = frozenset((*_VALUE_TYPES, "milestone_lower"))

_TOKEN = re.compile(r"\{([^{}]*)\}")


class PlaceholderError(ValueError):
    """A template cannot be rendered."""


class UnknownPlaceholder(PlaceholderError):
    """A template uses a placeholder outside the closed set."""


class MissingValue(PlaceholderError):
    """A template uses a placeholder for which no value was given."""


def placeholders_in(text: str) -> tuple[str, ...]:
    """Names of the `{...}` tokens of `text`, known or not, each once, in order."""
    return tuple(dict.fromkeys(_TOKEN.findall(text)))


def render_text(text: str, values: Mapping[str, Value]) -> str:
    """Fill the placeholders of one string from `values`, keyed by placeholder name."""
    names = placeholders_in(text)
    for name in names:
        if name not in PLACEHOLDERS:
            raise UnknownPlaceholder(f"unknown placeholder {{{name}}}")
    texts = {name: _text_of(name, values) for name in names}
    return _TOKEN.sub(lambda token: texts[token.group(1)], text)


def render(template: Sequence[str], values: Mapping[str, Value]) -> list[str]:
    """Fill an argument list element by element: the result has as many elements."""
    return [render_text(element, values) for element in template]


def _text_of(name: str, values: Mapping[str, Value]) -> str:
    key = "milestone" if name == "milestone_lower" else name
    if key not in values:
        raise MissingValue(f"no value for the placeholder {{{name}}}")
    value = values[key]
    if not isinstance(value, _VALUE_TYPES[key]):
        raise InvalidValue(f"the value of {{{key}}} is not a {_VALUE_TYPES[key].__name__}")
    if isinstance(value, Milestone) and name == "milestone_lower":
        return value.lower
    return str(value)
