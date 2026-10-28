"""The usage limit read at collection reaches the next reconcile through a reopened store."""

import dataclasses
from datetime import UTC, datetime, timedelta
from pathlib import Path

from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.decision import PauseProject
from orchestrator.core.model.output import UsageLimitNotice
from orchestrator.core.ports.engine import ContainerRole
from orchestrator.core.rules.decide import decide
from orchestrator.parsers import ParserSettings
from orchestrator.redaction import Redactor
from orchestrator.sessions.collector import SessionCollector
from orchestrator.sessions.files import SessionFiles
from support.collecting import GRACE, STREAM_JSON, spec_of
from support.configs import a_project_config
from support.fakes import FakeClock, FakeEngine
from support.histories import session_of_alpha_10
from support.stream_lines import rate_limit

RESET = datetime(2026, 10, 15, 17, 10, tzinfo=UTC)
NO_REDACTION = Redactor(frozenset(), ())


async def test_a_usage_limit_collected_before_the_store_was_reopened_pauses_the_project(
    tmp_path: Path,
) -> None:
    snapshot = session_of_alpha_10().ran_for(timedelta(hours=1)).collecting().build()
    running = dataclasses.replace(
        snapshot.attempts[0], state=AttemptState.RUNNING, exit_code=None, ended_at=None
    )
    engine = FakeEngine(
        output=[rate_limit("rejected", int(RESET.timestamp()), limit_type="five_hour")],
        exit_code=1,
    )
    await engine.start(spec_of(ContainerRole.RUNNER))
    first = open_store(tmp_path / "state")
    store = SqliteStore(first, NO_REDACTION, FakeClock())
    store.save_attempt(snapshot.project, running)
    collector = SessionCollector(
        engine,
        store,
        FakeClock(snapshot.now),
        SessionFiles(tmp_path / "files", NO_REDACTION),
        stop_grace=GRACE,
        profiles=STREAM_JSON,
        parser_settings=ParserSettings(),
    )
    await collector.collect(snapshot.project, running)
    first.close()

    second = open_store(tmp_path / "state")
    try:
        [stored] = SqliteStore(second, NO_REDACTION, FakeClock()).attempts(snapshot.project)
    finally:
        second.close()

    assert stored.output is not None
    assert stored.output.usage_limit == UsageLimitNotice(
        message="rate limit rejected: five_hour", reset_at=RESET
    )
    actions = decide(dataclasses.replace(snapshot, attempts=(stored,)), a_project_config()).actions
    assert [a.until for a in actions if isinstance(a, PauseProject)] == [RESET]
