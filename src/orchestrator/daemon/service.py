"""What the daemon tells the service manager (`sd_notify`)."""

from collections.abc import Mapping
from datetime import timedelta
from typing import Protocol

import sdnotify


class ServiceManager(Protocol):
    def ready(self) -> None: ...

    def watchdog(self) -> None: ...

    def stopping(self) -> None: ...

    def status(self, text: str) -> None: ...


class _Notifier(Protocol):
    def notify(self, state: str) -> None: ...


class SdNotifyService(ServiceManager):
    """One datagram per notification, to the socket `NOTIFY_SOCKET` names; without it, or when
    the manager is gone, they are dropped."""

    def __init__(self, notifier: _Notifier) -> None:
        self._notifier = notifier

    def ready(self) -> None:
        self._notifier.notify("READY=1")

    def watchdog(self) -> None:
        self._notifier.notify("WATCHDOG=1")

    def stopping(self) -> None:
        self._notifier.notify("STOPPING=1")

    def status(self, text: str) -> None:
        self._notifier.notify(f"STATUS={text}")


def system_service() -> ServiceManager:
    return SdNotifyService(sdnotify.SystemdNotifier())


DEFAULT_WATCHDOG_INTERVAL = timedelta(seconds=10)


def watchdog_interval(environ: Mapping[str, str]) -> timedelta:
    """Half the watchdog timeout the service manager gave in `WATCHDOG_USEC`, which is how often
    `WATCHDOG=1` has to be sent; ten seconds when it set none."""
    value = environ.get("WATCHDOG_USEC")
    if value is not None and value.isdigit():
        half = timedelta(microseconds=int(value)) / 2
        if half > timedelta(0):
            return half
    return DEFAULT_WATCHDOG_INTERVAL
