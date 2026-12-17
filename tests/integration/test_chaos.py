import asyncio
import tempfile
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule

from conftest import MINIMAL_TOML
from orchestrator.core.model.attempts import AttemptRecord, AttemptState, Situation
from orchestrator.core.model.tracker_actions import Moved, MoveTicket, Refused
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.ports.engine import ContainerRole, ContainerSpec
from orchestrator.core.ports.tracker import TrackedMilestone
from support.daemon import HeldEngine, Rig, a_rig, until
from support.fakes.tracker import STATE_OF_STATUS, FakeTracker
from support.reconcile_once import ALPHA, READY_SINCE, a_ticket
from support.stream_lines import result

KEY = TicketKey("ALPHA-10")


@dataclass
class LiveTracker(FakeTracker):
    gate: bool = False
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)

    async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused:
        if self.gate:
            self.entered.set()
            await self.release.wait()
        return await super().move(ticket, transition)

    async def milestones(self, project_key: str) -> list[TrackedMilestone]:
        status = self.status_of(KEY)
        ticket = a_ticket(str(KEY), STATE_OF_STATUS[status], status)
        ticket = replace(ticket, state_entered_at=self.entered_at(KEY))
        return [
            TrackedMilestone(key=Milestone("M1"), issue=TicketKey("ALPHA-900"), tickets=(ticket,))
        ]


@dataclass
class GatedEngine(HeldEngine):
    start_gate: bool = True
    start_entered: asyncio.Event = field(default_factory=asyncio.Event)
    start_release: asyncio.Event = field(default_factory=asyncio.Event)

    async def start(self, spec: ContainerSpec) -> None:
        if self.start_gate and spec.container.role == ContainerRole.RUNNER:
            self.start_entered.set()
            await self.start_release.wait()
        await super().start(spec)


