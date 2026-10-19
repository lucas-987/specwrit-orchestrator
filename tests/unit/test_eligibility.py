from collections.abc import Callable
from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.snapshot import HoldReason
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.rules.eligibility import dependency_order, failing_rules
from support.configs import a_project_config
from support.snapshots import ENTERED, NOW, SnapshotBuilder, given

STATE = "eligible.state"
SAME = "eligible.same_milestone_blockers"
OTHER = "eligible.other_blockers"
FREE = "eligible.milestone_free"
HELD = "eligible.not_held"
RUNNING = "eligible.project_running"
CAPACITY = "eligible.capacity"


def rules_of(builder: SnapshotBuilder, key: str, max_concurrent: int = 1) -> list[str]:
    config = a_project_config(max_concurrent=max_concurrent)
    return list(failing_rules(builder.build(), config)[TicketKey(key)])


def project_with_ready_ticket() -> SnapshotBuilder:
    return given().milestone("M3").ticket("ALPHA-10").ready()


def order_of(builder: SnapshotBuilder, milestone: str = "M3") -> list[str]:
    snapshot = builder.build()
    found = next(m for m in snapshot.milestones if m.key == Milestone(milestone))
    return [str(key) for key in dependency_order(found).tickets]


def cycle_of(builder: SnapshotBuilder, milestone: str = "M3") -> list[str]:
    snapshot = builder.build()
    found = next(m for m in snapshot.milestones if m.key == Milestone(milestone))
    return [str(key) for key in dependency_order(found).cycle]


def test_a_ready_ticket_with_nothing_in_its_way_is_eligible() -> None:
    assert rules_of(project_with_ready_ticket(), "ALPHA-10") == []


@pytest.mark.parametrize(
    ("state", "failing"),
    [
        pytest.param("not_ready", [STATE], id="not_ready"),
        pytest.param("being_worked", [STATE, FREE], id="being_worked"),
        pytest.param("needs_human", [STATE], id="needs_human"),
        pytest.param("awaiting_review", [STATE], id="awaiting_review"),
        pytest.param("changes_to_address", [STATE], id="changes_to_address"),
        pytest.param("finished", [STATE], id="finished"),
        pytest.param("unknown", [STATE], id="unknown"),
    ],
)
def test_only_a_ready_to_pick_ticket_passes_the_state_rule(state: str, failing: list[str]) -> None:
    builder = given().milestone("M3").ticket("ALPHA-10")
    if state == "unknown":
        builder.in_status("Parked")
    else:
        getattr(builder, state)()

    assert rules_of(builder, "ALPHA-10") == failing


@pytest.mark.parametrize(
    ("state", "failing"),
    [
        pytest.param("not_ready", [SAME], id="not_ready"),
        pytest.param("ready", [SAME], id="ready_to_pick"),
        pytest.param("being_worked", [SAME, FREE], id="being_worked"),
        pytest.param("needs_human", [SAME], id="needs_human"),
        pytest.param("awaiting_review", [], id="awaiting_review"),
        pytest.param("changes_to_address", [SAME], id="changes_to_address"),
        pytest.param("finished", [], id="finished"),
        pytest.param("unknown", [SAME], id="unknown"),
    ],
)
def test_a_blocker_of_the_same_milestone_must_be_delivered(state: str, failing: list[str]) -> None:
    builder = given().milestone("M3").ticket("ALPHA-9")
    if state == "unknown":
        builder.in_status("Parked")
    else:
        getattr(builder, state)()
    builder.ticket("ALPHA-10").ready().depends_on("ALPHA-9")

    assert rules_of(builder, "ALPHA-10") == failing


def test_one_undelivered_blocker_among_two_fails_the_rule() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-8").awaiting_review()
    builder.ticket("ALPHA-9").not_ready()
    builder.ticket("ALPHA-10").ready().depends_on("ALPHA-8", "ALPHA-9")

    assert rules_of(builder, "ALPHA-10") == [SAME]


