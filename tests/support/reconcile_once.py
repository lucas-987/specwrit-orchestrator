"""What running `reconcile-once` in the test process takes: a configuration file, the peers
behind their ports and a shell with a manual clock."""

import json
import tomllib
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.config import Config
from orchestrator.core.model.snapshot import Ticket
from orchestrator.core.model.values import Milestone, ProjectId, TicketKey
from orchestrator.core.model.workflow import WorkflowState
from orchestrator.core.ports.engine import ContainerEngine
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import DecisionEntry
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.redaction import Redactor
from orchestrator.runtime.peers import Peers
from orchestrator.runtime.shell import Shell
from support.fakes import FakeCodeHost, FakeEngine, FakeTracker, ManualTime
from support.json_log import VALIDATOR

ALPHA = ProjectId("alpha")
READY_SINCE = datetime(2026, 10, 14, 9, 0, tzinfo=UTC)


def config_file(
    tmp_path: Path,
    minimal_toml: str,
    extra: str = "",
    *,
    at: Path | None = None,
    socket: Path | None = None,
) -> Path:
    """The minimal configuration with the tables of `extra` merged in and its state directory
    under `tmp_path/state`, written to `at` (`tmp_path/config.toml` by default)."""
    merged = _merged(tomllib.loads(minimal_toml), tomllib.loads(extra))
    merged["orchestrator"] = {
        **merged.get("orchestrator", {}),
        "state_dir": str(tmp_path / "state"),
    }
    if socket is not None:
        merged["api"] = {"socket": str(socket), **merged.get("api", {})}
    path = at or tmp_path / "config.toml"
    path.write_text(_toml(merged), encoding="utf-8")
    return path


def _merged(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """`extra` over `base`, table by table: a key of `extra` replaces the same key of `base`."""
    result = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merged(result[key], value)
        else:
            result[key] = value
    return result


def _toml(table: dict[str, Any], path: str = "") -> str:
    """TOML text of a table holding strings, booleans, lists of strings and sub-tables."""
    scalars = [f"{key} = {_value(value)}\n" for key, value in table.items() if not _is_table(value)]
    text = (f"[{path}]\n" if path and scalars else "") + "".join(scalars)
    for key, value in table.items():
        if _is_table(value):
            text += _toml(value, f"{path}.{key}" if path else key)
    return text


def _is_table(value: Any) -> bool:
    return isinstance(value, dict)


def _value(value: Any) -> str:
    return json.dumps(value)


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
    new_id: Callable[[], str] | None = None,
    engine: ContainerEngine | None = None,
    connects: list[tuple[Config, str, Mapping[str, str], Clock]] | None = None,
) -> Shell:
    time = clock or ManualTime()

    @asynccontextmanager
    async def connect(
        config: Config, project: str, environ: Mapping[str, str], clock: Clock
    ) -> AsyncIterator[Peers]:
        if connects is not None:
            connects.append((config, project, environ, clock))
        yield peers

    return Shell(
        environ=environ or {},
        clock=time,
        sleep=time.sleep,
        connect=connect,
        new_id=new_id or (lambda: "d-1"),
        engine=lambda: engine or peers.engine,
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


def report(out: str) -> str:
    """The lines of the command's standard output that are not lines of the JSON log.

    A line of the log is a JSON object that validates against the log schema; any other line,
    even one that starts with `{`, belongs to the report.
    """
    return "".join(line for line in out.splitlines(keepends=True) if not _is_log_line(line))


def _is_log_line(line: str) -> bool:
    try:
        document = json.loads(line)
    except ValueError:
        return False
    if not isinstance(document, dict):
        return False
    VALIDATOR.validate(document)
    return True
