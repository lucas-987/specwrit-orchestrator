"""Builders of the session steps the actor delegates to."""

from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

from orchestrator.config.model import Runner
from orchestrator.core.model.values import ProjectId, TicketKey
from orchestrator.core.ports.engine import ContainerEngine
from orchestrator.core.ports.store import Store
from orchestrator.core.ports.tracker import Tracker
from orchestrator.execution.sessions import SessionSettings, SessionSteps
from orchestrator.parsers import ParserSettings
from orchestrator.redaction import Redactor
from orchestrator.sessions.collector import SessionCollector
from orchestrator.sessions.files import SessionFiles
from orchestrator.sessions.maintenance import MaintenanceRunner
from orchestrator.sessions.starter import SessionStarter
from support.fakes import FakeEngine, FakeStore, FakeTracker, ManualTime
from support.sessions import a_profile, a_runner

GRACE = timedelta(seconds=45)
ALPHA = ProjectId("alpha")


def a_steps(
    *,
    engine: ContainerEngine | None = None,
    store: Store | None = None,
    clock: ManualTime | None = None,
    tracker: Tracker | None = None,
    runner: Runner | None = None,
    required_containers: tuple[str, ...] = (),
    state_dir: Path = Path("unused-state-dir"),
    stop_grace: timedelta = GRACE,
    eligible_since: Mapping[TicketKey, datetime] | None = None,
) -> SessionSteps:
    """The steps of the project `alpha`; the runner has the profile `implement` unless given.
    Without a `state_dir` nothing may be written to disk."""
    engine = engine or FakeEngine()
    store = store or FakeStore()
    time = clock or ManualTime()
    files = SessionFiles(state_dir, Redactor(frozenset(), ()))
    runner = runner or a_runner(profiles={"implement": a_profile()})
    return SessionSteps(
        tracker=tracker or FakeTracker(),
        engine=engine,
        store=store,
        clock=time,
        starter=SessionStarter(engine, time, time.sleep, stop_grace=stop_grace),
        maintenance=MaintenanceRunner(engine, files),
        collector=SessionCollector(
            engine,
            store,
            time,
            files,
            stop_grace=stop_grace,
            profiles=runner.profiles,
            parser_settings=ParserSettings(),
        ),
        stop_grace=stop_grace,
        eligible_since=eligible_since or {},
        settings={
            ALPHA: SessionSettings(
                runner=runner,
                required_containers=required_containers,
            )
        },
    )
