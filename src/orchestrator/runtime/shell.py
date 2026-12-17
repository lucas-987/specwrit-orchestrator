"""What the command line reads from the machine: environment, clock, sleeping, the peers."""

import asyncio
import os
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from orchestrator.core.ports.engine import ContainerEngine
from orchestrator.core.ports.runtime import Clock
from orchestrator.runtime.peers import Connect, open_engine, open_peers
from orchestrator.sessions.starter import Sleep


class SystemClock(Clock):
    def now(self) -> datetime:
        return datetime.now(UTC)


async def _sleep(by: timedelta) -> None:
    await asyncio.sleep(by.total_seconds())


@dataclass(frozen=True, kw_only=True)
class Shell:
    environ: Mapping[str, str]
    clock: Clock
    sleep: Sleep
    connect: Connect
    new_id: Callable[[], str]
    engine: Callable[[], ContainerEngine] = open_engine


def system_shell() -> Shell:
    return Shell(
        environ=os.environ,
        clock=SystemClock(),
        sleep=_sleep,
        connect=open_peers,
        new_id=lambda: uuid.uuid4().hex,
    )
