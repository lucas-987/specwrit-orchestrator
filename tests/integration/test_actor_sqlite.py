"""The actor against the SQLite store, whose tables refuse what the in-memory fake lets through."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.decision import Decision, Notify, RecordOutcome, Severity
from orchestrator.core.model.values import Attempt
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.execution.actor import Actor
from orchestrator.redaction import Redactor
from support.fakes import CommentMade, FakeTracker, ManualTime, MoveMade
from support.records import ALPHA, ALPHA_10, COMMENT, NOW, SESSION, SUBMIT, record
from support.steps import a_steps


async def test_two_notifications_of_one_event_and_subject_are_queued_in_the_real_outbox(
    tmp_path: Path,
) -> None:
    conn = open_store(tmp_path)
    clock = ManualTime()
    store = SqliteStore(conn, Redactor(frozenset(), ()), clock)
    tracker = FakeTracker()
    tracker.add_issue(ALPHA_10, "In Progress", NOW)
    collecting = replace(record(state=AttemptState.COLLECTING), ended_at=NOW)
    store.save_attempt(ALPHA, collecting)
    told = Notify(
        rule="ticket.held",
        reason="first",
        event="ticket.held",
        severity=Severity.WARNING,
        subject="alpha:ALPHA-10",
        one_time=False,
    )

    await Actor(
        tracker=tracker, store=store, clock=clock, sessions=a_steps(store=store, clock=clock)
    ).act(
        ALPHA,
        Decision(
            actions=(
                RecordOutcome(
                    rule="attempt.collect",
                    reason="ALPHA-10-a1 ended delivered",
                    ticket=ALPHA_10,
                    session=SESSION,
                    attempt=Attempt(1),
                    outcome=AttemptState.DELIVERED,
                    tracker_actions=(SUBMIT, COMMENT),
                ),
                told,
                replace(told, reason="second"),
            ),
            phases={},
        ),
    )

    assert tracker.written == [
        MoveMade(ALPHA_10, TransitionKey.SUBMIT, sent=True),
        CommentMade(ALPHA_10, "Changes addressed"),
    ]
    assert store.attempts(ALPHA) == (replace(collecting, state=AttemptState.DELIVERED),)
    assert [(e.payload.message, e.created_at) for e in store.unsent()] == [
        ("first", NOW),
        ("second", NOW + timedelta(microseconds=1)),
    ]
    conn.close()
