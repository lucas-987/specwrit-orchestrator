"""The actor against the SQLite store, whose tables refuse what the in-memory fake lets through."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.decision import (
    Decision,
    HoldTicket,
    Notify,
    ReapplyStep,
    RecordOutcome,
    Severity,
)
from orchestrator.core.model.snapshot import Hold, HoldReason, Ticket
from orchestrator.core.model.values import Attempt, Milestone, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.core.rules.decide import decide
from orchestrator.execution.actor import Actor
from orchestrator.observation.observer import ObservedProject, Observer
from orchestrator.redaction import Redactor
from support.configs import a_project_config
from support.fakes import (
    CommentMade,
    FakeCodeHost,
    FakeEngine,
    FakeTracker,
    ManualTime,
    MoveMade,
)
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
    assert store.attempts(ALPHA) == (
        replace(
            collecting,
            state=AttemptState.DELIVERED,
            outcome_reason="ALPHA-10-a1 ended delivered",
        ),
    )
    assert [(e.payload.message, e.created_at) for e in store.unsent()] == [
        ("first", NOW),
        ("second", NOW + timedelta(microseconds=1)),
    ]
    conn.close()


async def test_a_refused_move_is_counted_and_its_ticket_is_held_in_the_real_store(
    tmp_path: Path,
) -> None:
    conn = open_store(tmp_path)
    clock = ManualTime()
    store = SqliteStore(conn, Redactor(frozenset(), ()), clock)
    tracker = FakeTracker()
    tracker.add_issue(ALPHA_10, "Blocked", NOW)
    delivered = replace(record(state=AttemptState.DELIVERED, pending=(SUBMIT,)), ended_at=NOW)
    store.save_attempt(ALPHA, delivered)
    actor = Actor(
        tracker=tracker, store=store, clock=clock, sessions=a_steps(store=store, clock=clock)
    )

    await actor.act(
        ALPHA,
        Decision(
            actions=(
                ReapplyStep(
                    rule="tracker.reapply",
                    reason="still owed",
                    action=SUBMIT,
                    session=SESSION,
                    attempt=Attempt(1),
                ),
                HoldTicket(
                    rule="tracker.action_refused",
                    reason="refused",
                    ticket=ALPHA_10,
                    hold=HoldReason.ACTION_REFUSED,
                    state_entered_at=NOW,
                ),
            ),
            phases={},
        ),
    )

    assert store.attempts(ALPHA) == (
        replace(delivered, pending_tracker_actions=(replace(SUBMIT, refusals=1),)),
    )
    assert store.holds(ALPHA) == (
        Hold(
            ticket=ALPHA_10,
            reason=HoldReason.ACTION_REFUSED,
            held_at=NOW,
            held_state_entered_at=NOW,
        ),
    )
    conn.close()


async def test_the_count_stored_by_the_real_store_is_read_back_by_the_next_decision(
    tmp_path: Path,
) -> None:
    conn = open_store(tmp_path)
    clock = ManualTime()
    store = SqliteStore(conn, Redactor(frozenset(), ()), clock)
    tracker = FakeTracker(
        milestones_of={
            "ALPHA": [
                TrackedMilestone(
                    key=Milestone("M1"),
                    issue=TicketKey("ALPHA-1"),
                    tickets=(
                        Ticket(
                            key=ALPHA_10,
                            state=WorkflowState.BEING_WORKED,
                            status="In Progress",
                            dependencies=(),
                            rank="0|a",
                            state_entered_at=NOW,
                        ),
                    ),
                )
            ]
        }
    )
    tracker.add_issue(ALPHA_10, "In Progress", NOW)
    delivered = record(state=AttemptState.DELIVERED, pending=(replace(SUBMIT, refusals=2),))
    store.save_attempt(ALPHA, delivered)
    store.record_tracker_refusal(SESSION, Attempt(1), replace(SUBMIT, refusals=2))
    project = ObservedProject(config=a_project_config(), tracker_key="ALPHA")
    observer = Observer(
        tracker=tracker, code_host=FakeCodeHost(), engine=FakeEngine(), store=store, clock=clock
    )

    decision = decide(await observer.observe(project), project.config)

    assert [a for a in decision.actions if isinstance(a, HoldTicket)] == [
        HoldTicket(
            rule="tracker.action_refused",
            reason='the tracker refused the transition "submit" of ALPHA-10 at 3 consecutive '
            "reconciles, the limit being 3",
            ticket=ALPHA_10,
            hold=HoldReason.ACTION_REFUSED,
            state_entered_at=NOW,
        )
    ]
    conn.close()
