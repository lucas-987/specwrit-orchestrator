"""A digest of a snapshot, so that two journal rows can tell whether `decide` saw the same facts."""

import dataclasses
import hashlib
import json
from collections.abc import Mapping, Set
from datetime import datetime, timedelta
from enum import Enum
from typing import Any

from orchestrator.core.model.snapshot import Snapshot


def snapshot_digest(snapshot: Snapshot) -> str:
    text = json.dumps(_plain(snapshot), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _plain(value: Any) -> Any:
    """The value as JSON data; a type name keeps two kinds of record with the same fields apart,
    and a set is sorted since its iteration order differs between processes."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            "type": type(value).__name__,
            **{
                field.name: _plain(getattr(value, field.name))
                for field in dataclasses.fields(value)
            },
        }
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, timedelta):
        return value.total_seconds()
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, Set):
        return sorted((_plain(item) for item in value), key=_sort_key)
    if isinstance(value, tuple | list):
        return [_plain(item) for item in value]
    return value


def _sort_key(plain: Any) -> str:
    return json.dumps(plain, sort_keys=True)