class Chaos(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.loop = asyncio.Runner()
        self.tracker = LiveTracker()
        self.tracker.add_issue(KEY, "Ready", READY_SINCE)
        self.engine = GatedEngine(output=[result()])
        self.rig = self.new_rig()
        self.clock = self.rig.clock
        self.ids = self.rig.ids
        self.run(self.start())
        self.run(until(self.engine.start_entered.is_set))
        self.human_moved = False
        self.outcome_blocked = False

    def new_rig(self) -> Rig:
        return a_rig(
            self.path,
            MINIMAL_TOML,
            tracker=self.tracker,
            engine=self.engine,
            clock=getattr(self, "clock", None),
            ids=getattr(self, "ids", None),
            extra='[projects.alpha.runner.profiles.work]\noutput_format = "claude-stream-json"\n',
        )

    def run(self, coro: Coroutine[Any, Any, Any]) -> None:
        self.loop.run(coro)

    async def start(self) -> None:
        before = self.rig.decided()
        self.rig.run()
        await until(lambda: self.rig.service.calls.count("READY=1") == 1)
        await until(lambda: self.rig.decided() > before)

    def attempts(self) -> tuple[AttemptRecord, ...]:
        with self.rig.store() as store:
            return store.attempts(ALPHA)

    @precondition(lambda self: not self.engine.start_gate)
    @rule()
    def restart(self) -> None:
        async def kill() -> None:
            assert self.rig.task is not None
            self.rig.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.rig.task

        self.run(kill())
        self.clock.advance(timedelta(seconds=1))
        self.rig = self.new_rig()
        self.run(self.start())

    @precondition(lambda self: self.engine.start_gate)
    @rule()
    def launch(self) -> None:
        self.engine.start_gate = False
        self.engine.start_release.set()
        self.run(until(lambda: len(self.engine.started) == 1))

    @precondition(lambda self: self.engine.start_gate)
    @rule()
    def kill_before_container(self) -> None:
        async def interrupt() -> None:
            [attempt] = self.attempts()
            assert attempt.state == AttemptState.STARTING
            assert attempt.moved_state_entered_at == self.tracker.entered_at(KEY)
            assert self.tracker.status_of(KEY) == "In Progress"
            assert self.engine.started == []
            task = self.rig.daemon._tasks["alpha"]
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        self.run(interrupt())
        self.engine.start_gate = False
        self.restart()
        self.clock.advance(timedelta(minutes=11))
        self.reconcile()
        self.run(until(lambda: len(self.engine.started) == 1))
        assert self.engine.started[0].container.situation == Situation.RESUME_TICKET
        assert [(a.attempt.number, a.state) for a in self.attempts()] == [
            (1, AttemptState.FAILED),
            (2, AttemptState.RUNNING),
        ]

    @precondition(lambda self: any(a.state == AttemptState.RUNNING for a in self.attempts()))
    @rule(blocked=st.booleans())
    def end_session(self, blocked: bool) -> None:
        self.outcome_blocked = blocked
        self.engine.output = [
            result(result="BLOCKED: Need a decision" if blocked else "DONE: ALPHA-10 In Review")
        ]

        async def end() -> None:
            self.engine.release.set()
            await until(lambda: any(a.state == AttemptState.COLLECTING for a in self.attempts()))

        self.run(end())

    @precondition(
        lambda self: (
            any(a.state == AttemptState.COLLECTING for a in self.attempts())
            and self.tracker.status_of(KEY) == "In Progress"
        )
    )
    @rule(human=st.booleans())
    def kill_before_outcome_move(self, human: bool) -> None:
        async def interrupt() -> None:
            self.tracker.gate = True
            self.tracker.entered.clear()
            self.clock.advance(timedelta(seconds=1))
            self.rig.daemon.request_reconcile("alpha")
            await until(self.tracker.entered.is_set)
            [attempt] = [a for a in self.attempts() if a.pending_tracker_actions]
            assert isinstance(attempt.pending_tracker_actions[0], MoveTicket)
            task = self.rig.daemon._tasks["alpha"]
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            self.tracker.gate = False

        self.run(interrupt())
        if human:
            self.human_move()
        self.restart()

    @precondition(
        lambda self: not self.engine.start_gate and self.tracker.status_of(KEY) == "In Progress"
    )
    @rule()
    def human_move(self) -> None:
        self.clock.advance(timedelta(seconds=1))
        self.tracker.add_issue(KEY, "Blocked", self.clock.now())
        self.human_moved = True

    @precondition(lambda self: not self.engine.start_gate)
    @rule()
    def reconcile(self) -> None:
        async def reconcile() -> None:
            before = self.rig.decided()
            self.clock.advance(timedelta(seconds=1))
            self.rig.daemon.request_reconcile("alpha")
            await until(lambda: self.rig.decided() > before)

        self.run(reconcile())

    @invariant()
    def no_concurrent_attempts(self) -> None:
        active = [
            a
            for a in self.attempts()
            if a.state
            in {
                AttemptState.REQUESTED,
                AttemptState.PREPARING,
                AttemptState.STARTING,
                AttemptState.RUNNING,
                AttemptState.COLLECTING,
            }
        ]
        assert len(active) <= 1

    def teardown(self) -> None:
        if self.engine.start_gate:
            self.launch()

        async def settle() -> None:
            self.engine.release.set()
            await until(lambda: all(a.state != AttemptState.RUNNING for a in self.attempts()))

            async def tick() -> None:
                before = self.rig.decided()
                self.clock.advance(timedelta(seconds=1))
                self.rig.daemon.request_reconcile("alpha")
                await until(lambda: self.rig.decided() > before)

            for _ in range(3):
                await tick()
            assert all(a.state.is_terminal for a in self.attempts())
            assert all(a.pending_tracker_actions == () for a in self.attempts())
            assert self.tracker.status_of(KEY) == (
                "Blocked" if self.human_moved or self.outcome_blocked else "In Review"
            )
            await self.rig.stop()

        self.run(settle())
        self.loop.close()
        self.temp.cleanup()


TestChaos = Chaos.TestCase
TestChaos.settings = settings(max_examples=20, stateful_step_count=10, deadline=None)


def test_skipping_adoption_leaves_the_runner_unfollowed(monkeypatch: pytest.MonkeyPatch) -> None:
    machine = Chaos()
    machine.launch()

    async def skip(*args: object, **kwargs: object) -> None:
        pass

    try:
        machine.engine.follow_entered.clear()
        monkeypatch.setattr("orchestrator.daemon.daemon.adopt_sessions", skip)
        machine.restart()
        assert machine.engine.follow_entered.is_set() is False
        machine.engine.release.set()
        with pytest.raises(TimeoutError):
            machine.run(
                until(lambda: any(a.state == AttemptState.COLLECTING for a in machine.attempts()))
            )
        assert [a.state for a in machine.attempts()] == [AttemptState.RUNNING]
    finally:
        machine.run(machine.rig.stop())
        machine.loop.close()
        machine.temp.cleanup()


@pytest.mark.parametrize("blocked", [False, True], ids=["delivered", "blocked"])
@pytest.mark.parametrize("human", [False, True], ids=["agent", "human"])
def test_a_kill_before_the_outcome_move_replays_or_yields_to_the_human(
    blocked: bool, human: bool
) -> None:
    machine = Chaos()
    machine.launch()
    try:
        machine.end_session(blocked)
        machine.kill_before_outcome_move(human)
    finally:
        machine.teardown()


def test_a_kill_after_the_start_move_resumes_the_ticket() -> None:
    machine = Chaos()
    try:
        machine.kill_before_container()
    finally:
        machine.teardown()
