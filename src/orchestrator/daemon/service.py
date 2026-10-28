"""What the daemon tells the service manager (`sd_notify`)."""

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
