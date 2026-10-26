"""In-memory fakes of the core's protocols, shared by the tests of every milestone."""

from support.fakes.engine import FakeEngine, Stopped
from support.fakes.misc import FakeClock, FakeCodeHost, FakeHeartbeat, FakeNotifier, ManualTime
from support.fakes.store import FakeStore
from support.fakes.tracker import (
    BOARD,
    STATUSES,
    CommentMade,
    FakeTracker,
    MoveMade,
    workflow,
)

__all__ = [
    "BOARD",
    "STATUSES",
    "CommentMade",
    "FakeClock",
    "FakeCodeHost",
    "FakeEngine",
    "FakeHeartbeat",
    "FakeNotifier",
    "FakeStore",
    "FakeTracker",
    "ManualTime",
    "MoveMade",
    "Stopped",
    "workflow",
]
