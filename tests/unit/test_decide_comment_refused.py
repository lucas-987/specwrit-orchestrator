from dataclasses import replace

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
    Severity,
    StartSession,
)
from orchestrator.core.model.tracker_actions import MoveTicket, PostComment
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.rules.decide import decide
from orchestrator.core.rules.refusals import comment_kind
from orchestrator.core.session.outcome import ADDRESSED, publication_links
from support.configs import a_project_config
from support.histories import BEFORE_START
from support.snapshots import ENTERED, SnapshotBuilder, given

TEN = TicketKey("ALPHA-10")
MILESTONE_ISSUE = TicketKey("ALPHA-903")
SUBMIT = MoveTicket(ticket=TEN, transition=TransitionKey.SUBMIT)
REPLIES = PostComment(issue=TEN, text="Changes addressed — see the pull request replies")
LINKS = PostComment(issue=MILESTONE_ISSUE, text="Pull requests of M3:\n- alpha: https://x/pull/1")
SESSION = SessionId("ALPHA-10")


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
    return decide(builder.build(), a_project_config(comment_refusals_before_drop=limit)).actions


def refused(comment: PostComment, times: int, status: int | None = 403) -> PostComment:
    return replace(comment, refusals=times, last_refusal=status)


def reapplied(action: MoveTicket | PostComment, what: str) -> ReapplyStep:
    return ReapplyStep(
        rule="tracker.reapply",
        reason=f"ALPHA-10-a1 still owes {what}",
        action=action,
        session=SESSION,
        attempt=Attempt(1),
    )


def drop(comment: PostComment, times: int, limit: int, session: SessionId = SESSION) -> DropPending:
    return DropPending(
        rule="tracker.comment_refused",
        reason=(
            f"the tracker refused the comment on {comment.issue} at {times} consecutive "
            f"reconciles, the limit being {limit}"
        ),
        session=session,
        attempt=Attempt(1),
        dropped=(comment,),
    )


def told(comment: PostComment, times: int, kind: str, last: str) -> Notify:
    return Notify(
        rule="tracker.comment_refused",
        reason="comment_refused",
        event="tracker.comment_dropped",
        severity=Severity.WARNING,
        subject=f"alpha:{comment.issue}",
        one_time=True,
        message=(
            f"The {kind} comment on {comment.issue} was dropped: the tracker refused it at "
            f"{times} consecutive reconciles, the last refusal being {last}. Text of the "
            f'comment, to post by hand: "{comment.text}". Check the permissions of the '
            "service account on the board: its moves will be refused next."
        ),
    )


@pytest.mark.parametrize(
    ("times", "limit"),
    [(2, 3), (0, 3), (0, 1), (99, 100)],
    ids=["2 of 3", "0 of 3", "0 of 1", "99 of 100"],
)
def test_a_comment_refused_below_the_limit_is_made_again(times: int, limit: int) -> None:
    comment = refused(REPLIES, times)

    assert decided(owing("being_worked", comment), limit) == (
        reapplied(comment, "a comment on ALPHA-10"),
    )


@pytest.mark.parametrize(
    ("times", "limit"),
    [(3, 3), (1, 1), (100, 100)],
    ids=["3 of 3", "1 of 1", "100 of 100"],
)
def test_a_comment_refused_at_the_limit_is_dropped_and_the_human_told(
    times: int, limit: int
) -> None:
    comment = refused(REPLIES, times)

    assert decided(owing("being_worked", comment), limit) == (
        drop(comment, times, limit),
        told(comment, times, "review replies", "HTTP 403"),
    )


@pytest.mark.parametrize(("times", "limit"), [(4, 3), (7, 1)], ids=["4 of 3", "7 of 1"])
def test_a_comment_refused_above_the_limit_is_dropped(times: int, limit: int) -> None:
    comment = refused(REPLIES, times)

    assert decided(owing("being_worked", comment), limit) == (
        drop(comment, times, limit),
        told(comment, times, "review replies", "HTTP 403"),
    )


