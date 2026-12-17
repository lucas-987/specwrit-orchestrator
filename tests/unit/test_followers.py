import asyncio
import logging
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.core.model.attempts import AttemptRecord, AttemptState
from orchestrator.core.model.values import ProjectId
from orchestrator.execution.followers import SessionFollowers
from orchestrator.parsers import ParserSettings
from orchestrator.sessions.collector import SessionCollector
from orchestrator.sessions.files import SessionFiles
from support.collecting import GRACE, NO_REDACTION, PLAIN
from support.daemon import events, until
from support.fakes import FakeClock, FakeEngine, FakeStore
from support.records import ALPHA, record

RUNNING = record(1, state=AttemptState.RUNNING)


class StubCollector(SessionCollector):
    """Collects nothing: notes what it was asked, then waits for `release` or fails."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(
            FakeEngine(),
            FakeStore(),
            FakeClock(),
            SessionFiles(tmp_path, NO_REDACTION),
            stop_grace=GRACE,
            profiles=PLAIN,
            parser_settings=ParserSettings(),
        )
        self.asked: list[tuple[ProjectId, AttemptRecord, timedelta | None, timedelta | None]] = []
        self.release = asyncio.Event()
        self.cancelled = False
        self.failure: Exception | None = None

    async def collect(
        self,
        project: ProjectId,
        running: AttemptRecord,
        *,
        sidecar_ready_duration: timedelta | None,
        queue_wait: timedelta | None = None,
    ) -> AttemptRecord:
        self.asked.append((project, running, sidecar_ready_duration, queue_wait))
        if self.failure is not None:
            raise self.failure
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return running


@pytest.fixture(autouse=True)
def capture_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="orchestrator")


async def test_a_session_handed_over_is_collected_with_what_the_caller_knows_of_it(
    tmp_path: Path,
) -> None:
    collector = StubCollector(tmp_path)
    followers = SessionFollowers(collector)

    followers.follow(
        ALPHA, RUNNING, sidecar_ready=timedelta(seconds=7), queue_wait=timedelta(minutes=2)
    )
    await until(lambda: collector.asked != [])

    assert collector.asked == [(ALPHA, RUNNING, timedelta(seconds=7), timedelta(minutes=2))]
    collector.release.set()
    await followers.wait_until_collected()


async def test_a_session_handed_over_with_nothing_known_is_collected_without_durations(
    tmp_path: Path,
) -> None:
    collector = StubCollector(tmp_path)
    followers = SessionFollowers(collector)

    followers.follow(ALPHA, RUNNING)
    await until(lambda: collector.asked != [])

    assert collector.asked == [(ALPHA, RUNNING, None, None)]
    collector.release.set()
    await followers.wait_until_collected()


async def test_a_session_is_followed_until_it_is_collected(tmp_path: Path) -> None:
    collector = StubCollector(tmp_path)
    followers = SessionFollowers(collector)
    assert followers.is_following() is False

    followers.follow(ALPHA, RUNNING)
    assert followers.is_following() is True
    collector.release.set()
    await followers.wait_until_collected()
    await until(lambda: not followers.is_following())


async def test_letting_go_cancels_the_collections_and_leaves_the_runners_alone(
    tmp_path: Path,
) -> None:
    collector = StubCollector(tmp_path)
    followers = SessionFollowers(collector)
    followers.follow(ALPHA, RUNNING)
    await until(lambda: collector.asked != [])

    await followers.abandon_followers()

    assert (collector.cancelled, followers.is_following()) == (True, False)


async def test_a_collection_that_raises_is_logged_and_does_not_stop_the_others(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    collector = StubCollector(tmp_path)
    collector.failure = RuntimeError("boom")
    followers = SessionFollowers(collector)

    followers.follow(ALPHA, RUNNING)
    await followers.wait_until_collected()

    assert events(caplog, "session.follow_failed") == [
        {
            "level": "warning",
            "event": "session.follow_failed",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "traceback": True,
        }
    ]
