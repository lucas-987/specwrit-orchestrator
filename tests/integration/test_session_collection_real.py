import dataclasses
import json
import os
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.adapters.engine_docker.cli import DockerCli
from orchestrator.adapters.engine_docker.engine import DockerEngine
from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.config.model import Profile
from orchestrator.core.model.attempts import AttemptRecord, AttemptState, Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import Container, ContainerRole, ContainerSpec
from orchestrator.core.session.preparation import MaintenanceStep
from orchestrator.parsers import ParserSettings
from orchestrator.redaction import Redactor
from orchestrator.sessions.collector import SessionCollector
from orchestrator.sessions.files import SessionFiles
from orchestrator.sessions.maintenance import MaintenanceRunner
from support.docker_engine import (
    build_image,
    build_server_image,
    docker,
    engine_answers,
    names_left,
    unique_session,
    unreachable_engine,
)
from support.fakes import FakeClock
from support.records import record

pytestmark = [pytest.mark.slow, pytest.mark.timeout(300)]

ALPHA = ProjectId("alpha")
TIMESTAMP = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+Z"


@pytest.fixture(scope="module")
def images() -> tuple[str, str]:
    if not engine_answers():
        unreachable_engine(os.environ)
    return build_image(), build_server_image()


@pytest.fixture
def session() -> Iterator[SessionId]:
    session = SessionId(unique_session())
    yield session
    for role in ContainerRole:
        docker("rm", "-f", f"{role}-{session}")


@dataclass
class Collection:
    session: SessionId
    engine: DockerEngine
    conn: sqlite3.Connection
    state_dir: Path
    running: AttemptRecord
    collector: SessionCollector

    @property
    def directory(self) -> Path:
        return self.state_dir / "sessions" / f"{self.session}-a1"

    def containers_left(self) -> str:
        return names_left(self.session)


@pytest.fixture
def collection(session: SessionId, tmp_path: Path) -> Iterator[Collection]:
    conn = open_store(tmp_path / "state")
    redactor = Redactor(frozenset(), ())
    store = SqliteStore(conn, redactor, FakeClock())
    running = record(session=session, state=AttemptState.RUNNING)
    store.save_attempt(ALPHA, running)
    engine = DockerEngine(DockerCli())
    collector = SessionCollector(
        engine,
        store,
        FakeClock(),
        SessionFiles(tmp_path / "state", redactor),
        stop_grace=timedelta(seconds=1),
        profiles={"work": Profile(image="agent-runner")},
        parser_settings=ParserSettings(),
    )
    yield Collection(session, engine, conn, tmp_path / "state", running, collector)
    conn.close()


def spec_of(
    session: SessionId,
    image: str,
    argv: tuple[str, ...] = (),
    *,
    role: ContainerRole = ContainerRole.RUNNER,
    env: dict[str, str] | None = None,
) -> ContainerSpec:
    return ContainerSpec(
        container=Container(
            session=session,
            attempt=Attempt(1),
            project=ALPHA,
            situation=Situation.START_TICKET,
            role=role,
        ),
        image=image,
        argv=argv,
        env=env or {},
    )


def lines_of(path: Path) -> list[str]:
    return path.read_text().splitlines()


def without_timestamps(lines: list[str]) -> list[str]:
    stamped = [re.fullmatch(rf"({TIMESTAMP}) (.*)", line) for line in lines]
    assert None not in stamped, lines
    return [found.group(2) for found in stamped if found]


@pytest.mark.scenario("M2-S05")
async def test_the_output_and_the_exit_code_are_kept_after_the_containers_are_gone(
    collection: Collection, images: tuple[str, str]
) -> None:
    """The output and the exit code are kept after the containers are gone."""
    runner_image, server_image = images
    session = collection.session
    await collection.engine.start(spec_of(session, server_image, role=ContainerRole.SIDECAR))
    await collection.engine.start(spec_of(session, runner_image))

    await collection.collector.collect(ALPHA, collection.running, sidecar_ready_duration=None)

    assert without_timestamps(lines_of(collection.directory / "output.log")) == [
        "line one",
        "line two",
        "line three",
    ]
    assert (collection.directory / "exit").read_text() == "0\n"
    assert collection.containers_left() == ""


