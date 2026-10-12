"""The changes between two configurations, each with the way it takes effect.

A value is a secret only through the name of the environment variable that holds it, so a
change of secret lists two names and no diff carries a secret value.
"""

import dataclasses
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

RESTART_KEYS = frozenset(
    {
        "orchestrator.state_dir",
        "orchestrator.start_paused",
        "tracker.kind",
        "codehost.kind",
        "api.socket",
        "api.allowed_uids",
        "api.max_request_size",
    }
)

_ABSENT: Any = object()


class Mode(StrEnum):
    HOT = "hot"
    RESTART = "restart"


@dataclass(frozen=True)
class Change:
    """`old` or `new` is `None` for a key one of the configurations does not set."""

    key: str
    old: Any
    new: Any
    mode: Mode


def diff(running: Any, candidate: Any) -> tuple[Change, ...]:
    changes: list[Change] = []
    _collect_changes("", running, candidate, changes)  # pragma: no mutate
    return tuple(sorted(changes, key=lambda change: change.key))


def _collect_changes(path: str, old: Any, new: Any, changes: list[Change]) -> None:
    # Records and tables are compared key by key; any other value, lists included, is
    # compared whole, so a changed list is a single change.
    for is_kind, pairs in ((_is_record, _record_pairs), (_is_table, _table_pairs)):
        if (
            (is_kind(old) or is_kind(new))
            and _same_kind_or_absent(old, is_kind)
            and _same_kind_or_absent(new, is_kind)
        ):
            for name, before, after in pairs(old, new):
                _collect_changes(_join(path, name), before, after, changes)
            return
    before = None if old is _ABSENT else old
    after = None if new is _ABSENT else new
    if before != after:
        mode = Mode.RESTART if path in RESTART_KEYS else Mode.HOT
        changes.append(Change(path, before, after, mode))


def _record_pairs(old: Any, new: Any) -> Iterator[tuple[str, Any, Any]]:
    for field in dataclasses.fields(old if _is_record(old) else new):
        if field.compare:
            before = getattr(old, field.name, _ABSENT)  # pragma: no mutate
            after = getattr(new, field.name, _ABSENT)  # pragma: no mutate
            yield field.name, before, after


def _table_pairs(old: Any, new: Any) -> Iterator[tuple[str, Any, Any]]:
    old_items = old if isinstance(old, Mapping) else {}
    new_items = new if isinstance(new, Mapping) else {}
    for key in old_items.keys() | new_items.keys():
        before = old_items.get(key, _ABSENT)  # pragma: no mutate
        after = new_items.get(key, _ABSENT)  # pragma: no mutate
        yield str(key), before, after


def _is_record(value: Any) -> bool:
    return dataclasses.is_dataclass(value) and not isinstance(value, type)


def _is_table(value: Any) -> bool:
    return isinstance(value, Mapping)


def _same_kind_or_absent(value: Any, kind: Any) -> bool:
    return value is None or value is _ABSENT or bool(kind(value))


def _join(path: str, name: str) -> str:
    return f"{path}.{name}" if path else name
