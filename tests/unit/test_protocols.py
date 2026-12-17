import inspect
from collections.abc import AsyncGenerator
from typing import Any, get_origin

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


def is_async(method: Any) -> bool:
    """A coroutine function, or a plain function that answers an async generator, which is how
    a protocol declares a stream."""
    streams = get_origin(inspect.signature(method).return_annotation) is AsyncGenerator
    return inspect.iscoroutinefunction(method) or streams


@pytest.mark.parametrize("protocol", [Tracker, ContainerEngine, CodeHost, Notifier, Heartbeat])
def test_every_method_of_a_protocol_that_waits_on_the_network_or_a_process_is_async(
    protocol: type,
) -> None:
    found = methods(protocol)

    assert found != {}
    assert [name for name, method in found.items() if not is_async(method)] == []


@pytest.mark.parametrize("protocol", [Clock, Store])
def test_every_method_of_the_clock_and_the_store_is_plain(protocol: type) -> None:
    found = methods(protocol)

    assert found != {}
    assert [name for name, method in found.items() if inspect.iscoroutinefunction(method)] == []
