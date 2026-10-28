import dataclasses
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from orchestrator.core.model.attempts import AttemptRecord, AttemptState, Situation, StopCause
from orchestrator.core.model.values import Attempt
from orchestrator.core.ports.engine import (
    Container,
    ContainerRole,
    ContainerSpec,
    EngineUnavailable,
    NoSuchContainer,
)
from orchestrator.core.ports.store import AttemptTransition, NoSuchAttempt
from orchestrator.redaction import Redactor
from orchestrator.sessions.collector import SessionCollector
from orchestrator.sessions.files import SessionFiles
from support.fakes import FakeClock, FakeEngine, FakeStore, Stopped
from support.records import ALPHA, NOW, SESSION, record

GRACE = timedelta(seconds=30)
LATER = datetime(2026, 10, 15, 14, 30, tzinfo=UTC)
SECRET = "s3cret-token"
NO_REDACTION = Redactor(frozenset(), ())
DIRECTORY = Path("sessions") / "ALPHA-10-a1"
THREE_LINES = [
    "2026-10-15T14:00:00.000000001Z line one",
    "2026-10-15T14:00:01.000000002Z line two",
    "2026-10-15T14:00:02.000000003Z line three",
]


def spec_of(role: ContainerRole) -> ContainerSpec:
    return ContainerSpec(
        container=Container(
            session=SESSION,
            attempt=Attempt(1),
            project=ALPHA,
            situation=Situation.START_TICKET,
            role=role,
        ),
        image="agent-runner",
        argv=("claude", "-p"),
    )


@dataclass
class Setup:
    engine: FakeEngine
    store: FakeStore
    state_dir: Path
    collector: SessionCollector
    running: AttemptRecord

    async def collect(self) -> AttemptRecord:
        return await self.collector.collect(ALPHA, self.running)

    def read(self, name: str) -> str:
        return (self.state_dir / DIRECTORY / name).read_text()


async def a_session(
    tmp_path: Path,
    engine: FakeEngine | None = None,
    sidecar: bool = True,
    redactor: Redactor = NO_REDACTION,
) -> Setup:
    engine = engine or FakeEngine(output=THREE_LINES)
    store = FakeStore()
    running = record(state=AttemptState.RUNNING)
    store.save_attempt(ALPHA, running)
    store.record_transition(SESSION, Attempt(1), AttemptState.RUNNING, NOW, "runner started")
    if sidecar:
        await engine.start(spec_of(ContainerRole.SIDECAR))
    await engine.start(spec_of(ContainerRole.RUNNER))
    collector = SessionCollector(
        engine, store, FakeClock(LATER), SessionFiles(tmp_path, redactor), stop_grace=GRACE
    )
    return Setup(engine, store, tmp_path, collector, running)


async def test_the_output_and_the_exit_code_are_kept(tmp_path: Path) -> None:
    session = await a_session(tmp_path, FakeEngine(output=THREE_LINES, exit_code=3))

    await session.collect()

    assert session.read("output.log") == "".join(f"{line}\n" for line in THREE_LINES)
    assert session.read("exit") == "3\n"


async def test_a_runner_that_printed_nothing_leaves_an_empty_output_and_its_exit_code(
    tmp_path: Path,
) -> None:
    session = await a_session(tmp_path, FakeEngine(exit_code=0))

    await session.collect()

    assert (session.read("output.log"), session.read("exit")) == ("", "0\n")


async def test_the_attempt_moves_to_collecting_with_its_exit_code_and_end_time(
    tmp_path: Path,
) -> None:
    session = await a_session(tmp_path, FakeEngine(exit_code=3))

    collected = await session.collect()

    expected = dataclasses.replace(
        session.running, state=AttemptState.COLLECTING, exit_code=3, ended_at=LATER
    )
    assert collected == expected
    assert session.store.attempts(ALPHA) == (expected,)
    assert session.store.transitions(SESSION, Attempt(1)) == (
        AttemptTransition(
            attempt_id="ALPHA-10-a1",
            seq=1,
            from_state=None,
            to_state=AttemptState.RUNNING,
            at=NOW,
            reason="runner started",
        ),
        AttemptTransition(
            attempt_id="ALPHA-10-a1",
            seq=2,
            from_state=AttemptState.RUNNING,
            to_state=AttemptState.COLLECTING,
            at=LATER,
            reason="container exited",
        ),
    )


