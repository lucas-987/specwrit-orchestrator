"""Builders of the session steps the actor delegates to."""

from datetime import timedelta

from orchestrator.core.ports.engine import ContainerEngine
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import Store
from orchestrator.execution.sessions import SessionSteps
from support.fakes import FakeClock, FakeEngine, FakeStore

GRACE = timedelta(seconds=45)


def a_steps(
    *,
    engine: ContainerEngine | None = None,
    store: Store | None = None,
    clock: Clock | None = None,
    stop_grace: timedelta = GRACE,
) -> SessionSteps:
    return SessionSteps(
        engine=engine or FakeEngine(),
        store=store or FakeStore(),
        clock=clock or FakeClock(),
        stop_grace=stop_grace,
    )
