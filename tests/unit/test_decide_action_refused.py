from dataclasses import replace
from datetime import timedelta

import pytest
from hypothesis import given as generated
from hypothesis import strategies as st

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import (
    Action,
    DropPending,
    HoldTicket,
    Notify,
    ReapplyStep,
    ReleaseHold,
    Severity,
)
from orchestrator.core.model.snapshot import HoldReason
from orchestrator.core.model.tracker_actions import CommentKind, MoveTicket, PostComment
from orchestrator.core.model.values import Attempt, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config
from support.histories import BEFORE_START
from support.snapshots import ENTERED, SnapshotBuilder, given

TEN = TicketKey("ALPHA-10")
ELEVEN = TicketKey("ALPHA-11")
SUBMIT = MoveTicket(ticket=TEN, transition=TransitionKey.SUBMIT)
BLOCK = MoveTicket(ticket=TEN, transition=TransitionKey.BLOCK)
SESSION = SessionId("ALPHA-10")
LATER = ENTERED + timedelta(hours=3)


def refused(move: MoveTicket, times: int) -> MoveTicket:
    return replace(move, refusals=times)


def owing(state: str, *actions: MoveTicket | PostComment) -> SnapshotBuilder:
    """ALPHA-10 of M3 is in `state` and its delivered session owes `actions`."""
    builder: SnapshotBuilder = getattr(given().milestone("M3").ticket("ALPHA-10"), state)()
    return (
        builder.attempt_of("ALPHA-10")
        .in_situation(Situation.START_TICKET)
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .ended(AttemptState.DELIVERED)
        .owing(*actions)
    )


def decided(builder: SnapshotBuilder, limit: int = 3) -> tuple[Action, ...]:
    config = a_project_config(move_refusals_before_hold=limit)
    return decide(builder.build(), config).actions


def holds_of(actions: tuple[Action, ...]) -> list[Action]:
    return [a for a in actions if isinstance(a, HoldTicket | ReleaseHold)]


def of_the_rule(actions: tuple[Action, ...]) -> list[Action]:
    return [a for a in actions if a.rule == "tracker.action_refused"]


def reapplied(move: MoveTicket) -> ReapplyStep:
    return ReapplyStep(
        rule="tracker.reapply",
        reason=f'ALPHA-10-a1 still owes the transition "{move.transition.value}" of ALPHA-10',
        action=move,
        session=SESSION,
        attempt=Attempt(1),
    )


def hold_for(
    transition: str, times: int, limit: int, key: str = "ALPHA-10"
) -> tuple[HoldTicket, Notify]:
    reason = (
        f'the tracker refused the transition "{transition}" of {key} at {times} '
        f"consecutive reconciles, the limit being {limit}"
    )
    return (
        HoldTicket(
            rule="tracker.action_refused",
            reason=reason,
            ticket=TicketKey(key),
            hold=HoldReason.ACTION_REFUSED,
            state_entered_at=ENTERED,
        ),
        Notify(
            rule="tracker.action_refused",
            reason="action_refused",
            event="ticket.held",
            severity=Severity.WARNING,
            subject=f"alpha:{key}",
            one_time=False,
            message=(
                f'{key} is held: the tracker refused the transition "{transition}" at '
                f"{times} consecutive reconciles. Check the permissions of the service account "
                "and the workflow of the board, which must offer this transition from the "
                "status of the ticket."
            ),
        ),
    )


@pytest.mark.parametrize(
    ("times", "limit"),
    [(2, 3), (0, 3), (4, 5), (0, 1)],
    ids=["2 of 3", "0 of 3", "4 of 5", "0 of 1"],
)
def test_a_move_refused_below_the_limit_holds_nothing(times: int, limit: int) -> None:
    move = refused(SUBMIT, times)

    assert decided(owing("being_worked", move), limit) == (reapplied(move),)


@pytest.mark.parametrize(
    ("times", "limit"),
    [(3, 3), (1, 1), (5, 5), (100, 100)],
    ids=["3 of 3", "1 of 1", "5 of 5", "100"],
)
def test_a_move_refused_at_the_limit_holds_its_ticket_and_tells_the_human_once(
    times: int, limit: int
) -> None:
    move = refused(SUBMIT, times)

    assert decided(owing("being_worked", move), limit) == (
        reapplied(move),
        *hold_for("submit", times, limit),
    )