async def test_a_stop_cause_written_since_the_follow_began_is_kept_when_the_attempt_is_collected(
    tmp_path: Path,
) -> None:
    session = await a_session(tmp_path)
    session.store.save_attempt(
        ALPHA, dataclasses.replace(session.running, stop_cause=StopCause.TIMEOUT)
    )

    collected = await session.collect()

    expected = dataclasses.replace(
        session.running,
        state=AttemptState.COLLECTING,
        exit_code=0,
        ended_at=LATER,
        stop_cause=StopCause.TIMEOUT,
    )
    assert collected == expected
    assert session.store.attempts(ALPHA) == (expected,)


async def test_an_attempt_the_store_does_not_hold_is_not_collected(tmp_path: Path) -> None:
    session = await a_session(tmp_path)
    session.store = FakeStore()
    session.collector = SessionCollector(
        session.engine,
        session.store,
        FakeClock(LATER),
        SessionFiles(tmp_path, NO_REDACTION),
        stop_grace=GRACE,
    )

    with pytest.raises(NoSuchAttempt) as refused:
        await session.collect()

    assert (refused.value.session, refused.value.attempt) == (SESSION, Attempt(1))

    assert session.store.attempts(ALPHA) == ()


async def test_the_meta_describes_the_collected_attempt(tmp_path: Path) -> None:
    session = await a_session(tmp_path, FakeEngine(exit_code=3))

    await session.collect()

    assert json.loads(session.read("meta.json")) == {
        "session": "ALPHA-10",
        "attempt": 1,
        "ticket": "ALPHA-10",
        "milestone": "M1",
        "situation": "start_ticket",
        "state": "collecting",
        "profile": "work",
        "image": "agent-runner",
        "argv": ["claude", "-p"],
        "requested_at": NOW.isoformat(),
        "started_at": None,
        "ended_at": LATER.isoformat(),
        "exit_code": 3,
        "outcome_reason": None,
        "container_id": None,
        "sidecar_id": None,
    }


async def test_the_runner_is_removed_before_the_sidecar_is_stopped(tmp_path: Path) -> None:
    session = await a_session(tmp_path)

    await session.collect()

    assert session.engine.calls == [
        "start sidecar",
        "start runner",
        "follow runner",
        "wait runner",
        "remove runner",
        "stop sidecar",
    ]
    assert session.engine.removed == [(SESSION, ContainerRole.RUNNER)]
    assert session.engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]
    assert await session.engine.containers() == []


async def test_a_session_without_a_sidecar_is_collected(tmp_path: Path) -> None:
    session = await a_session(tmp_path, sidecar=False)

    collected = await session.collect()

    assert collected.state is AttemptState.COLLECTING
    assert session.engine.calls[-2:] == ["remove runner", "stop sidecar"]
    assert await session.engine.containers() == []


async def test_a_secret_in_the_output_and_in_the_meta_is_written_redacted(
    tmp_path: Path,
) -> None:
    session = await a_session(
        tmp_path,
        FakeEngine(output=[f"2026-10-15T14:00:00Z key {SECRET}"]),
        redactor=Redactor(frozenset({SECRET}), ()),
    )
    session.store.save_attempt(
        ALPHA, dataclasses.replace(session.running, argv=("run", f"--token={SECRET}"))
    )

    await session.collector.collect(ALPHA, session.store.attempts(ALPHA)[0])

    assert session.read("output.log") == "2026-10-15T14:00:00Z key [redacted]\n"
    assert json.loads(session.read("meta.json"))["argv"] == ["run", "--token=[redacted]"]


@dataclass
class FollowCutShort(FakeEngine):
    """The engine stops answering after the first line."""

    async def follow(
        self,
        session: object,
        role: ContainerRole,
        on_line: Callable[[str], None],
        since: datetime | None = None,
    ) -> None:
        on_line(self.output[0])
        raise EngineUnavailable("the engine went away")


async def test_a_follow_the_engine_cuts_short_keeps_the_lines_and_changes_nothing_else(
    tmp_path: Path,
) -> None:
    session = await a_session(tmp_path, FollowCutShort(output=THREE_LINES))

    with pytest.raises(EngineUnavailable, match="the engine went away"):
        await session.collect()

    assert session.read("output.log") == f"{THREE_LINES[0]}\n"
    assert not (session.state_dir / DIRECTORY / "exit").exists()
    assert session.store.attempts(ALPHA) == (session.running,)
    assert session.engine.removed == []
    assert session.engine.stopped == []


