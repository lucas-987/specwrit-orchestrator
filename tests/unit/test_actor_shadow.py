"""Shadow mode: `act` executes no action but the notifications, which it marks `[dry-run]`."""

from datetime import timedelta

from orchestrator.core.model.attempts import AttemptState, StopCause
from orchestrator.core.model.decision import (
    Action,
    Decision,
    DropPending,
    EndPause,
    HoldTicket,
    Notify,
    PauseProject,
    ReapplyStep,
    RecordOutcome,
    ReleaseHold,
    Severity,
    StopSession,
)
from orchestrator.core.model.snapshot import Hold, HoldReason, Pause, PauseCause
from orchestrator.core.model.values import Attempt
from orchestrator.core.ports.store import NotificationPayload, OutboxEntry
from orchestrator.execution.actor import Actor
from support.fakes import FakeEngine, FakeStore, FakeTracker, ManualTime
from support.records import ALPHA, ALPHA_10, COMMENT, NOW, SESSION, SUBMIT, record
from support.sessions import a_start
from support.steps import a_steps


def notification(message: str | None, reason: str, event: str, subject: str) -> Notify:
    return Notify(
        rule=event,
        reason=reason,
        event=event,
        severity=Severity.WARNING,
        subject=subject,
        one_time=False,
        message=message,
    )


async def test_shadow_mode_executes_nothing_but_queues_each_notification_as_a_dry_run() -> None:
    engine = FakeEngine()
    tracker = FakeTracker()
    tracker.add_issue(ALPHA_10, "Ready", NOW)
    clock = ManualTime()
    store = FakeStore()
    collecting = record(state=AttemptState.COLLECTING)
    store.save_attempt(ALPHA, collecting)
    held = Hold(
        ticket=ALPHA_10,
        reason=HoldReason.ORPHAN,
        held_at=NOW,
        held_state_entered_at=NOW,
    )
    store.put_hold(ALPHA, held)
    paused = Pause(cause=PauseCause.MANUAL, since=NOW, reason="by hand")
    store.set_pause(ALPHA, paused)
    actions: tuple[Action, ...] = (
        a_start(),
        RecordOutcome(
            rule="attempt.collect",
            reason="ALPHA-10-a1 ended delivered",
            ticket=ALPHA_10,
            session=SESSION,
            attempt=Attempt(1),
            outcome=AttemptState.DELIVERED,
            tracker_actions=(SUBMIT, COMMENT),
        ),
        ReapplyStep(
            rule="tracker.reapply",
            reason="owed",
            action=SUBMIT,
            session=SESSION,
            attempt=Attempt(1),
        ),
        DropPending(
            rule="tracker.action_made",
            reason="made",
            session=SESSION,
            attempt=Attempt(1),
            dropped=(SUBMIT,),
        ),
        StopSession(
            rule="session.timeout",
            reason="too long",
            session=SESSION,
            attempt=Attempt(1),
            cause=StopCause.TIMEOUT,
        ),
        HoldTicket(
            rule="ticket.hold",
            reason="spent",
            ticket=ALPHA_10,
            hold=HoldReason.BUDGET_EXHAUSTED,
            state_entered_at=NOW,
        ),
        ReleaseHold(rule="ticket.release", reason="moved", ticket=ALPHA_10, hold=held.reason),
        PauseProject(rule="usage_limit", reason="limit", until=NOW + timedelta(hours=1)),
        EndPause(rule="usage_limit.over", reason="over"),
        notification("ALPHA-10 is held", "orphan", "ticket.held", "alpha:ALPHA-10"),
        notification(None, "budget spent", "ticket.exhausted", "alpha:ALPHA-10"),
    )

    await Actor(
        tracker=tracker,
        store=store,
        clock=clock,
        sessions=a_steps(engine=engine, store=store, clock=clock, tracker=tracker),
        dry_run=True,
    ).act(ALPHA, Decision(actions=actions, phases={}))

    assert engine.calls == []
    assert tracker.written == []
    assert store.attempts(ALPHA) == (collecting,)
    assert store.holds(ALPHA) == (held,)
    assert store.pause(ALPHA) == paused
    assert store.transitions(SESSION, Attempt(1)) == ()
    assert store.unsent() == (
        OutboxEntry(
            id=1,
            event="ticket.held",
            subject="alpha:ALPHA-10",
            severity=Severity.WARNING,
            payload=NotificationPayload("[dry-run] ALPHA-10 is held"),
            created_at=NOW,
        ),
        OutboxEntry(
            id=2,
            event="ticket.exhausted",
            subject="alpha:ALPHA-10",
            severity=Severity.WARNING,
            payload=NotificationPayload("[dry-run] budget spent"),
            created_at=NOW + timedelta(microseconds=1),
        ),
    )
