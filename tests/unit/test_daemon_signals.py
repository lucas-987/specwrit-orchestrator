import asyncio
import os
import signal
from dataclasses import dataclass, field

from orchestrator.daemon.signals import install_signal_handlers


@dataclass
class Recorder:
    calls: list[tuple[str, ...]] = field(default_factory=list)
    heard: asyncio.Event = field(default_factory=asyncio.Event)

    def stop(self, reason: str) -> None:
        self.calls.append(("stop", reason))
        self.heard.set()

    def reload(self) -> None:
        self.calls.append(("reload",))
        self.heard.set()


async def heard_after(recorder: Recorder, number: signal.Signals) -> None:
    recorder.heard.clear()
    os.kill(os.getpid(), number)
    await asyncio.wait_for(recorder.heard.wait(), timeout=3)


async def test_each_signal_reaches_the_daemon_with_its_name() -> None:
    recorder = Recorder()
    remove = install_signal_handlers(recorder)
    try:
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            await heard_after(recorder, number)
    finally:
        remove()

    assert recorder.calls == [("stop", "SIGTERM"), ("stop", "SIGINT"), ("reload",)]


async def test_the_signals_go_back_to_what_they_were() -> None:
    # The event loop's runner owns SIGINT, which the loop gives back to Python's default.
    before = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGHUP)}

    remove = install_signal_handlers(Recorder())
    remove()

    assert {n: signal.getsignal(n) for n in before} == before