@dataclass
class RunnerAlreadyGone(FakeEngine):
    async def remove(self, session: object, role: ContainerRole) -> None:
        raise NoSuchContainer(SESSION, role)


async def test_a_runner_that_cannot_be_removed_still_has_the_sidecar_stopped(
    tmp_path: Path,
) -> None:
    session = await a_session(tmp_path, RunnerAlreadyGone(output=THREE_LINES))

    with pytest.raises(NoSuchContainer):
        await session.collect()

    assert session.store.attempts(ALPHA) == (
        dataclasses.replace(
            session.running, state=AttemptState.COLLECTING, exit_code=0, ended_at=LATER
        ),
    )
    assert session.read("exit") == "0\n"
    assert session.engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]


@dataclass
class BothRemovalsFail(FakeEngine):
    attempted: list[str] = field(default_factory=list)

    async def remove(self, session: object, role: ContainerRole) -> None:
        self.attempted.append("remove runner")
        raise EngineUnavailable("runner removal failed")

    async def stop(self, session: object, role: ContainerRole, grace: timedelta) -> None:
        self.attempted.append("stop sidecar")
        raise EngineUnavailable("sidecar stop failed")


async def test_when_both_removals_fail_the_first_error_is_raised(tmp_path: Path) -> None:
    engine = BothRemovalsFail(output=THREE_LINES)
    session = await a_session(tmp_path, engine)

    with pytest.raises(EngineUnavailable, match=r"^runner removal failed$"):
        await session.collect()

    assert engine.attempted == ["remove runner", "stop sidecar"]


async def test_the_second_error_dropped_when_both_removals_fail_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    session = await a_session(tmp_path, BothRemovalsFail(output=THREE_LINES))

    with pytest.raises(EngineUnavailable):
        await session.collect()

    [record] = [r for r in caplog.records if r.name == "orchestrator.sessions.collector"]
    assert (record.levelno, record.getMessage()) == (logging.WARNING, "collection.removal_failed")
    assert (record.__dict__["event"], record.__dict__["session"]) == (
        "collection.removal_failed",
        "ALPHA-10",
    )
    assert record.exc_info is not None
    assert (record.exc_info[0], str(record.exc_info[1])) == (
        EngineUnavailable,
        "sidecar stop failed",
    )


async def test_a_single_failing_removal_logs_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    session = await a_session(tmp_path, RunnerAlreadyGone(output=THREE_LINES))

    with pytest.raises(NoSuchContainer):
        await session.collect()

    assert [r for r in caplog.records if r.name == "orchestrator.sessions.collector"] == []


@dataclass
class WaitFails(FakeEngine):
    async def wait(self, session: object, role: ContainerRole) -> int:
        raise NoSuchContainer(SESSION, role)


async def test_a_wait_that_fails_after_the_follow_changes_nothing_else(tmp_path: Path) -> None:
    session = await a_session(tmp_path, WaitFails(output=THREE_LINES))

    with pytest.raises(NoSuchContainer):
        await session.collect()

    assert session.read("output.log") == "".join(f"{line}\n" for line in THREE_LINES)
    assert not (session.state_dir / DIRECTORY / "exit").exists()
    assert session.store.attempts(ALPHA) == (session.running,)
    assert session.engine.removed == []
    assert session.engine.stopped == []


@dataclass
class SidecarAlreadyGone(FakeEngine):
    async def stop(self, session: object, role: ContainerRole, grace: timedelta) -> None:
        raise NoSuchContainer(SESSION, role)


async def test_a_sidecar_already_gone_does_not_fail_the_collection(tmp_path: Path) -> None:
    session = await a_session(tmp_path, SidecarAlreadyGone(output=THREE_LINES))

    collected = await session.collect()

    assert collected.state is AttemptState.COLLECTING
    assert session.engine.removed == [(SESSION, ContainerRole.RUNNER)]


@dataclass
class SidecarStopFails(FakeEngine):
    async def stop(self, session: object, role: ContainerRole, grace: timedelta) -> None:
        raise EngineUnavailable("the engine went away")


async def test_a_sidecar_that_cannot_be_stopped_is_reported_after_the_attempt_is_recorded(
    tmp_path: Path,
) -> None:
    session = await a_session(tmp_path, SidecarStopFails(output=THREE_LINES))

    with pytest.raises(EngineUnavailable):
        await session.collect()

    assert [r.state for r in session.store.attempts(ALPHA)] == [AttemptState.COLLECTING]
