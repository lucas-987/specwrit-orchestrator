"""The small outbound and time protocols of the shell."""

from datetime import datetime
from typing import Protocol


class Notifier(Protocol):
    async def send(self, message: str) -> None: ...


class Heartbeat(Protocol):
    """Pinged after a reconcile that observed and acted without error."""

    async def ping(self) -> None: ...


class Clock(Protocol):
    def now(self) -> datetime: ...