def test_the_kind_of_a_comment_is_known_for_the_two_texts_the_code_leaves_pending() -> None:
    """Any other text is told as the pull request links: the only two comments kept pending
    are the replies to a review and the links of a publication."""
    replies = PostComment(issue=TEN, text=ADDRESSED)
    links = PostComment(issue=MILESTONE_ISSUE, text=publication_links(Milestone("M3"), ()))

    assert (comment_kind(replies), comment_kind(links)) == (
        "review replies",
        "pull request links",
    )


def test_a_dropped_comment_whose_last_refusal_gave_no_status_says_so() -> None:
    comment = refused(REPLIES, 3, status=None)

    assert decided(owing("being_worked", comment)) == (
        drop(comment, 3, 3),
        told(comment, 3, "review replies", "no status"),
    )


def publishing(*owed: PostComment) -> SnapshotBuilder:
    """The publication of M3, ended, owes `owed` on the milestone issue."""
    return (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .finished()
        .publish_attempt()
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .ended(AttemptState.DELIVERED)
        .owing(*owed)
    )


def test_a_refused_comment_on_the_milestone_issue_is_dropped_with_its_key_as_subject() -> None:
    comment = refused(LINKS, 3, status=404)
    without = decided(publishing())

    assert decided(publishing(comment)) == (
        drop(comment, 3, 3, session=SessionId("alpha-m3-publish")),
        told(comment, 3, "pull request links", "HTTP 404"),
        *without,
    )


def test_a_refused_comment_dropped_does_not_stop_the_moves_pending_after_it() -> None:
    comment = refused(REPLIES, 3)

    assert decided(owing("being_worked", comment, SUBMIT)) == (
        drop(comment, 3, 3),
        reapplied(SUBMIT, 'the transition "submit" of ALPHA-10'),
        told(comment, 3, "review replies", "HTTP 403"),
    )


def test_a_refused_comment_is_dropped_after_a_move_made_again_before_it() -> None:
    comment = refused(REPLIES, 3)

    assert decided(owing("being_worked", SUBMIT, comment)) == (
        reapplied(SUBMIT, 'the transition "submit" of ALPHA-10'),
        drop(comment, 3, 3),
        told(comment, 3, "review replies", "HTTP 403"),
    )


def test_a_refused_comment_dropped_leaves_the_actions_of_its_milestone_as_they_are() -> None:
    comment = refused(REPLIES, 3)
    without = decided(owing("ready"))

    with_comment = decided(owing("ready", comment))

    assert any(isinstance(a, StartSession) for a in without)
    assert with_comment == (
        drop(comment, 3, 3),
        told(comment, 3, "review replies", "HTTP 403"),
        *without,
    )


def test_a_refused_comment_holds_no_ticket() -> None:
    comment = refused(REPLIES, 100)

    assert [a for a in decided(owing("being_worked", comment)) if isinstance(a, HoldTicket)] == []


def test_two_refused_comments_are_each_dropped_and_told() -> None:
    other = refused(replace(LINKS, issue=TEN), 5)
    comment = refused(REPLIES, 3)

    assert decided(owing("being_worked", comment, other)) == (
        drop(comment, 3, 3),
        drop(other, 5, 3),
        told(comment, 3, "review replies", "HTTP 403"),
        told(other, 5, "pull request links", "HTTP 403"),
    )


@st.composite
def pending_comments(draw: st.DrawFn) -> tuple[PostComment, int]:
    comment = PostComment(
        issue=TEN,
        text=draw(st.sampled_from(["a", "b"])),
        refusals=draw(st.integers(min_value=0, max_value=120)),
        last_refusal=draw(st.sampled_from([None, 403, 404])),
    )
    return comment, draw(st.integers(min_value=1, max_value=100))


@generated(pending_comments(), st.sampled_from(["being_worked", "awaiting_review", "finished"]))
def test_no_ticket_hold_is_ever_decided_from_a_pending_comment(
    pending: tuple[PostComment, int], state: str
) -> None:
    comment, limit = pending

    actions = decided(owing(state, comment), limit)

    assert [a for a in actions if isinstance(a, HoldTicket)] == []
    assert any(isinstance(a, DropPending) for a in actions) == (comment.refusals >= limit)
