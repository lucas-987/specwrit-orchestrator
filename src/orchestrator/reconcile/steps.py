"""The steps of a reconcile, shared by `reconcile-once` and the daemon: observe, decide and
journal the decision, then act."""

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime

from orchestrator.adapters.codehost_github.errors import GithubError
from orchestrator.adapters.codehost_github.token import MissingToken
from orchestrator.adapters.engine_docker.errors import CommandFailed, UnrecognisedOutput
from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.store_sqlite import StoreError
from orchestrator.adapters.tracker_jira.credentials import MissingCredential
from orchestrator.adapters.tracker_jira.errors import JiraError
from orchestrator.config import Config
from orchestrator.config.core_view import (
    parser_settings,
    project_config,
    required_containers,
    session_runner,
)
from orchestrator.core.model.decision import Decision
from orchestrator.core.model.values import ProjectId, TicketKey
from orchestrator.core.ports.engine import ContainerEngine
from orchestrator.core.ports.store import DecisionEntry, Store
from orchestrator.core.rules.decide import decide
from orchestrator.execution.actor import Actor
from orchestrator.execution.confirmation import confirm_transitions
from orchestrator.execution.sessions import SessionSettings, SessionSteps, UnknownTicket
from orchestrator.observation.observer import ObservationFailed, ObservedProject, Observer
from orchestrator.reconcile.digest import snapshot_digest
from orchestrator.redaction import Redactor
from orchestrator.runtime.peers import Peers
from orchestrator.runtime.shell import Shell
from orchestrator.sessions.collector import SessionCollector
from orchestrator.sessions.files import SessionFiles
from orchestrator.sessions.maintenance import MaintenanceRunner
from orchestrator.sessions.starter import SessionStarter

logger = logging.getLogger(__name__)

# A peer or the store that cannot be used fails the reconcile with its message. Before the decision
# is journaled nothing is decided; while it is applied the decision stays journaled and what was
# done stays done, for the next reconcile to carry on. `EngineUnavailable` is absent on purpose:
# the observer and the session steps handle it themselves, so it does not reach this command.
# `UnknownTicket` is listed: the tracker can forget a ticket between the observation and the start.
UNUSABLE = (
    PeerUnavailable,
    JiraError,
    GithubError,
    MissingCredential,
    MissingToken,
    ObservationFailed,
    CommandFailed,
    UnrecognisedOutput,
    StoreError,
    UnknownTicket,
)


@dataclass(frozen=True)
class Journaled:
    """`code_host_known` is False when the observation could not read the code host."""

    entry: DecisionEntry
    code_host_known: bool


async def decide_and_journal(
    config: Config,
    project: str,
    shell: Shell,
    peers: Peers,
    store: Store,
    *,
    dry_run: bool,
    degraded: str | None = None,
) -> Journaled:
    """Observes `project`, decides, and journals the decision (`dry_run` marks the entry).
    `degraded` is the reason the project is held degraded, if it is."""
    if not dry_run:
        await confirm_transitions(ProjectId(project), peers.tracker, store, shell.clock)
    observer = Observer(
        tracker=peers.tracker,
        code_host=peers.code_host,
        engine=peers.engine,
        store=store,
        clock=shell.clock,
    )
    core_config = project_config(config, project)
    snapshot = await observer.observe(
        ObservedProject(
            config=core_config,
            tracker_key=config.projects[project].tracker_key,
            required_containers=required_containers(config, project),
        )
    )
    snapshot = replace(snapshot, degraded=degraded)
    decision = decide(snapshot, core_config)
    entry = DecisionEntry(
        id=shell.new_id(),
        project=ProjectId(project),
        at=snapshot.now,
        dry_run=dry_run,
        snapshot_digest=snapshot_digest(snapshot),
        decision=decision,
    )
    store.record_decision(entry)
    logger.info(
        "decision.journaled",
        extra={
            "event": "decision.journaled",
            "project": project,
            "decision_id": entry.id,
            "dry_run": dry_run,
        },
    )
    return Journaled(entry, snapshot.code_host_known)


@dataclass(frozen=True)
class Acted:
    """`completed` is False when `keep_going` cut the decision short."""

    steps: SessionSteps
    completed: bool


async def act_on(
    config: Config,
    project: str,
    shell: Shell,
    peers: Peers,
    store: Store,
    decision: Decision,
    *,
    dry_run: bool = False,
    eligible_since: Mapping[TicketKey, datetime] | None = None,
    keep_going: Callable[[], bool] = lambda: True,
    steps: SessionSteps | None = None,
) -> Acted:
    """Executes `decision` (in shadow mode, only its notifications) while `keep_going` says so.
    The session steps are handed back: their followers outlive the call."""
    if steps is None:
        steps = session_steps(config, project, shell, peers, store, eligible_since)
    actor = Actor(
        tracker=peers.tracker,
        store=store,
        clock=shell.clock,
        sessions=steps,
        dry_run=dry_run,
    )
    completed = await actor.act(ProjectId(project), decision, keep_going)
    return Acted(steps, completed)


def session_collector(
    config: Config, project: str, shell: Shell, engine: ContainerEngine, store: Store
) -> SessionCollector:
    """Collects the sessions of `project`, keeping their files under the state directory."""
    return SessionCollector(
        engine,
        store,
        shell.clock,
        _session_files(config, shell),
        stop_grace=config.sessions.stop_grace,
        profiles=session_runner(config, project).profiles,
        parser_settings=parser_settings(config, project),
    )


def _session_files(config: Config, shell: Shell) -> SessionFiles:
    return SessionFiles(config.orchestrator.state_dir, Redactor.from_config(config, shell.environ))


def session_steps(
    config: Config,
    project: str,
    shell: Shell,
    peers: Peers,
    store: Store,
    eligible_since: Mapping[TicketKey, datetime] | None = None,
) -> SessionSteps:
    grace = config.sessions.stop_grace
    files = _session_files(config, shell)
    runner = session_runner(config, project)
    return SessionSteps(
        tracker=peers.tracker,
        engine=peers.engine,
        store=store,
        clock=shell.clock,
        starter=SessionStarter(peers.engine, shell.clock, shell.sleep, stop_grace=grace),
        maintenance=MaintenanceRunner(peers.engine, files),
        collector=session_collector(config, project, shell, peers.engine, store),
        stop_grace=grace,
        eligible_since=eligible_since,
        settings={
            ProjectId(project): SessionSettings(
                runner=runner,
                required_containers=required_containers(config, project),
            )
        },
    )
