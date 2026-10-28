"""The service manager's notifications, read from a datagram socket like the manager's own."""

import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from orchestrator.daemon.service import system_service


@pytest.fixture
def manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[socket.socket]:
    path = tmp_path / "notify.sock"
    received = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    received.bind(str(path))
    received.settimeout(5)
    monkeypatch.setenv("NOTIFY_SOCKET", str(path))
    yield received
    received.close()


def test_each_notification_is_one_datagram_with_the_state_the_manager_expects(
    manager: socket.socket,
) -> None:
    service = system_service()

    service.ready()
    service.watchdog()
    service.status("reconciling alpha")
    service.stopping()

    assert [manager.recv(1024) for _ in range(4)] == [
        b"READY=1",
        b"WATCHDOG=1",
        b"STATUS=reconciling alpha",
        b"STOPPING=1",
    ]


def test_without_a_service_manager_the_notifications_are_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    service = system_service()

    service.ready()
    service.watchdog()
    service.status("idle")
    service.stopping()
