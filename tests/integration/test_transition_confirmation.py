from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.config import load
from orchestrator.core.model.attempts import TRANSITION_ACCEPTED_PENDING, AttemptState
from orchestrator.core.model.tracker_actions import MoveTicket
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.execution.confirmation import confirm_transitions
from orchestrator.reconcile.steps import decide_and_journal
from orchestrator.redaction import Redactor
from support.fakes import FakeClock, FakeEngine, FakeStore, FakeTracker
from support.reconcile_once import a_shell, config_file, fake_peers
from support.records import ALPHA, ALPHA_10, NOW, record


async def test_accepted_transition_is_confirmed_after_reopening_the_store(tmp_path: Path) -> None:
    clock = FakeClock(NOW)
    tracker = FakeTracker(now=NOW)
    before = NOW - timedelta(days=1)
    tracker.add_issue(ALPHA_10, "Ready", before)
    action = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.START)
    await tracker.move(ALPHA_10, TransitionKey.START)
    pending = record(
        state=AttemptState.PREPARING,
        pending=(action,),
        outcome_reason=TRANSITION_ACCEPTED_PENDING,
    )
    pending = replace(pending, request_state_entered_at=before)
    connection = open_store(tmp_path)
    SqliteStore(connection, Redactor(frozenset(), ()), clock).save_attempt(ALPHA, pending)
    connection.close()

    connection = open_store(tmp_path)
    try:
        store = SqliteStore(connection, Redactor(frozenset(), ()), clock)
        assert store.attempts(ALPHA) == (pending,)
        await confirm_transitions(ALPHA, tracker, store, clock)
        [finished] = store.attempts(ALPHA)
        assert (
            finished.state, finished.moved_state_entered_at, finished.pending_tracker_actions
        ) == (
            AttemptState.FAILED,
            NOW,
            (),
        )
    finally:
        connection.close()


@pytest.mark.parametrize("dry_run", [False, True], ids=["reconcile", "dry run"])
async def test_reconcile_confirms_only_when_not_a_dry_run(
    tmp_path: Path, minimal_toml: str, dry_run: bool
) -> None:
    config = load(config_file(tmp_path, minimal_toml))
    tracker, store = FakeTracker(now=NOW), FakeStore()
    before = NOW - timedelta(days=1)
    tracker.add_issue(ALPHA_10, "Ready", before)
    await tracker.move(ALPHA_10, TransitionKey.START)
    action = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.START)
    pending = replace(
        record(state=AttemptState.PREPARING, pending=(action,),
               outcome_reason=TRANSITION_ACCEPTED_PENDING),
        request_state_entered_at=before,
    )
    store.save_attempt(ALPHA, pending)
    peers = fake_peers(tracker, FakeEngine())
    shell = a_shell(peers)

    await decide_and_journal(config, "alpha", shell, peers, store, dry_run=dry_run)

    [result] = store.attempts(ALPHA)
    assert result.state is (AttemptState.PREPARING if dry_run else AttemptState.FAILED)
    assert result.moved_state_entered_at == (None if dry_run else NOW)