@pytest.mark.parametrize(("times", "limit"), [(4, 3), (7, 1)], ids=["4 of 3", "7 of 1"])
def test_a_move_refused_above_the_limit_holds_its_ticket(times: int, limit: int) -> None:
    move = refused(SUBMIT, times)

    assert decided(owing("being_worked", move), limit) == (
        reapplied(move),
        *hold_for("submit", times, limit),
    )


def test_a_block_refused_at_the_limit_holds_its_ticket() -> None:
    move = refused(BLOCK, 3)

    assert decided(owing("being_worked", move)) == (reapplied(move), *hold_for("block", 3, 3))


def test_a_ticket_already_held_for_its_state_entry_is_not_held_nor_told_again() -> None:
    move = refused(SUBMIT, 5)
    builder = owing("being_worked", move).held(HoldReason.ACTION_REFUSED)

    assert decided(builder) == (reapplied(move),)


def test_a_held_ticket_has_its_pending_move_made_again() -> None:
    move = refused(SUBMIT, 3)
    builder = owing("being_worked", move).held(HoldReason.ACTION_REFUSED)

    assert decided(builder) == (reapplied(move),)


def test_a_move_that_succeeded_creates_a_state_entry_that_releases_the_hold() -> None:
    builder = owing("awaiting_review", refused(SUBMIT, 3)).entered(LATER)
    builder = builder.held(HoldReason.ACTION_REFUSED, ENTERED)

    actions = decided(builder)

    assert [a for a in actions if isinstance(a, ReapplyStep | HoldTicket | DropPending)] == [
        DropPending(
            rule="tracker.action_made",
            reason='the transition "submit" of ALPHA-10 is already made: '
            "the ticket is awaiting_review",
            session=SESSION,
            attempt=Attempt(1),
            dropped=(refused(SUBMIT, 3),),
        )
    ]
    assert [a for a in actions if isinstance(a, ReleaseHold)] == [
        ReleaseHold(
            rule="ticket.release",
            reason="ALPHA-10 left the state entry it was held in (action_refused)",
            ticket=TEN,
            hold=HoldReason.ACTION_REFUSED,
        )
    ]


def test_a_human_move_of_the_held_ticket_releases_the_hold_and_supersedes_the_move() -> None:
    builder = owing("needs_human", refused(SUBMIT, 3)).entered(LATER)
    builder = builder.held(HoldReason.ACTION_REFUSED, ENTERED)

    actions = decided(builder)

    assert [a for a in actions if isinstance(a, ReapplyStep | HoldTicket)] == []
    assert [a for a in actions if isinstance(a, DropPending | ReleaseHold)] == [
        DropPending(
            rule="tracker.action_superseded",
            reason='the transition "submit" of ALPHA-10 is overtaken: the ticket is '
            "needs_human, not being_worked",
            session=SESSION,
            attempt=Attempt(1),
            dropped=(refused(SUBMIT, 3),),
        ),
        ReleaseHold(
            rule="ticket.release",
            reason="ALPHA-10 left the state entry it was held in (action_refused)",
            ticket=TEN,
            hold=HoldReason.ACTION_REFUSED,
        ),
    ]


@pytest.mark.parametrize("state", ["ready", "awaiting_review", "needs_human", "finished"])
def test_a_move_refused_at_the_limit_holds_nothing_once_the_ticket_left_its_source_state(
    state: str,
) -> None:
    actions = decided(owing(state, refused(SUBMIT, 9)))

    assert of_the_rule(actions) == []


def test_a_move_refused_at_the_limit_holds_nothing_while_the_status_is_unknown() -> None:
    builder = given().milestone("M3").ticket("ALPHA-10").in_status("Weird")
    builder = (
        builder.attempt_of("ALPHA-10")
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .ended(AttemptState.DELIVERED)
        .owing(refused(SUBMIT, 9))
    )

    actions = decided(builder)

    assert [a for a in actions if isinstance(a, HoldTicket)] == []


