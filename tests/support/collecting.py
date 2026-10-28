"""A session ready to be collected: a runner running in a fake engine, its record in a store."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from orchestrator.config.model import Profile
from orchestrator.core.model.attempts import AttemptRecord, AttemptState, Situation
from orchestrator.core.model.values import Attempt
from orchestrator.core.ports.engine import Container, ContainerRole, ContainerSpec
from orchestrator.parsers import ParserSettings
from orchestrator.redaction import Redactor
from orchestrator.sessions.collector import SessionCollector
from orchestrator.sessions.files import SessionFiles
from support.fakes import FakeClock, FakeEngine, FakeStore
from support.records import ALPHA, NOW, SESSION, record
from support.sessions import a_profile

GRACE = timedelta(seconds=30)
LATER = datetime(2026, 10, 15, 14, 30, tzinfo=UTC)
NO_REDACTION = Redactor(frozenset(), ())
DIRECTORY = Path("sessions") / "ALPHA-10-a1"
THREE_LINES = [
    "2026-10-15T14:00:00.000000001Z line one",
    "2026-10-15T14:00:01.000000002Z line two",
    "2026-10-15T14:00:02.000000003Z line three",
]
PLAIN = {"work": a_profile(output_format="plain")}
STREAM_JSON = {"work": a_profile(output_format="claude-stream-json")}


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

    async def collect(
        self, sidecar_ready: timedelta | None = None, queue_wait: timedelta | None = None
    ) -> AttemptRecord:
        return await self.collector.collect(
            ALPHA, self.running, sidecar_ready_duration=sidecar_ready, queue_wait=queue_wait
        )

    def read(self, name: str) -> str:
        return (self.state_dir / DIRECTORY / name).read_text()


async def a_session(
    tmp_path: Path,
    engine: FakeEngine | None = None,
    sidecar: bool = True,
    redactor: Redactor = NO_REDACTION,
    profiles: Mapping[str, Profile] | None = None,
    parser_settings: ParserSettings | None = None,
    attempt: AttemptRecord | None = None,
    collected_at: datetime = LATER,
) -> Setup:
    """The attempt is `attempt` or else a `RUNNING` one with the profile `work`, which has the
    output format `plain` unless `profiles` says otherwise; the collection happens at
    `collected_at`."""
    engine = engine or FakeEngine(output=THREE_LINES)
    store = FakeStore()
    running = attempt or record(state=AttemptState.RUNNING)
    store.save_attempt(ALPHA, running)
    store.record_transition(SESSION, Attempt(1), AttemptState.RUNNING, NOW, "runner started")
    if sidecar:
        await engine.start(spec_of(ContainerRole.SIDECAR))
    await engine.start(spec_of(ContainerRole.RUNNER))
    collector = SessionCollector(
        engine,
        store,
        FakeClock(collected_at),
        SessionFiles(tmp_path, redactor),
        stop_grace=GRACE,
        profiles=PLAIN if profiles is None else profiles,
        parser_settings=parser_settings or ParserSettings(),
    )
    return Setup(engine, store, tmp_path, collector, running)
