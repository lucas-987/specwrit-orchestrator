import pytest

from orchestrator.core.model.decision import Decision, MilestonePhase, Notify, Severity
from orchestrator.core.model.values import Milestone
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config
from support.snapshots import SnapshotBuilder, given

M3 = Milestone("M3")
M4 = Milestone("M4")


def reconcile(builder: SnapshotBuilder) -> Decision:
    return decide(builder.build(), a_project_config())


def unknown_notice(ticket: str, status: str) -> Notify:
    return Notify(
        rule="ticket.unknown_status",
        reason=f'{ticket} is in the status "{status}", which the mapping does not list',
        event="ticket.unknown_status",
        severity=Severity.WARNING,
        subject=f"alpha:{ticket}:{status}",
        one_time=True,
    )


@pytest.mark.scenario("M1-S25")
def test_a_ticket_in_an_unknown_status_is_ignored_and_reported_once() -> None:
    """A ticket in an unknown status is ignored and reported once."""
    builder = given().milestone("M3").ticket("ALPHA-7").in_status("Archived")

    first = reconcile(builder)
    second = reconcile(builder)

    assert first.actions == second.actions == (unknown_notice("ALPHA-7", "Archived"),)
    assert first.phases == {M3: MilestonePhase.PLANNED}


def test_an_unknown_ticket_does_not_keep_a_milestone_of_not_ready_tickets_from_being_planned() -> (
    None
):
    builder = (
        given()
        .milestone("M3")
        .ticket("ALPHA-7")
        .in_status("Archived")
        .ticket("ALPHA-8")
        .not_ready()
    )

    assert reconcile(builder).phases == {M3: MilestonePhase.PLANNED}


def test_an_unknown_ticket_is_left_out_of_what_the_milestone_waits_for() -> None:
    builder = (
        given()
        .milestone("M3")
        .ticket("ALPHA-7")
        .in_status("Archived")
        .ticket("ALPHA-8")
        .needs_human()
    )

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.AWAITING_HUMAN}
    assert decision.actions == (
        unknown_notice("ALPHA-7", "Archived"),
        Notify(
            rule="milestone.awaiting_human",
            reason="M3 waits for the human: ALPHA-8 needs_human",
            event="milestone.awaiting_human",
            severity=Severity.INFO,
            subject="alpha:M3",
            one_time=True,
        ),
    )


def test_each_unknown_ticket_is_reported_with_its_own_status_in_milestone_order() -> None:
    builder = (
        given()
        .milestone("M4")
        .ticket("ALPHA-9")
        .in_status("Archived")
        .milestone("M3")
        .ticket("ALPHA-7")
        .in_status("Parked")
        .ticket("ALPHA-8")
        .in_status("Archived")
    )

    assert reconcile(builder).actions == (
        unknown_notice("ALPHA-7", "Parked"),
        unknown_notice("ALPHA-8", "Archived"),
        unknown_notice("ALPHA-9", "Archived"),
    )


@pytest.mark.parametrize("overlay", ["paused", "kill-switch"])
def test_an_unknown_ticket_is_reported_under_an_overlay(overlay: str) -> None:
    builder = given().milestone("M3").ticket("ALPHA-7").in_status("Archived")
    builder = builder.paused() if overlay == "paused" else builder.kill_switch()

    assert reconcile(builder).actions == (unknown_notice("ALPHA-7", "Archived"),)
