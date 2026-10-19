"""Command templates and situations.

A template is an argument list. Each placeholder is replaced inside the element it
appears in, by the text of a typed value, in a single pass: the result never has more
elements than the template and a substituted value is never scanned again.

A situation is resolved to a profile name, extra arguments, maintenance steps and a
timeout, from plain values.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta

from orchestrator.core.model.values import (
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

SITUATIONS = ("start_ticket", "resume_ticket", "address_review", "publish_milestone")

_TOKEN = re.compile(r"\{([^{}]*)\}")


class PlaceholderError(ValueError):
    """A template cannot be rendered."""


class UnknownPlaceholder(PlaceholderError):
    """A template uses a placeholder outside the closed set."""

    def __init__(self, name: str) -> None:
        super().__init__(f"unknown placeholder {{{name}}}")
        self.name = name


class MissingValue(PlaceholderError):
    """A template uses a placeholder for which no value was given."""

    def __init__(self, name: str) -> None:
        super().__init__(f"no value for the placeholder {{{name}}}")
        self.name = name


class UnresolvedSituation(ValueError):
    """A situation does not resolve to a command."""


class NotASituation(UnresolvedSituation):
    def __init__(self, situation: str) -> None:
        super().__init__(f"{situation!r} is not a situation")
        self.situation = situation


class SituationWithoutProfile(UnresolvedSituation):
    def __init__(self, situation: str) -> None:
        super().__init__(f"the situation {situation} names no profile")
        self.situation = situation


class UnknownProfile(UnresolvedSituation):
    def __init__(self, situation: str, profile: str) -> None:
        super().__init__(f"the situation {situation} names the unknown profile {profile!r}")
        self.situation = situation
        self.profile = profile


class UnknownMaintenanceProfile(UnresolvedSituation):
    def __init__(self, profile: str) -> None:
        super().__init__(f"the maintenance profile {profile!r} does not exist")
        self.profile = profile


@dataclass(frozen=True)
class SituationSpec:
    profile: str
    extra_argv: tuple[str, ...] = ()
    prepare: tuple[str, ...] = ()
    timeout: timedelta | None = None


@dataclass(frozen=True)
class Resolution:
    profile: str
    extra_argv: tuple[str, ...]
    prepare: tuple[str, ...]
    timeout: timedelta


def resolve_situation(
    situation: str,
    specs: Mapping[str, SituationSpec],
    profile_timeouts: Mapping[str, timedelta | None],
    default_timeout: timedelta,
) -> Resolution:
    """Resolve `situation`; `profile_timeouts` maps each existing profile to its own timeout."""
    if situation not in SITUATIONS:
        raise NotASituation(situation)
    spec = specs.get(situation)
    if spec is None:
        raise SituationWithoutProfile(situation)
    if spec.profile not in profile_timeouts:
        raise UnknownProfile(situation, spec.profile)
    candidates = (spec.timeout, profile_timeouts[spec.profile], default_timeout)
    timeout = next(value for value in candidates if value is not None)
    return Resolution(spec.profile, spec.extra_argv, spec.prepare, timeout)


def placeholders_in(text: str) -> tuple[str, ...]:
    """Names of the `{...}` tokens of `text`, known or not, each once, in order."""
    return tuple(dict.fromkeys(_TOKEN.findall(text)))


def render_text(text: str, values: Mapping[str, Value]) -> str:
    """Fill the placeholders of one string from `values`, keyed by placeholder name."""
    names = placeholders_in(text)
    for name in names:
        if name not in PLACEHOLDERS:
            raise UnknownPlaceholder(name)
    texts = {name: _text_of(name, values) for name in names}
    return _TOKEN.sub(lambda token: texts[token.group(1)], text)


def render(template: Sequence[str], values: Mapping[str, Value]) -> list[str]:
    """Fill an argument list element by element: the result has as many elements."""
    return [render_text(element, values) for element in template]


def _text_of(name: str, values: Mapping[str, Value]) -> str:
    key = "milestone" if name == "milestone_lower" else name
    if key not in values:
        raise MissingValue(name)
    value = values[key]
    if not isinstance(value, _VALUE_TYPES[key]):
        raise InvalidValue(value, _VALUE_TYPES[key])
    if isinstance(value, Milestone) and name == "milestone_lower":
        return value.lower
    return str(value)
