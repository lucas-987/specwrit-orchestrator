"""`orchestrator reconcile-once`: observe a project, decide, journal the decision, act."""

import asyncio
import dataclasses
import sys

from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.config import Config, Problem
from orchestrator.config.tracker_check import read_workflows, validate_against_workflows
from orchestrator.core.ports.store import Store
from orchestrator.exit_codes import EXIT_FAILED, EXIT_OK, EXIT_USAGE
from orchestrator.reconcile.report import decision_report
from orchestrator.reconcile.steps import UNUSABLE, act_on, decide_and_journal
from orchestrator.redaction import Redactor
from orchestrator.runtime.peers import Peers
from orchestrator.runtime.shell import Shell


def reconcile_once(config: Config, project: str, *, dry_run: bool, shell: Shell) -> int:
    """The exit code of one reconcile of `project`, a project of `config`."""
    refusal = _refusal(config, project)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return EXIT_USAGE
    try:
        return asyncio.run(_reconcile(config, project, dry_run, shell))
    except UNUSABLE as error:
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
    journaled = await decide_and_journal(config, project, shell, peers, store, dry_run=dry_run)
    entry = journaled.entry
    print(decision_report(entry.id, entry.project, dry_run, entry.decision), end="")
    if not dry_run:
        await act_on(config, project, shell, peers, store, entry.decision)


async def _abandon_session_followers() -> None:
    """A session started by this command is followed to its end by the daemon, not here: the
    tasks that follow it are cancelled before the store they write to is closed. Specific to the
    one-shot command, whose event loop hosts nothing but the run and those tasks: every task
    other than the current one is cancelled."""
    others = asyncio.all_tasks() - {asyncio.current_task()}
    for task in others:
        task.cancel()
    await asyncio.gather(*others, return_exceptions=True)
