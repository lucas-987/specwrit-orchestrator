import logging
import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from orchestrator.adapters.engine_docker.cli import DockerCli
from orchestrator.adapters.engine_docker.engine import DockerEngine
from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.decision import Decision
from orchestrator.core.model.values import SessionId
from orchestrator.core.ports.engine import ContainerRole
from orchestrator.execution.actor import Actor
from orchestrator.redaction import Redactor
from support.docker_engine import (
    build_image,
    docker,
    engine_answers,
    unique_session,
    unreachable_engine,
)
from support.fakes import FakeTracker, ManualTime
from support.records import ALPHA, ALPHA_10, NOW
from support.sessions import a_profile, a_runner, a_start
from support.steps import a_steps

pytestmark = [pytest.mark.slow, pytest.mark.timeout(300)]

SECRET = "abc123"


@pytest.fixture(scope="module")
def image() -> str:
    if not engine_answers():
        unreachable_engine(os.environ)
    return build_image()


@pytest.fixture
def session() -> Iterator[SessionId]:
    session = SessionId(unique_session())
    yield session
    for role in ContainerRole:
        docker("rm", "-f", f"{role}-{session}")


@pytest.mark.scenario("M2-S07")
async def test_runner_secrets_are_passed_by_file_and_never_recorded(
    image: str, session: SessionId, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Runner secrets are passed by file and never recorded."""
    caplog.set_level(logging.DEBUG)
    env_file = tmp_path / "runner.env"
    env_file.write_text(f"TOKEN={SECRET}\n", encoding="utf-8")
    state_dir = tmp_path / "state"
    conn = open_store(state_dir)
    clock = ManualTime()
    store = SqliteStore(conn, Redactor(frozenset(), ()), clock)
    tracker = FakeTracker()
    tracker.add_issue(ALPHA_10, "In Progress", NOW)
    steps = a_steps(
        engine=DockerEngine(DockerCli()),
        store=store,
        clock=clock,
        tracker=tracker,
        runner=a_runner(profiles={"implement": a_profile(image=image, env_file=env_file)}),
        state_dir=state_dir,
    )
    start = a_start(
        session=session,
        argv=("sh", "-c", 'test -n "$TOKEN" && echo "TOKEN received"'),
    )

    await Actor(tracker=tracker, store=store, clock=clock, sessions=steps).act(
        ALPHA, Decision(actions=(start,), phases={})
    )
    await steps.wait_until_collected()

    [attempt] = store.attempts(ALPHA)
    assert attempt.state is AttemptState.COLLECTING
    directory = state_dir / "sessions" / f"{session}-a1"
    lines = (directory / "output.log").read_text(encoding="utf-8").splitlines()
    assert [re.sub(r"^\S+ ", "", line) for line in lines] == ["TOKEN received"]
    transitions = [
        r.__dict__["to"] for r in caplog.records if r.getMessage() == "session.transition"
    ]
    assert transitions == ["requested", "preparing", "starting", "running"]
    written = {
        "the attempt record": repr(attempt),
        "the database": "\n".join(conn.iterdump()),
        "the orchestrator log": caplog.text,
        **{
            f"the file {path.name}": path.read_text(encoding="utf-8")
            for path in directory.iterdir()
        },
    }
    assert [name for name, text in written.items() if SECRET in text] == []
    conn.close()
