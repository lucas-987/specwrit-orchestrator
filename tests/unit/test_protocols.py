import inspect
from typing import Any

import pytest

from orchestrator.core.ports.codehost import CodeHost
from orchestrator.core.ports.engine import ContainerEngine
from orchestrator.core.ports.runtime import Clock, Heartbeat, Notifier
from orchestrator.core.ports.store import Store
from orchestrator.core.ports.tracker import Tracker


def methods(protocol: type) -> dict[str, Any]:
    return {
        name: member
        for name, member in vars(protocol).items()
        if inspect.isfunction(member) and not name.startswith("_")
    }


@pytest.mark.parametrize("protocol", [Tracker, ContainerEngine, CodeHost, Notifier, Heartbeat])
def test_every_method_of_a_protocol_that_waits_on_the_network_or_a_process_is_async(
    protocol: type,
) -> None:
    found = methods(protocol)

    assert found != {}
    assert [name for name, method in found.items() if not inspect.iscoroutinefunction(method)] == []


@pytest.mark.parametrize("protocol", [Clock, Store])
def test_every_method_of_the_clock_and_the_store_is_plain(protocol: type) -> None:
    found = methods(protocol)

    assert found != {}
    assert [name for name, method in found.items() if inspect.iscoroutinefunction(method)] == []