async def test_a_runner_exiting_with_3_gives_an_exit_file_holding_3(
    collection: Collection, images: tuple[str, str]
) -> None:
    await collection.engine.start(spec_of(collection.session, images[0], env={"EXIT_CODE": "3"}))

    await collection.collector.collect(ALPHA, collection.running, sidecar_ready_duration=None)

    assert (collection.directory / "exit").read_text() == "3\n"


async def test_a_runner_printing_no_line_gives_an_empty_output_and_its_exit_code(
    collection: Collection, images: tuple[str, str]
) -> None:
    await collection.engine.start(spec_of(collection.session, images[0], ("sh", "-c", "exit 4")))

    await collection.collector.collect(ALPHA, collection.running, sidecar_ready_duration=None)

    assert (
        (collection.directory / "output.log").read_bytes(),
        (collection.directory / "exit").read_text(),
    ) == (
        b"",
        "4\n",
    )


async def test_the_output_on_the_error_stream_is_kept_too_with_its_timestamp(
    collection: Collection, images: tuple[str, str]
) -> None:
    script = "echo on-out; sleep 1; echo on-err >&2"
    await collection.engine.start(spec_of(collection.session, images[0], ("sh", "-c", script)))

    await collection.collector.collect(ALPHA, collection.running, sidecar_ready_duration=None)

    lines = lines_of(collection.directory / "output.log")
    assert without_timestamps(lines) == ["on-out", "on-err"]
    assert lines[0].split(" ")[0] < lines[1].split(" ")[0]


async def test_after_collection_the_store_holds_the_attempt_collecting_and_the_meta_describes_it(
    collection: Collection, images: tuple[str, str]
) -> None:
    await collection.engine.start(spec_of(collection.session, images[0], env={"EXIT_CODE": "3"}))

    await collection.collector.collect(ALPHA, collection.running, sidecar_ready_duration=None)

    [stored] = SqliteStore(collection.conn, Redactor(frozenset(), ()), FakeClock()).attempts(ALPHA)
    ended_at = FakeClock().now()
    expected = dataclasses.replace(
        collection.running, state=AttemptState.COLLECTING, exit_code=3, ended_at=ended_at
    )
    assert stored == expected
    assert json.loads((collection.directory / "meta.json").read_text()) == {
        "session": str(collection.session),
        "attempt": 1,
        "ticket": "ALPHA-10",
        "milestone": "M1",
        "situation": "start_ticket",
        "state": "collecting",
        "profile": "work",
        "image": "agent-runner",
        "argv": ["claude", "-p"],
        "requested_at": collection.running.requested_at.isoformat(),
        "started_at": None,
        "ended_at": ended_at.isoformat(),
        "exit_code": 3,
        "outcome_reason": None,
        "container_id": None,
        "sidecar_id": None,
    }


async def test_a_maintenance_container_exiting_with_1_answers_1_and_keeps_its_output(
    collection: Collection, images: tuple[str, str]
) -> None:
    script = "echo saved; echo trouble >&2; exit 1"
    spec = spec_of(
        collection.session, images[0], ("sh", "-c", script), role=ContainerRole.MAINTENANCE
    )
    runner = MaintenanceRunner(
        collection.engine, SessionFiles(collection.state_dir, Redactor(frozenset(), ()))
    )

    code = await runner.run(
        collection.session,
        Attempt(1),
        MaintenanceStep("save-partial-state", "save-partial-state.log"),
        spec,
    )

    assert code == 1
    assert (collection.directory / "save-partial-state.log").read_text() == "saved\ntrouble\n"