def test_two_delivered_blockers_pass() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-8").awaiting_review()
    builder.ticket("ALPHA-9").finished()
    builder.ticket("ALPHA-10").ready().depends_on("ALPHA-8", "ALPHA-9")

    assert rules_of(builder, "ALPHA-10") == []


@pytest.mark.parametrize(
    ("state", "failing"),
    [
        pytest.param("not_ready", [OTHER], id="not_ready"),
        pytest.param("being_worked", [OTHER], id="being_worked"),
        pytest.param("needs_human", [OTHER], id="needs_human"),
        pytest.param("awaiting_review", [OTHER], id="awaiting_review"),
        pytest.param("changes_to_address", [OTHER], id="changes_to_address"),
        pytest.param("finished", [], id="finished"),
        pytest.param("unknown", [OTHER], id="unknown"),
    ],
)
def test_a_blocker_of_another_milestone_must_be_merged(state: str, failing: list[str]) -> None:
    builder = given().milestone("M2").ticket("ALPHA-4")
    if state == "unknown":
        builder.in_status("Parked")
    else:
        getattr(builder, state)()
    builder.milestone("M3").ticket("ALPHA-10").ready().depends_on("ALPHA-4")

    assert rules_of(builder, "ALPHA-10") == failing


def test_a_ticket_being_worked_in_its_milestone_blocks_it_even_without_a_session() -> None:
    builder = project_with_ready_ticket()
    builder.ticket("ALPHA-11").being_worked()

    assert rules_of(builder, "ALPHA-10") == [FREE]


def test_a_publishing_session_of_the_milestone_blocks_it_though_its_tickets_are_in_review() -> None:
    builder = project_with_ready_ticket()
    builder.ticket("ALPHA-11").awaiting_review()
    builder.publish_attempt().running()

    assert rules_of(builder, "ALPHA-10", max_concurrent=2) == [FREE]


def test_an_ended_session_of_the_milestone_does_not_block_it() -> None:
    builder = project_with_ready_ticket()
    builder.ticket("ALPHA-11").awaiting_review()
    builder.attempt_of("ALPHA-11").running().ended(AttemptState.DELIVERED)

    assert rules_of(builder, "ALPHA-10") == []


def test_a_ticket_being_worked_in_another_milestone_does_not_block_the_milestone() -> None:
    builder = project_with_ready_ticket()
    builder.milestone("M4").ticket("ALPHA-20").being_worked()

    assert rules_of(builder, "ALPHA-10") == []


def test_a_session_of_another_milestone_does_not_block_the_milestone() -> None:
    builder = project_with_ready_ticket()
    builder.milestone("M4").ticket("ALPHA-20").being_worked()
    builder.attempt_of("ALPHA-20").running()

    assert rules_of(builder, "ALPHA-10", max_concurrent=2) == []


@pytest.mark.parametrize(
    ("max_concurrent", "failing"),
    [
        pytest.param(1, [CAPACITY], id="full"),
        pytest.param(2, [], id="one-slot-left"),
    ],
)
def test_a_session_slot_must_be_free(max_concurrent: int, failing: list[str]) -> None:
    builder = project_with_ready_ticket()
    builder.milestone("M4").ticket("ALPHA-20").being_worked()
    builder.attempt_of("ALPHA-20").running()

    assert rules_of(builder, "ALPHA-10", max_concurrent=max_concurrent) == failing


def test_two_sessions_fill_two_slots() -> None:
    builder = project_with_ready_ticket()
    builder.milestone("M4").ticket("ALPHA-20").being_worked()
    builder.attempt_of("ALPHA-20").running()
    builder.milestone("M5").ticket("ALPHA-30").being_worked()
    builder.attempt_of("ALPHA-30").running()

    assert rules_of(builder, "ALPHA-10", max_concurrent=2) == [CAPACITY]


def test_several_attempts_of_one_session_take_one_slot() -> None:
    builder = project_with_ready_ticket()
    builder.milestone("M4").ticket("ALPHA-20").being_worked()
    builder.attempt_of("ALPHA-20").running()
    builder.attempt_of("ALPHA-20").running()

    assert rules_of(builder, "ALPHA-10", max_concurrent=2) == []


