from orchestrator.adapters.store_sqlite.codec import tracker_action_from_json, tracker_action_json
from orchestrator.core.model.tracker_actions import CommentKind, MoveTicket, PostComment
from orchestrator.core.model.values import TicketKey
from orchestrator.core.model.workflow import TransitionKey


def test_a_move_stored_without_a_count_has_no_refusal() -> None:
    stored = {"kind": "transition", "ticket": "ALPHA-10", "transition": "submit"}

    assert tracker_action_from_json(stored) == MoveTicket(
        ticket=TicketKey("ALPHA-10"), transition=TransitionKey.SUBMIT
    )


def test_a_move_is_stored_and_read_back_with_its_refusals() -> None:
    move = MoveTicket(ticket=TicketKey("ALPHA-10"), transition=TransitionKey.BLOCK, refusals=4)

    assert tracker_action_json(move) == {
        "kind": "transition",
        "ticket": "ALPHA-10",
        "transition": "block",
        "refusals": 4,
    }
    assert tracker_action_from_json(tracker_action_json(move)) == move


def test_a_comment_stored_without_a_count_has_no_refusal() -> None:
    stored = {
        "kind": "comment",
        "issue": "ALPHA-10",
        "comment_kind": "review_replies",
        "text": "Changes addressed",
    }

    assert tracker_action_from_json(stored) == PostComment(
        issue=TicketKey("ALPHA-10"), kind=CommentKind.REVIEW_REPLIES, text="Changes addressed"
    )


def test_a_comment_is_stored_and_read_back_with_its_refusals_and_the_last_status() -> None:
    comment = PostComment(
        issue=TicketKey("ALPHA-10"),
        kind=CommentKind.REVIEW_REPLIES,
        text="Changes addressed",
        refusals=2,
        last_refusal=403,
    )

    assert tracker_action_json(comment) == {
        "kind": "comment",
        "issue": "ALPHA-10",
        "comment_kind": "review_replies",
        "text": "Changes addressed",
        "refusals": 2,
        "last_refusal": 403,
    }
    assert tracker_action_from_json(tracker_action_json(comment)) == comment
