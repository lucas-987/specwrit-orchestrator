from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.decision import (
    Action,
    HoldTicket,
    Notify,
    ReleaseHold,
    Severity,
    StartSession,
)
from orchestrator.core.model.snapshot import HoldReason
from orchestrator.core.model.tracker_actions import CommentKind, MoveTicket, PostComment
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config
from support.histories import BEFORE_START, FIRST, RESUMED_IN_AN_EARLIER_ENTRY, worked
from support.snapshots import ENTERED, SnapshotBuilder, given

ALPHA_10 = TicketKey("ALPHA-10")
MOVED_BACK = ENTERED + timedelta(hours=1)


def actions_of(builder: SnapshotBuilder) -> tuple[Action, ...]:
    return decide(builder.build(), a_project_config()).actions


def release(reason: HoldReason) -> ReleaseHold:
    return ReleaseHold(
        rule="ticket.release",
        reason=f"ALPHA-10 left the state entry it was held in ({reason.value})",
        ticket=ALPHA_10,
        hold=reason,
    )


def waiting_for_the_human(state: str) -> Notify:
    return Notify(
        rule="milestone.awaiting_human",
        reason=f"M3 waits for the human: ALPHA-10 {state}",
        event="milestone.awaiting_human",
        severity=Severity.INFO,
        subject="alpha:M3",
        one_time=True,
    )


def start(attempt: int) -> StartSession:
    return StartSession(
        rule="ticket.start",
        reason="ALPHA-10 is the first eligible ticket of M3",
        situation=Situation.START_TICKET,
        ticket=ALPHA_10,
        milestone=Milestone("M3"),
        session=SessionId("ALPHA-10"),
        attempt=Attempt(attempt),
        profile="work",
        argv=(),
        prepare=(),
        timeout=timedelta(hours=3),
        tracker_actions=(
            MoveTicket(ticket=ALPHA_10, transition=TransitionKey.START),
            PostComment(issue=ALPHA_10, kind=CommentKind.PICKED_UP, text="Picked up"),
        ),
    )


def held_ready(
    entered_when_held: datetime, reason: HoldReason = HoldReason.BUDGET_EXHAUSTED
) -> SnapshotBuilder:
    return (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .ready()
        .entered(MOVED_BACK)
        .held(reason, entered_when_held)
    )


@pytest.mark.scenario("M1-S23")
def test_moving_a_held_ticket_in_the_tracker_releases_it() -> None:
    """Moving a held ticket in the tracker releases it."""
    spent = (
        worked(FIRST, RESUMED_IN_AN_EARLIER_ENTRY)
        .ticket("ALPHA-10")
        .ready()
        .entered(MOVED_BACK)
        .held(HoldReason.BUDGET_EXHAUSTED, BEFORE_START)
    )

    assert actions_of(spent) == (release(HoldReason.BUDGET_EXHAUSTED), start(3))


@pytest.mark.parametrize("reason", [r for r in HoldReason if r is not HoldReason.PUBLISH_FAILED])
def test_a_hold_of_any_reason_is_released_by_a_move(reason: HoldReason) -> None:
    ticket_moved = held_ready(ENTERED, reason)

    assert actions_of(ticket_moved)[0] == release(reason)


def test_a_ticket_moved_out_and_back_is_released_though_its_state_is_the_same() -> None:
    moved_out_and_back = held_ready(ENTERED)

    assert actions_of(moved_out_and_back)[:1] == (release(HoldReason.BUDGET_EXHAUSTED),)


def test_a_hold_of_the_current_state_entry_is_kept() -> None:
    same_entry = held_ready(MOVED_BACK)

    assert actions_of(same_entry) == (waiting_for_the_human("ready_to_pick"),)


def test_a_released_ticket_that_cannot_start_is_released_alone() -> None:
    blocked = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .needs_human()
        .entered(MOVED_BACK)
        .held(HoldReason.TIMED_OUT, ENTERED)
    )

    assert actions_of(blocked) == (
        release(HoldReason.TIMED_OUT),
        waiting_for_the_human("needs_human"),
    )


@pytest.mark.parametrize("overlay", ["paused", "kill_switch"])
def test_a_hold_is_released_whatever_the_overlay(overlay: str) -> None:
    builder = getattr(held_ready(ENTERED), overlay)()

    assert actions_of(builder) == (release(HoldReason.BUDGET_EXHAUSTED),)


def test_a_hold_on_a_ticket_the_snapshot_does_not_show_is_left_alone() -> None:
    snapshot = held_ready(ENTERED).build()
    without_tickets = replace(snapshot, milestones=())

    assert decide(without_tickets, a_project_config()).actions == ()


def test_a_ticket_moved_to_being_worked_by_a_human_is_released_then_held_as_an_orphan() -> None:
    moved = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .entered(MOVED_BACK)
        .held(HoldReason.CANCELLED, ENTERED)
    )

    assert actions_of(moved) == (
        release(HoldReason.CANCELLED),
        HoldTicket(
            rule="ticket.orphan",
            reason=(
                "ALPHA-10 is being worked and the orchestrator has no session of it "
                "in its current state entry"
            ),
            ticket=ALPHA_10,
            hold=HoldReason.ORPHAN,
            state_entered_at=MOVED_BACK,
        ),
        Notify(
            rule="ticket.orphan",
            reason="orphan",
            event="ticket.held",
            severity=Severity.WARNING,
            subject="alpha:ALPHA-10",
            one_time=False,
            message="ALPHA-10 is held: it is being worked by nobody the orchestrator knows",
        ),
    )