def test_an_ended_session_takes_no_slot() -> None:
    builder = project_with_ready_ticket()
    builder.milestone("M4").ticket("ALPHA-20").awaiting_review()
    builder.attempt_of("ALPHA-20").running().ended(AttemptState.DELIVERED)

    assert rules_of(builder, "ALPHA-10") == []


def test_a_collecting_session_takes_a_slot() -> None:
    builder = project_with_ready_ticket()
    builder.milestone("M4").ticket("ALPHA-20").being_worked()
    builder.attempt_of("ALPHA-20").running().collecting()

    assert rules_of(builder, "ALPHA-10") == [CAPACITY]


def test_a_requested_session_takes_a_slot() -> None:
    builder = project_with_ready_ticket()
    builder.milestone("M4").ticket("ALPHA-20").ready()
    builder.attempt_of("ALPHA-20")

    assert rules_of(builder, "ALPHA-10") == [CAPACITY]


@pytest.mark.parametrize("reason", list(HoldReason), ids=lambda reason: reason.value)
def test_a_held_ticket_is_not_eligible(reason: HoldReason) -> None:
    builder = project_with_ready_ticket().held(reason)

    assert rules_of(builder, "ALPHA-10") == [HELD]


def test_a_hold_ends_when_the_ticket_enters_a_new_state_entry() -> None:
    builder = project_with_ready_ticket().held(
        HoldReason.ORPHAN, state_entered_at=ENTERED - timedelta(hours=1)
    )

    assert rules_of(builder, "ALPHA-10") == []


def test_a_hold_on_another_ticket_does_not_hold_this_one() -> None:
    builder = project_with_ready_ticket()
    builder.ticket("ALPHA-11").ready().held(HoldReason.BUDGET_EXHAUSTED)

    assert rules_of(builder, "ALPHA-10") == []
    assert rules_of(builder, "ALPHA-11") == [HELD]


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param(lambda b: b.paused(), id="paused-manually"),
        pytest.param(
            lambda b: b.paused_until(NOW + timedelta(hours=1)), id="paused-by-usage-limit"
        ),
        pytest.param(lambda b: b.failing_precondition("git.reachable"), id="degraded"),
        pytest.param(lambda b: b.kill_switch(), id="kill-switch"),
    ],
)
def test_a_paused_or_degraded_project_or_the_kill_switch_stops_every_ticket(
    setup: Callable[[SnapshotBuilder], SnapshotBuilder],
) -> None:
    assert rules_of(setup(project_with_ready_ticket()), "ALPHA-10") == [RUNNING]


def test_a_ticket_depending_on_a_needs_human_ticket_through_a_third_is_not_eligible() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10").needs_human()
    builder.ticket("ALPHA-11").ready().depends_on("ALPHA-10")
    builder.ticket("ALPHA-12").ready().depends_on("ALPHA-11")
    builder.ticket("ALPHA-13").ready()

    assert rules_of(builder, "ALPHA-12") == [SAME]
    assert rules_of(builder, "ALPHA-13") == []


def test_a_ticket_depending_on_a_delivered_ticket_that_waits_on_a_needs_human_one_is_eligible() -> (
    None
):
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10").needs_human()
    builder.ticket("ALPHA-11").awaiting_review().depends_on("ALPHA-10")
    builder.ticket("ALPHA-12").ready().depends_on("ALPHA-11")

    assert rules_of(builder, "ALPHA-12") == []


def test_an_unknown_ticket_is_never_eligible_and_blocks_what_depends_on_it() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10").in_status("Parked")
    builder.ticket("ALPHA-11").ready().depends_on("ALPHA-10")

    assert rules_of(builder, "ALPHA-10") == [STATE]
    assert rules_of(builder, "ALPHA-11") == [SAME]


def test_an_unknown_ticket_does_not_use_the_milestone_or_a_slot() -> None:
    builder = project_with_ready_ticket()
    builder.ticket("ALPHA-11").in_status("Parked")

    assert rules_of(builder, "ALPHA-10") == []


