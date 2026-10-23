"""What running `reconcile-once` in the test process takes: a configuration file, the peers
behind their ports and a shell with a manual clock."""

from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.config import Config
from orchestrator.core.model.snapshot import Ticket
from orchestrator.core.model.values import Milestone, ProjectId, TicketKey
from orchestrator.core.model.workflow import WorkflowState
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import DecisionEntry
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.reconcile.peers import Peers
from orchestrator.reconcile.shell import Shell
from orchestrator.redaction import Redactor
from support.fakes import FakeCodeHost, FakeEngine, FakeTracker, ManualTime

ALPHA = ProjectId("alpha")
READY_SINCE = datetime(2026, 10, 14, 9, 0, tzinfo=UTC)


def config_file(tmp_path: Path, minimal_toml: str, extra: str = "") -> Path:
    """The minimal configuration with its state directory under `tmp_path/state`."""
    path = tmp_path / "config.toml"
    path.write_text(
        f'{minimal_toml}\n[orchestrator]\nstate_dir = "{tmp_path / "state"}"\n{extra}',
        encoding="utf-8",
    )
    return path


def state_dir(tmp_path: Path) -> Path:
    return tmp_path / "state"


def a_ticket(key: str, state: WorkflowState, status: str) -> Ticket:
    return Ticket(
        key=TicketKey(key),
        state=state,
        status=status,
        dependencies=(),
        rank="0001",
        state_entered_at=READY_SINCE,
    )


def with_ready_ticket(tracker: FakeTracker) -> None:
    """The milestone M1 of ALPHA, whose only ticket ALPHA-10 is ready."""
    tracker.add_issue(TicketKey("ALPHA-10"), "Ready", READY_SINCE)
    tracker.milestones_of = {
        "ALPHA": [
            TrackedMilestone(
                key=Milestone("M1"),
                issue=TicketKey("ALPHA-900"),
                tickets=(a_ticket("ALPHA-10", WorkflowState.READY_TO_PICK, "Ready"),),
            )
        ]
    }


def a_shell(
    peers: Peers,
    *,
    clock: ManualTime | None = None,
    environ: Mapping[str, str] | None = None,
) -> Shell:
    time = clock or ManualTime()

    @asynccontextmanager
    async def connect(
        config: Config, project: str, environ: Mapping[str, str], clock: Clock
    ) -> AsyncIterator[Peers]:
        yield peers

    return Shell(
        environ=environ or {},
        clock=time,
        sleep=time.sleep,
        connect=connect,
        new_id=lambda: "d-1",
    )


def fake_peers(
    tracker: FakeTracker | None = None,
    engine: FakeEngine | None = None,
    code_host: FakeCodeHost | None = None,
) -> Peers:
    return Peers(
        tracker=tracker or FakeTracker(),
        engine=engine or FakeEngine(),
        code_host=code_host or FakeCodeHost(),
    )


def journal(tmp_path: Path) -> tuple[DecisionEntry, ...]:
    """The decisions of `alpha` in the store left under `tmp_path`."""
    with opened_store(tmp_path) as store:
        return store.decisions(ALPHA)


@contextmanager
def opened_store(tmp_path: Path) -> Iterator[SqliteStore]:
    conn = open_store(state_dir(tmp_path))
    try:
        yield SqliteStore(conn, Redactor(frozenset(), ()), ManualTime())
    finally:
        conn.close()
