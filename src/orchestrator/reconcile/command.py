"""`orchestrator reconcile-once`: observe a project, decide, journal the decision, act."""

import asyncio
import dataclasses
import logging
import sys

from orchestrator.adapters.codehost_github.errors import GithubError
from orchestrator.adapters.codehost_github.token import MissingToken
from orchestrator.adapters.engine_docker.errors import CommandFailed, UnrecognisedOutput
from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.store_sqlite import StoreError, open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.adapters.tracker_jira.credentials import MissingCredential
from orchestrator.adapters.tracker_jira.errors import JiraError
from orchestrator.config import Config, Problem
from orchestrator.config.core_view import (
    parser_settings,
    project_config,
    required_containers,
    session_runner,
)
from orchestrator.config.tracker_check import read_workflows, validate_against_workflows
from orchestrator.core.model.values import ProjectId
from orchestrator.core.ports.store import DecisionEntry, Store
from orchestrator.core.rules.decide import decide
from orchestrator.execution.actor import Actor
from orchestrator.execution.sessions import SessionSettings, SessionSteps, UnknownTicket
from orchestrator.exit_codes import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from orchestrator.observation.observer import ObservationFailed, ObservedProject, Observer
from orchestrator.reconcile.digest import snapshot_digest
from orchestrator.reconcile.report import decision_report
from orchestrator.redaction import Redactor
from orchestrator.runtime.peers import Peers
from orchestrator.runtime.shell import Shell
from orchestrator.sessions.collector import SessionCollector
from orchestrator.sessions.files import SessionFiles
from orchestrator.sessions.maintenance import MaintenanceRunner
from orchestrator.sessions.starter import SessionStarter

logger = logging.getLogger(__name__)

# A peer or the store that cannot be used ends the command with its message. Before the decision
# is journaled nothing is decided; while it is applied the decision stays journaled and what was
# done stays done, for the next reconcile to carry on. `EngineUnavailable` is absent on purpose:
# the observer and the session steps handle it themselves, so it does not reach this command.
# `UnknownTicket` is listed: the tracker can forget a ticket between the observation and the start.
_UNUSABLE = (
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


def reconcile_once(config: Config, project: str, *, dry_run: bool, shell: Shell) -> int:
    """The exit code of one reconcile of `project`, a project of `config`."""
    refusal = _refusal(config, project)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return EXIT_USAGE
    try:
        return asyncio.run(_reconcile(config, project, dry_run, shell))
    except _UNUSABLE as error:
        print(error, file=sys.stderr)
        return EXIT_FAILED


def _refusal(config: Config, project: str) -> str | None:
    found = config.projects.get(project)
    if found is None:
        return f"unknown project: {project}"
    if not found.enabled:
        return f"disabled project: {project}"
    return None


async def _reconcile(config: Config, project: str, dry_run: bool, shell: Shell) -> int:
    async with shell.connect(config, project, shell.environ, shell.clock) as peers:
        problems = await _mapping_problems(config, project, peers)
        if problems:
            for problem in problems:
                print(problem, file=sys.stderr)
            return EXIT_FAILED
        conn = open_store(config.orchestrator.state_dir)
        try:
            store = SqliteStore(conn, Redactor.from_config(config, shell.environ), shell.clock)
            await _decide_and_act(config, project, dry_run, shell, peers, store)
        finally:
            await _abandon_session_followers()
            conn.close()
    return EXIT_OK


async def _mapping_problems(config: Config, project: str, peers: Peers) -> list[Problem]:
    alone = dataclasses.replace(config, projects={project: config.projects[project]})
    workflows = await read_workflows(alone, peers.tracker)
    if workflows[project].transitions is None:
        print(
            f"transitions of {project} not checked: the service account cannot read the workflow",
            file=sys.stderr,
        )
    return validate_against_workflows(alone, workflows)


async def _decide_and_act(
    config: Config, project: str, dry_run: bool, shell: Shell, peers: Peers, store: Store
) -> None:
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
    print(decision_report(entry.id, entry.project, dry_run, decision), end="")
    if not dry_run:
        actor = Actor(
            tracker=peers.tracker,
            store=store,
            clock=shell.clock,
            sessions=session_steps(config, project, shell, peers, store),
        )
        await actor.act(entry.project, decision)


def session_steps(
    config: Config, project: str, shell: Shell, peers: Peers, store: Store
) -> SessionSteps:
    grace = config.sessions.stop_grace
    files = SessionFiles(config.orchestrator.state_dir, Redactor.from_config(config, shell.environ))
    runner = session_runner(config, project)
    return SessionSteps(
        tracker=peers.tracker,
        engine=peers.engine,
        store=store,
        clock=shell.clock,
        starter=SessionStarter(peers.engine, shell.clock, shell.sleep, stop_grace=grace),
        maintenance=MaintenanceRunner(peers.engine, files),
        collector=SessionCollector(
            peers.engine,
            store,
            shell.clock,
            files,
            stop_grace=grace,
            profiles=runner.profiles,
            parser_settings=parser_settings(config, project),
        ),
        stop_grace=grace,
        settings={
            ProjectId(project): SessionSettings(
                runner=runner,
                required_containers=required_containers(config, project),
            )
        },
    )


async def _abandon_session_followers() -> None:
    """A session started by this command is followed to its end by the daemon, not here: the
    tasks that follow it are cancelled before the store they write to is closed. Specific to the
    one-shot command, whose event loop hosts nothing but the run and those tasks: every task
    other than the current one is cancelled."""
    others = asyncio.all_tasks() - {asyncio.current_task()}
    for task in others:
        task.cancel()
    await asyncio.gather(*others, return_exceptions=True)
