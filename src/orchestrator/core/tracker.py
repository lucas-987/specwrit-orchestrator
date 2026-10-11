"""The reads the core needs from the issue tracker, in the core's vocabulary."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Transition:
    name: str
    source: str
    target: str


class Tracker(Protocol):
    """What the tracker project `project_key` defines; names are the tracker's own."""

    def statuses(self, project_key: str) -> Sequence[str]: ...

    def transitions(self, project_key: str) -> Sequence[Transition]: ...

    def issue_types(self, project_key: str) -> Sequence[str]: ...

    def link_types(self, project_key: str) -> Sequence[str]: ...