def test_a_pending_comment_never_holds_a_ticket() -> None:
    comment = PostComment(issue=TEN, kind=CommentKind.REVIEW_REPLIES, text="Changes addressed")

    actions = decided(owing("being_worked", comment))

    assert [a for a in actions if isinstance(a, HoldTicket)] == []


def test_the_move_that_reached_the_limit_holds_even_after_a_comment_and_a_move_below_it() -> None:
    comment = PostComment(issue=TEN, kind=CommentKind.REVIEW_REPLIES, text="Changes addressed")
    early = refused(BLOCK, 1)
    late = refused(SUBMIT, 3)

    actions = decided(owing("being_worked", comment, early, late))

    assert of_the_rule(actions) == list(hold_for("submit", 3, 3))


def test_two_moves_of_one_ticket_at_the_limit_hold_it_once_for_the_first() -> None:
    first, second = refused(SUBMIT, 3), refused(BLOCK, 4)

    actions = decided(owing("being_worked", first, second))

    assert of_the_rule(actions) == list(hold_for("submit", 3, 3))


def with_a_second_ticket(builder: SnapshotBuilder, state: str, move: MoveTicket) -> SnapshotBuilder:
    """ALPHA-11, in `state`, whose delivered session owes `move`."""
    ticket: SnapshotBuilder = getattr(builder.ticket("ALPHA-11"), state)()
    return (
        ticket.attempt_of("ALPHA-11")
        .in_situation(Situation.START_TICKET)
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .ended(AttemptState.DELIVERED)
        .owing(move)
    )


def test_two_tickets_whose_moves_reached_the_limit_are_each_held() -> None:
    other = MoveTicket(ticket=ELEVEN, transition=TransitionKey.SUBMIT, refusals=3)
    builder = with_a_second_ticket(owing("being_worked", refused(SUBMIT, 3)), "being_worked", other)

    actions = decided(builder)

    assert of_the_rule(actions) == [
        *hold_for("submit", 3, 3),
        *hold_for("submit", 3, 3, "ALPHA-11"),
    ]


def test_a_ticket_already_held_does_not_keep_another_from_being_held() -> None:
    other = MoveTicket(ticket=ELEVEN, transition=TransitionKey.SUBMIT, refusals=3)
    builder = owing("being_worked", refused(SUBMIT, 3)).held(HoldReason.ACTION_REFUSED)
    builder = with_a_second_ticket(builder, "being_worked", other)

    actions = decided(builder)

    assert of_the_rule(actions) == list(hold_for("submit", 3, 3, "ALPHA-11"))


def test_a_move_dropped_before_does_not_keep_a_refused_move_from_holding_its_ticket() -> None:
    other = MoveTicket(ticket=ELEVEN, transition=TransitionKey.SUBMIT, refusals=3)
    builder = with_a_second_ticket(owing("ready", refused(SUBMIT, 3)), "being_worked", other)

    actions = decided(builder)

    assert of_the_rule(actions) == list(hold_for("submit", 3, 3, "ALPHA-11"))


def test_a_hold_of_an_earlier_state_entry_is_released_before_the_ticket_is_held_again() -> None:
    builder = owing("being_worked", refused(SUBMIT, 3)).held(
        HoldReason.ORPHAN, ENTERED - timedelta(days=2)
    )

    actions = holds_of(decided(builder))

    assert actions == [
        ReleaseHold(
            rule="ticket.release",
            reason="ALPHA-10 left the state entry it was held in (orphan)",
            ticket=TEN,
            hold=HoldReason.ORPHAN,
        ),
        hold_for("submit", 3, 3)[0],
    ]


@generated(
    limit=st.integers(min_value=1, max_value=100),
    data=st.data(),
    state=st.sampled_from(["being_worked", "ready", "awaiting_review", "needs_human"]),
)
def test_no_hold_action_refused_is_decided_for_a_count_below_the_limit(
    limit: int, data: st.DataObject, state: str
) -> None:
    times = data.draw(st.integers(min_value=0, max_value=limit - 1))

    actions = decided(owing(state, refused(SUBMIT, times)), limit)

    assert [
        a for a in actions if isinstance(a, HoldTicket) and a.hold is HoldReason.ACTION_REFUSED
    ] == []
    assert [
        a for a in actions if isinstance(a, Notify) and a.rule == "tracker.action_refused"
    ] == []
