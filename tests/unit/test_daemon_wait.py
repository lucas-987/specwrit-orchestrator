import asyncio
from datetime import timedelta

from orchestrator.daemon.daemon import wait_for_wake


async def test_the_wait_ends_when_its_time_is_over() -> None:
    wake = asyncio.Event()

    await asyncio.wait_for(wait_for_wake(timedelta(milliseconds=10), wake), timeout=3)

    assert not wake.is_set()


async def test_the_wait_ends_as_soon_as_it_is_woken() -> None:
    wake = asyncio.Event()
    asyncio.get_running_loop().call_soon(wake.set)

    await asyncio.wait_for(wait_for_wake(timedelta(hours=1), wake), timeout=3)

    assert wake.is_set()
