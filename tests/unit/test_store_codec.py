from orchestrator.adapters.store_sqlite.codec import tracker_action_from_json, tracker_action_json
from orchestrator.core.model.tracker_actions import MoveTicket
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