def test_every_failing_rule_is_reported_in_the_order_of_the_rules() -> None:
    builder = given().milestone("M2").ticket("ALPHA-4").awaiting_review()
    builder.milestone("M4").ticket("ALPHA-20").being_worked()
    builder.attempt_of("ALPHA-20").running()
    builder.milestone("M3").ticket("ALPHA-9").being_worked()
    builder.ticket("ALPHA-10").not_ready().depends_on("ALPHA-4", "ALPHA-9")
    builder.held(HoldReason.ORPHAN).kill_switch()

    assert rules_of(builder, "ALPHA-10") == [STATE, SAME, OTHER, FREE, HELD, RUNNING, CAPACITY]


def test_every_ticket_of_every_milestone_gets_its_failing_rules() -> None:
    builder = given().milestone("M2").ticket("ALPHA-4").finished()
    builder.milestone("M3").ticket("ALPHA-10").ready().depends_on("ALPHA-4")
    builder.ticket("ALPHA-11").not_ready()

    verdicts = failing_rules(builder.build(), a_project_config())

    assert dict(verdicts) == {
        TicketKey("ALPHA-4"): (STATE,),
        TicketKey("ALPHA-10"): (),
        TicketKey("ALPHA-11"): (STATE,),
    }


def test_eligible_tickets_are_ordered_by_dependency() -> None:
    """The order of a milestone puts a blocker before what it blocks."""
    builder = given().milestone("M3")
    builder.ticket("ALPHA-13").ready()
    builder.ticket("ALPHA-12").ready()
    builder.ticket("ALPHA-14").ready().blocks("ALPHA-12")

    assert order_of(builder) == ["ALPHA-13", "ALPHA-14", "ALPHA-12"]


def test_a_blocker_comes_before_the_ticket_it_blocks_whatever_the_rank() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-11").rank("z")
    builder.ticket("ALPHA-10").rank("a").depends_on("ALPHA-11")

    assert order_of(builder) == ["ALPHA-11", "ALPHA-10"]


def test_independent_tickets_are_ordered_by_rank() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10").rank("c")
    builder.ticket("ALPHA-11").rank("a")
    builder.ticket("ALPHA-12").rank("b")

    assert order_of(builder) == ["ALPHA-11", "ALPHA-12", "ALPHA-10"]


def test_equal_ranks_are_ordered_by_the_number_of_the_key_not_by_its_text() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10").rank("a")
    builder.ticket("ALPHA-9").rank("a")
    builder.ticket("ALPHA-100").rank("a")

    assert order_of(builder) == ["ALPHA-9", "ALPHA-10", "ALPHA-100"]


def test_equal_ranks_and_numbers_are_ordered_by_the_key() -> None:
    builder = given().milestone("M3")
    builder.ticket("BETA-5").rank("a")
    builder.ticket("ALPHA-5").rank("a")

    assert order_of(builder) == ["ALPHA-5", "BETA-5"]


def test_the_rank_wins_over_the_number() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-9").rank("b")
    builder.ticket("ALPHA-10").rank("a")

    assert order_of(builder) == ["ALPHA-10", "ALPHA-9"]


def test_a_dependency_on_another_milestone_does_not_enter_the_order() -> None:
    builder = given().milestone("M2").ticket("ALPHA-4").ready()
    builder.milestone("M3").ticket("ALPHA-10").rank("a").depends_on("ALPHA-4")
    builder.ticket("ALPHA-11").rank("b")

    assert order_of(builder, "M3") == ["ALPHA-10", "ALPHA-11"]
    assert order_of(builder, "M2") == ["ALPHA-4"]


def test_tickets_of_two_milestones_depending_on_each_other_make_no_cycle() -> None:
    builder = given().milestone("M2").ticket("ALPHA-4").ready()
    builder.milestone("M3").ticket("ALPHA-10").ready().depends_on("ALPHA-4")
    builder.milestone("M2").ticket("ALPHA-4").depends_on("ALPHA-10")

    assert cycle_of(builder, "M3") == []
    assert cycle_of(builder, "M2") == []
    assert order_of(builder, "M3") == ["ALPHA-10"]


