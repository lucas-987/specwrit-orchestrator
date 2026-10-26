import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptRecord, AttemptState, StopCause
from orchestrator.core.model.decision import Decision, Notify, Severity, StopSession
from orchestrator.core.model.values import Attempt, Milestone, SessionId
from orchestrator.core.ports.engine import ContainerRole, EngineUnavailable
from orchestrator.core.ports.store import NoSuchAttempt
from orchestrator.execution.actor import Actor
from orchestrator.sessions.specs import runner_spec
from support.fakes import FakeEngine, FakeStore, FakeTracker, ManualTime, Stopped
from support.records import ALPHA, ALPHA_11, SESSION, record
from support.sessions import a_request
from support.steps import GRACE, a_steps

OTHER = SessionId("ALPHA-11")


@dataclass
class ObservedStop(FakeEngine):
    """`on_stop` runs when a stop arrives, before it is carried out."""

    on_stop: Callable[[], None] = lambda: None

    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None:
        self.on_stop()
        await super().stop(session, role, grace)


@dataclass
class UnansweringStop(FakeEngine):
    async def stop(self, session: SessionId, role: ContainerRole, grace: timedelta) -> None:
        raise EngineUnavailable("the engine went away")


def fields(entry: logging.LogRecord, *names: str) -> tuple[object, ...]:
    return tuple(getattr(entry, name) for name in names)


def stopping(cause: StopCause = StopCause.TIMEOUT, session: SessionId = SESSION) -> StopSession:
    return StopSession(
        rule="session.stop",
        reason="ALPHA-10-a1 ran 3h",
        session=session,
        attempt=Attempt(1),
        cause=cause,
    )


async def running_engine(engine: FakeEngine) -> FakeEngine:
    await engine.start(runner_spec(a_request()))
    return engine


def actor_of(engine: FakeEngine, store: FakeStore, clock: ManualTime | None = None) -> Actor:
    clock = clock or ManualTime()
    return Actor(
        tracker=FakeTracker(),
        store=store,
        clock=clock,
        sessions=a_steps(engine=engine, store=store, clock=clock),
    )


async def act(actor: Actor, *actions: StopSession | Notify) -> None:
    await actor.act(ALPHA, Decision(actions=actions, phases={}))


def a_running_store(*records: AttemptRecord) -> FakeStore:
    store = FakeStore()
    for one in records or (record(),):
        store.save_attempt(ALPHA, one)
    return store


@pytest.mark.parametrize("cause", [StopCause.TIMEOUT, StopCause.OPERATOR])
async def test_a_stop_records_its_cause_before_the_runner_is_stopped_with_the_grace(
    cause: StopCause,
) -> None:
    store = a_running_store()
    seen: list[tuple[AttemptState, StopCause | None]] = []

    def look() -> None:
        [attempt] = store.attempts(ALPHA)
        seen.append((attempt.state, attempt.stop_cause))

    engine = ObservedStop(on_stop=look)
    await running_engine(engine)

    await act(actor_of(engine, store), stopping(cause))

    assert seen == [(AttemptState.RUNNING, cause)]
    assert engine.stopped == [Stopped(SESSION, ContainerRole.RUNNER, GRACE)]
    assert store.attempts(ALPHA) == (replace(record(), stop_cause=cause),)


async def test_a_stop_of_a_session_whose_container_is_gone_keeps_its_cause_and_logs_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="orchestrator.execution")
    store = a_running_store()

    await act(actor_of(FakeEngine(), store), stopping(StopCause.OPERATOR))

    assert store.attempts(ALPHA) == (replace(record(), stop_cause=StopCause.OPERATOR),)
    [gone] = [r for r in caplog.records if r.getMessage() == "session.stop_container_gone"]
    assert (gone.levelno, gone.__dict__["event"]) == (
        logging.WARNING,
        "session.stop_container_gone",
    )
    assert tuple(gone.__dict__[name] for name in ("project", "session", "attempt", "cause")) == (
        "alpha",
        "ALPHA-10",
        "1",
        "operator",
    )


async def test_a_stop_the_engine_does_not_answer_keeps_its_cause_and_the_next_action_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="orchestrator.execution")
    store = a_running_store()
    told = Notify(
        rule="session.timed_out",
        reason="stopped",
        event="session.timed_out",
        severity=Severity.CRITICAL,
        subject="alpha:ALPHA-10",
        one_time=False,
    )

    await act(actor_of(UnansweringStop(), store), stopping(), told)

    assert store.attempts(ALPHA) == (replace(record(), stop_cause=StopCause.TIMEOUT),)
    assert [entry.event for entry in store.unsent()] == ["session.timed_out"]
    [failed] = [r for r in caplog.records if r.getMessage() == "session.stop_failed"]
    assert (
        failed.levelno,
        fields(failed, "event", "project", "session", "attempt", "cause", "error"),
    ) == (
        logging.WARNING,
        ("session.stop_failed", "alpha", "ALPHA-10", "1", "timeout", "the engine went away"),
    )


async def test_a_stop_of_an_attempt_the_store_does_not_hold_stops_nothing() -> None:
    engine = await running_engine(FakeEngine())

    with pytest.raises(NoSuchAttempt) as refused:
        await act(actor_of(engine, FakeStore()), stopping())

    assert str(refused.value) == "no attempt 1 of the session ALPHA-10"
    assert engine.stopped == []


async def test_a_stop_changes_only_the_attempt_it_names() -> None:
    other = record(session=OTHER, ticket=ALPHA_11, milestone=Milestone("M2"))
    store = a_running_store(record(), other)
    engine = await running_engine(FakeEngine())

    await act(actor_of(engine, store), stopping())

    assert store.attempts(ALPHA) == (replace(record(), stop_cause=StopCause.TIMEOUT), other)
