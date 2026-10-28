import asyncio
from datetime import timedelta

from orchestrator.daemon.daemon import wait_for_wake


async def test_the_wait_ends_when_its_time_is_over() -> None:
    wake = asyncio.Event()

    await wait_for_wake(timedelta(milliseconds=10), wake)

    assert not wake.is_set()


async def test_the_wait_ends_as_soon_as_it_is_woken() -> None:
    wake = asyncio.Event()
    asyncio.get_running_loop().call_later(0.01, wake.set)

    await wait_for_wake(timedelta(hours=1), wake)

    assert wake.is_set()
