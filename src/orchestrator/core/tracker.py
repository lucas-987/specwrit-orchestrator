"""The reads the core needs from the issue tracker, in the core's vocabulary."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Transition:
    name: str
    source: str
    target: str


@dataclass(frozen=True, kw_only=True)
class Workflow:
    """What one tracker project defines, read once; names are the tracker's own."""

    statuses: Sequence[str]
    transitions: Sequence[Transition]
    issue_types: Sequence[str]
    link_types: Sequence[str]


class Tracker(Protocol):
    """What the tracker project `project_key` defines; names are the tracker's own."""

    async def statuses(self, project_key: str) -> Sequence[str]: ...

    async def transitions(self, project_key: str) -> Sequence[Transition]: ...

    async def issue_types(self, project_key: str) -> Sequence[str]: ...

    async def link_types(self, project_key: str) -> Sequence[str]: ...
