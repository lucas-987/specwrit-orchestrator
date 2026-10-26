from dataclasses import replace
from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import (
    Action,
    HoldTicket,
    Notify,
    RecordOutcome,
    Severity,
    StartSession,
)
from orchestrator.core.model.snapshot import HoldReason, Snapshot
from orchestrator.core.model.tracker_actions import CommentKind, PostComment
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config
from support.histories import BEFORE_START, FIRST, RESUMED, Past, worked
from support.snapshots import ENTERED, SnapshotBuilder, given

ALPHA_10 = TicketKey("ALPHA-10")
BACKOFF = timedelta(minutes=10)


def actions_of(builder: SnapshotBuilder) -> tuple[Action, ...]:
    return decide(builder.build(), a_project_config(retry_backoff=BACKOFF)).actions


def orphan_of(key: str) -> tuple[HoldTicket, Notify]:
    return (
        HoldTicket(
            rule="ticket.orphan",
            reason=f"{key} is being worked and the orchestrator has no session of it in its "
            "current state entry",
            ticket=TicketKey(key),
            hold=HoldReason.ORPHAN,
            state_entered_at=ENTERED,
        ),
        Notify(
            rule="ticket.orphan",
            reason="orphan",
            event="ticket.held",
            severity=Severity.WARNING,
            subject=f"alpha:{key}",
            one_time=False,
            message=f"{key} is held: it is being worked by nobody the orchestrator knows",
        ),
    )


def resumption(attempt: int) -> StartSession:
    return StartSession(
        rule="ticket.resume",
        reason=f"ALPHA-10 can be resumed: attempt {attempt - 1} ended and the backoff passed",
        situation=Situation.RESUME_TICKET,
        ticket=ALPHA_10,
        milestone=Milestone("M3"),
        session=SessionId("ALPHA-10"),
        attempt=Attempt(attempt),
        profile="work",
        argv=(),
        prepare=(),
        timeout=timedelta(hours=3),
        tracker_actions=(PostComment(issue=ALPHA_10, kind=CommentKind.RESUMED, text="Resumed"),),
    )


@pytest.mark.scenario("M1-S20")
def test_a_ticket_worked_by_nobody_known_is_never_resumed() -> None:
    """A ticket worked by nobody known is never resumed."""
    unknown = given().milestone("M3").ticket("ALPHA-12").being_worked()
    assert actions_of(unknown) == orphan_of("ALPHA-12")

    next_reconcile = unknown.ticket("ALPHA-12").held(HoldReason.ORPHAN, ENTERED)
    assert actions_of(next_reconcile) == ()


def test_a_ticket_with_only_an_attempt_of_an_earlier_entry_is_an_orphan() -> None:
    earlier = worked(Past(Situation.RESUME_TICKET, BEFORE_START, ended_ago=BACKOFF * 3))

    assert actions_of(earlier) == orphan_of("ALPHA-10")


def test_a_ticket_with_an_attempt_requested_in_its_current_entry_is_not_an_orphan() -> None:
    requested_here = worked(replace(RESUMED, ended_ago=timedelta(0)))

    assert actions_of(requested_here) == ()


def test_a_ticket_whose_state_entry_an_attempt_created_is_not_an_orphan() -> None:
    moved_by_us = worked(replace(FIRST, ended_ago=timedelta(0)))

    assert actions_of(moved_by_us) == ()


def test_a_ticket_with_a_container_of_its_session_is_not_an_orphan() -> None:
    running = given().milestone("M3").ticket("ALPHA-10").being_worked().container("ALPHA-10")

    assert actions_of(running) == ()


def test_a_container_of_another_session_does_not_save_an_orphan() -> None:
    other = given().milestone("M3").ticket("ALPHA-10").being_worked().container("ALPHA-11")

    assert actions_of(other) == orphan_of("ALPHA-10")


def an_attempt_in(state: AttemptState) -> Snapshot:
    snapshot = (
        worked(Past(Situation.RESUME_TICKET, BEFORE_START, ended_ago=BACKOFF * 3))
        .attempt_of("ALPHA-10")
        .requested_in_state_entered_at(BEFORE_START)
        .build()
    )
    second = replace(snapshot.attempts[1], state=state)
    return replace(snapshot, attempts=(snapshot.attempts[0], second))


@pytest.mark.parametrize(
    "state",
    [
        AttemptState.REQUESTED,
        AttemptState.PREPARING,
        AttemptState.STARTING,
        AttemptState.RUNNING,
    ],
)
def test_a_ticket_with_an_active_attempt_is_not_an_orphan(state: AttemptState) -> None:
    assert decide(an_attempt_in(state), a_project_config()).actions == ()


def test_a_ticket_whose_attempt_is_being_collected_is_not_an_orphan() -> None:
    actions = decide(an_attempt_in(AttemptState.COLLECTING), a_project_config()).actions

    assert actions == (
        RecordOutcome(
            rule="attempt.collect",
            reason="ALPHA-10-a2 ended failed",
            ticket=ALPHA_10,
            session=SessionId("ALPHA-10"),
            attempt=Attempt(2),
            outcome=AttemptState.FAILED,
            tracker_actions=(),
        ),
    )


@pytest.mark.parametrize("overlay", ["paused", "kill_switch"])
def test_an_orphan_is_held_whatever_the_overlay(overlay: str) -> None:
    builder = getattr(given().milestone("M3").ticket("ALPHA-10").being_worked(), overlay)()

    assert actions_of(builder) == orphan_of("ALPHA-10")


def test_each_orphan_of_the_project_is_held_in_the_order_of_the_milestones() -> None:
    builder = (
        given()
        .milestone("M4")
        .ticket("ALPHA-20")
        .being_worked()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
    )

    assert actions_of(builder) == (*orphan_of("ALPHA-10"), *orphan_of("ALPHA-20"))


@pytest.mark.scenario("M1-S33")
def test_a_ticket_moved_by_the_orchestrator_whose_session_never_started_is_resumed() -> None:
    """A ticket moved by the orchestrator whose session never started is resumed, not held."""

    def interrupted(ended_ago: timedelta) -> SnapshotBuilder:
        return worked(replace(FIRST, state=AttemptState.FAILED, ended_ago=ended_ago))

    assert actions_of(interrupted(BACKOFF - timedelta(seconds=1))) == ()
    assert actions_of(interrupted(BACKOFF)) == (resumption(2),)