def test_an_acyclic_milestone_has_no_cycle() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10")
    builder.ticket("ALPHA-11").depends_on("ALPHA-10")

    assert cycle_of(builder) == []


def test_a_milestone_without_ticket_has_an_empty_order() -> None:
    assert order_of(given().milestone("M3")) == []


def test_two_tickets_depending_on_each_other_are_a_cycle() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10").ready()
    builder.ticket("ALPHA-11").ready().depends_on("ALPHA-10")
    builder.ticket("ALPHA-10").depends_on("ALPHA-11")

    assert cycle_of(builder) == ["ALPHA-10", "ALPHA-11"]


def test_three_tickets_in_a_ring_are_a_cycle() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-12").rank("c")
    builder.ticket("ALPHA-10").rank("a").depends_on("ALPHA-12")
    builder.ticket("ALPHA-11").rank("b").depends_on("ALPHA-10")
    builder.ticket("ALPHA-12").depends_on("ALPHA-11")

    assert cycle_of(builder) == ["ALPHA-10", "ALPHA-11", "ALPHA-12"]


def test_a_ticket_depending_on_itself_is_a_cycle() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10").depends_on("ALPHA-10")

    assert cycle_of(builder) == ["ALPHA-10"]


def test_a_cycle_among_not_ready_tickets_is_still_reported() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10").not_ready()
    builder.ticket("ALPHA-11").not_ready().depends_on("ALPHA-10")
    builder.ticket("ALPHA-10").depends_on("ALPHA-11")

    assert cycle_of(builder) == ["ALPHA-10", "ALPHA-11"]


def test_the_cycle_names_only_the_tickets_in_it() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-1")
    builder.ticket("ALPHA-10")
    builder.ticket("ALPHA-11").depends_on("ALPHA-10")
    builder.ticket("ALPHA-10").depends_on("ALPHA-11", "ALPHA-1")
    builder.ticket("ALPHA-12").depends_on("ALPHA-11")

    assert cycle_of(builder) == ["ALPHA-10", "ALPHA-11"]


def test_two_cycles_are_both_named() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10")
    builder.ticket("ALPHA-11").depends_on("ALPHA-10")
    builder.ticket("ALPHA-10").depends_on("ALPHA-11")
    builder.ticket("ALPHA-20")
    builder.ticket("ALPHA-21").depends_on("ALPHA-20")
    builder.ticket("ALPHA-20").depends_on("ALPHA-21")

    assert cycle_of(builder) == ["ALPHA-10", "ALPHA-11", "ALPHA-20", "ALPHA-21"]


def test_a_ticket_between_two_cycles_is_not_in_a_cycle() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-10")
    builder.ticket("ALPHA-11").depends_on("ALPHA-10")
    builder.ticket("ALPHA-10").depends_on("ALPHA-11")
    builder.ticket("ALPHA-15").depends_on("ALPHA-10")
    builder.ticket("ALPHA-20").depends_on("ALPHA-15")
    builder.ticket("ALPHA-21").depends_on("ALPHA-20")
    builder.ticket("ALPHA-20").depends_on("ALPHA-21")

    assert cycle_of(builder) == ["ALPHA-10", "ALPHA-11", "ALPHA-20", "ALPHA-21"]


def test_tickets_in_or_behind_a_cycle_are_left_out_of_the_order() -> None:
    builder = given().milestone("M3")
    builder.ticket("ALPHA-9")
    builder.ticket("ALPHA-10")
    builder.ticket("ALPHA-11").depends_on("ALPHA-10")
    builder.ticket("ALPHA-10").depends_on("ALPHA-11")
    builder.ticket("ALPHA-12").depends_on("ALPHA-11")
    builder.ticket("ALPHA-13")

    assert order_of(builder) == ["ALPHA-9", "ALPHA-13"]
    assert cycle_of(builder) == ["ALPHA-10", "ALPHA-11"]
