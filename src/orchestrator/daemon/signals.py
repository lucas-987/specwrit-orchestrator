"""The signals the daemon answers: stop on `SIGTERM` and `SIGINT`, reload on `SIGHUP`."""

import asyncio
import signal
from collections.abc import Callable
from typing import Protocol


class _Handler(Protocol):
    def stop(self, reason: str) -> None: ...

    def reload(self) -> None: ...


def install_signal_handlers(daemon: _Handler) -> Callable[[], None]:
    """Routes the signals to `daemon` on the running loop; the result puts them back."""
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, daemon.stop, "SIGTERM")
    loop.add_signal_handler(signal.SIGINT, daemon.stop, "SIGINT")
    loop.add_signal_handler(signal.SIGHUP, daemon.reload)

    def remove() -> None:
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            loop.remove_signal_handler(number)

    return remove
