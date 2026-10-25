from datetime import datetime, timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import (
    Action,
    Decision,
    EligibilityRule,
    EndPause,
    MilestonePhase,
    Notify,
    RecordOutcome,
    Severity,
    StartSession,
)
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import HoldReason, Snapshot
from orchestrator.core.model.tracker_actions import CommentKind, MoveTicket, PostComment
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.rules.decide import decide
from orchestrator.core.session.profiles import MissingValue
from support.configs import a_project_config, with_situation
from support.snapshots import ENTERED, NOW, SnapshotBuilder, given

M3 = Milestone("M3")
M4 = Milestone("M4")


def a_config(max_concurrent: int = 1) -> ProjectConfig:
    return with_situation(
        a_project_config(max_concurrent=max_concurrent),
        Situation.START_TICKET,
        argv=("--ticket", "{ticket}", "--tag", "{project}-{milestone_lower}-{session}-a{attempt}"),
        prepare=("sync", "build"),
        timeout=timedelta(hours=2),
    )


def reconcile(builder: SnapshotBuilder, max_concurrent: int = 1) -> Decision:
    return decide(builder.build(), a_config(max_concurrent))


def start_of(ticket: str, milestone: str, attempt: int = 1) -> StartSession:
    key = TicketKey(ticket)
    return StartSession(
        rule="ticket.start",
        reason=f"{ticket} is the first eligible ticket of {milestone}",
        situation=Situation.START_TICKET,
        ticket=key,
        milestone=Milestone(milestone),
        session=SessionId(ticket),
        attempt=Attempt(attempt),
        profile="work",
        argv=(
            "--ticket",
            ticket,
            "--tag",
            f"alpha-{milestone.lower()}-{ticket}-a{attempt}",
        ),
        prepare=("sync", "build"),
        timeout=timedelta(hours=2),
        tracker_actions=(
            MoveTicket(ticket=key, transition=TransitionKey.START),
            PostComment(issue=key, kind=CommentKind.PICKED_UP, text="Picked up"),
        ),
    )


def pause_ended(until: datetime) -> EndPause:
    return EndPause(rule="project.resume", reason=f"the pause until {until.isoformat()} has passed")


def first_session_of(milestone: str) -> Notify:
    return Notify(
        rule="milestone.started",
        reason=f"first session of {milestone}",
        event="milestone.started",
        severity=Severity.INFO,
        subject=f"alpha:{milestone}",
        one_time=True,
    )


def awaiting_human_of(milestone: str, waiting: str) -> Notify:
    return Notify(
        rule="milestone.awaiting_human",
        reason=f"{milestone} waits for the human: {waiting}",
        event="milestone.awaiting_human",
        severity=Severity.INFO,
        subject=f"alpha:{milestone}",
        one_time=True,
    )


def degraded(name: str, reason: str, rule: str = "project.degraded") -> Notify:
    return Notify(
        rule=rule,
        reason=reason,
        event="project.degraded",
        severity=Severity.CRITICAL,
        subject=f"alpha:{name}",
        one_time=False,
    )


def m3() -> SnapshotBuilder:
    return given().milestone("M3")


@pytest.mark.scenario("M1-S01")
def test_a_ready_ticket_without_dependencies_is_started() -> None:
    """A ready ticket without dependencies is started."""
    decision = reconcile(m3().ticket("ALPHA-10").ready())

    assert decision.actions == (start_of("ALPHA-10", "M3"), first_session_of("M3"))
    assert decision.phases == {M3: MilestonePhase.IMPLEMENTING}


@pytest.mark.scenario("M1-S02")
def test_a_dependency_awaiting_review_in_the_same_milestone_does_not_block() -> None:
    """A dependency awaiting review in the same milestone does not block."""
    builder = (
        m3().ticket("ALPHA-10").awaiting_review().ticket("ALPHA-11").ready().depends_on("ALPHA-10")
    )

    assert reconcile(builder).actions == (start_of("ALPHA-11", "M3"), first_session_of("M3"))


@pytest.mark.scenario("M1-S03")
def test_a_dependency_in_another_milestone_must_be_finished() -> None:
    """A dependency in another milestone must be finished."""
    builder = (
        given()
        .milestone("M2")
        .ticket("ALPHA-4")
        .awaiting_review()
        .milestone("M3")
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-4")
    )

    decision = reconcile(builder)

    started = [a for a in decision.actions if isinstance(a, StartSession)]
    assert [a.ticket for a in started] == [None]
    assert decision.failing_rules[TicketKey("ALPHA-11")] == (EligibilityRule.OTHER_BLOCKERS,)


@pytest.mark.scenario("M1-S04")
def test_nothing_starts_while_a_ticket_of_the_milestone_is_being_worked() -> None:
    """Nothing starts while a ticket of the milestone is being worked."""
    builder = (
        m3()
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .running()
        .ticket("ALPHA-12")
        .ready()
    )

    decision = reconcile(builder, max_concurrent=2)

    assert decision.actions == ()
    assert decision.phases == {M3: MilestonePhase.IMPLEMENTING}
    assert decision.failing_rules[TicketKey("ALPHA-12")] == (EligibilityRule.MILESTONE_FREE,)


@pytest.mark.scenario("M1-S05")
def test_a_ticket_waiting_for_the_human_stops_only_its_dependants() -> None:
    """A ticket waiting for the human stops only its dependants."""
    builder = (
        m3()
        .ticket("ALPHA-10")
        .needs_human()
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-10")
        .ticket("ALPHA-12")
        .ready()
    )

    decision = reconcile(builder)

    assert decision.actions == (start_of("ALPHA-12", "M3"), first_session_of("M3"))
    assert decision.failing_rules[TicketKey("ALPHA-11")] == (
        EligibilityRule.SAME_MILESTONE_BLOCKERS,
    )


def ready_tickets_of_s06(delivered: tuple[str, ...]) -> SnapshotBuilder:
    builder = m3()
    for key in ("ALPHA-13", "ALPHA-12", "ALPHA-14"):
        builder = builder.ticket(key).ready()
        if key in delivered:
            builder = builder.awaiting_review()
    return builder.ticket("ALPHA-14").blocks("ALPHA-12")


@pytest.mark.scenario("M1-S06")
def test_eligible_tickets_are_taken_in_dependency_order() -> None:
    """Eligible tickets are taken in dependency order."""
    rounds = [
        ((), "ALPHA-13"),
        (("ALPHA-13",), "ALPHA-14"),
        (("ALPHA-13", "ALPHA-14"), "ALPHA-12"),
    ]

    for delivered, expected in rounds:
        decision = reconcile(ready_tickets_of_s06(delivered))

        assert decision.actions == (start_of(expected, "M3"), first_session_of("M3"))


@pytest.mark.scenario("M1-S07")
def test_a_dependency_cycle_degrades_the_milestone() -> None:
    """A dependency cycle degrades the milestone."""
    builder = (
        m3()
        .ticket("ALPHA-10")
        .ready()
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-10")
        .ticket("ALPHA-10")
        .depends_on("ALPHA-11")
    )

    decision = reconcile(builder)

    assert decision.actions == (cycle_notice("M3", "ALPHA-10, ALPHA-11"),)


def cycle_notice(milestone: str, tickets: str) -> Notify:
    return degraded(
        f"dependency_cycle:{milestone}",
        f"{milestone} has a dependency cycle between {tickets}",
        rule="milestone.dependency_cycle",
    )


def a_cycle_in_m3() -> SnapshotBuilder:
    return (
        m3()
        .ticket("ALPHA-10")
        .ready()
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-10")
        .ticket("ALPHA-10")
        .depends_on("ALPHA-11")
    )


def test_a_cycle_in_one_milestone_does_not_stop_another_milestone_from_starting() -> None:
    builder = a_cycle_in_m3().milestone("M4").ticket("ALPHA-20").ready()

    decision = reconcile(builder, max_concurrent=2)

    assert decision.actions == (
        cycle_notice("M3", "ALPHA-10, ALPHA-11"),
        start_of("ALPHA-20", "M4"),
        first_session_of("M4"),
    )


def test_a_ticket_outside_the_cycle_does_not_start_in_the_degraded_milestone() -> None:
    builder = a_cycle_in_m3().ticket("ALPHA-12").ready()

    decision = reconcile(builder)

    assert decision.actions == (cycle_notice("M3", "ALPHA-10, ALPHA-11"),)
    assert decision.failing_rules[TicketKey("ALPHA-12")] == ()


def two_milestones() -> SnapshotBuilder:
    return m3().ticket("ALPHA-10").ready().milestone("M4").ticket("ALPHA-20").ready()


def test_one_slot_gives_a_start_to_the_first_milestone_only() -> None:
    decision = reconcile(two_milestones(), max_concurrent=1)

    assert decision.actions == (start_of("ALPHA-10", "M3"), first_session_of("M3"))
    assert decision.phases == {M3: MilestonePhase.IMPLEMENTING, M4: MilestonePhase.IMPLEMENTING}


def test_two_slots_give_a_start_to_each_milestone() -> None:
    decision = reconcile(two_milestones(), max_concurrent=2)

    assert decision.actions == (
        start_of("ALPHA-10", "M3"),
        first_session_of("M3"),
        start_of("ALPHA-20", "M4"),
        first_session_of("M4"),
    )


def test_milestones_are_taken_in_numeric_order() -> None:
    builder = (
        given()
        .milestone("M10")
        .ticket("ALPHA-30")
        .ready()
        .milestone("M2")
        .ticket("ALPHA-5")
        .ready()
    )

    assert reconcile(builder).actions == (start_of("ALPHA-5", "M2"), first_session_of("M2"))


def test_a_session_running_in_another_milestone_takes_the_only_slot() -> None:
    builder = (
        m3()
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .running()
        .milestone("M4")
        .ticket("ALPHA-20")
        .ready()
    )

    assert reconcile(builder, max_concurrent=1).actions == ()


def test_the_second_attempt_of_a_session_name_is_numbered_a2() -> None:
    builder = m3().ticket("ALPHA-10").ready().attempt_of("ALPHA-10").ended(AttemptState.FAILED)

    assert reconcile(builder).actions == (start_of("ALPHA-10", "M3", attempt=2),)


def test_milestone_started_is_emitted_with_the_first_session_of_a_milestone_only() -> None:
    first = reconcile(m3().ticket("ALPHA-10").ready())
    later = reconcile(
        m3()
        .ticket("ALPHA-10")
        .awaiting_review()
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-10")
        .attempt_of("ALPHA-10")
        .ended(AttemptState.DELIVERED)
    )

    assert first.actions == (start_of("ALPHA-10", "M3"), first_session_of("M3"))
    assert later.actions == (start_of("ALPHA-11", "M3"),)


def test_a_manually_paused_project_starts_nothing_and_still_derives_the_phases() -> None:
    decision = reconcile(m3().ticket("ALPHA-10").ready().paused())

    assert decision.actions == ()
    assert decision.phases == {M3: MilestonePhase.IMPLEMENTING}


@pytest.mark.parametrize(
    ("until", "expected"),
    [
        pytest.param(
            timedelta(seconds=-1),
            (
                pause_ended(NOW - timedelta(seconds=1)),
                start_of("ALPHA-10", "M3"),
                first_session_of("M3"),
            ),
            id="passed",
        ),
        pytest.param(
            timedelta(0),
            (pause_ended(NOW), start_of("ALPHA-10", "M3"), first_session_of("M3")),
            id="equal-to-now",
        ),
        pytest.param(timedelta(seconds=1), (), id="not-yet"),
    ],
)
def test_a_usage_limit_pause_blocks_until_its_reset_time(
    until: timedelta, expected: tuple[Action, ...]
) -> None:
    builder = m3().ticket("ALPHA-10").ready().paused_until(NOW + until)

    assert reconcile(builder).actions == expected


def test_the_kill_switch_stops_starts_with_no_session_running() -> None:
    decision = reconcile(m3().ticket("ALPHA-10").ready().kill_switch())

    assert decision.actions == ()
    assert decision.phases == {M3: MilestonePhase.IMPLEMENTING}


def test_a_failed_precondition_degrades_the_project_and_is_reported() -> None:
    builder = m3().ticket("ALPHA-10").ready().failing_precondition("workspace_missing")

    assert reconcile(builder).actions == (
        degraded("workspace_missing", "precondition failed: workspace_missing"),
    )


def test_each_failed_precondition_is_reported() -> None:
    builder = (
        m3()
        .ticket("ALPHA-10")
        .ready()
        .failing_precondition("workspace_missing")
        .failing_precondition("image_missing")
    )

    assert reconcile(builder).actions == (
        degraded("workspace_missing", "precondition failed: workspace_missing"),
        degraded("image_missing", "precondition failed: image_missing"),
    )


def stopped_with_a_session_running(overlay: str) -> SnapshotBuilder:
    builder = (
        m3()
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .running()
        .milestone("M4")
        .ticket("ALPHA-20")
        .ready()
    )
    if overlay == "paused":
        return builder.paused()
    if overlay == "degraded":
        return builder.failing_precondition("workspace_missing")
    return builder.kill_switch()


@pytest.mark.scenario("M1-S24")
@pytest.mark.parametrize(
    ("overlay", "notices"),
    [
        pytest.param("paused", (), id="paused-by-the-operator"),
        pytest.param(
            "degraded",
            (degraded("workspace_missing", "precondition failed: workspace_missing"),),
            id="degraded-by-a-precondition",
        ),
        pytest.param("kill-switch", (), id="kill-switch-on"),
    ],
)
def test_a_paused_degraded_or_stopped_pipeline_starts_nothing_and_lets_sessions_finish(
    overlay: str, notices: tuple[Notify, ...]
) -> None:
    """A paused, degraded or stopped pipeline starts nothing, and lets sessions finish."""
    decision = reconcile(stopped_with_a_session_running(overlay), max_concurrent=2)

    assert decision.actions == notices
    assert decision.phases == {M3: MilestonePhase.IMPLEMENTING, M4: MilestonePhase.IMPLEMENTING}


def test_a_milestone_waiting_for_the_human_starts_nothing_and_is_reported() -> None:
    builder = m3().ticket("ALPHA-10").needs_human().ticket("ALPHA-11").not_ready()

    decision = reconcile(builder)

    assert decision.actions == (
        awaiting_human_of("M3", "ALPHA-10 needs_human, ALPHA-11 not_ready"),
    )
    assert decision.phases == {M3: MilestonePhase.AWAITING_HUMAN}


def test_a_milestone_waiting_for_the_human_reports_the_same_subject_each_reconcile() -> None:
    builder = m3().ticket("ALPHA-10").needs_human()

    first = reconcile(builder)
    second = reconcile(builder)

    assert first.actions == second.actions == (awaiting_human_of("M3", "ALPHA-10 needs_human"),)


def test_a_milestone_whose_only_ready_ticket_is_held_waits_for_the_human() -> None:
    builder = m3().ticket("ALPHA-10").ready().held(HoldReason.BUDGET_EXHAUSTED)

    decision = reconcile(builder)

    assert decision.actions == (awaiting_human_of("M3", "ALPHA-10 ready_to_pick"),)
    assert decision.phases == {M3: MilestonePhase.AWAITING_HUMAN}


def test_a_milestone_whose_tickets_are_all_not_ready_is_planned() -> None:
    builder = m3().ticket("ALPHA-10").not_ready().ticket("ALPHA-11").not_ready()

    decision = reconcile(builder)

    assert decision.actions == ()
    assert decision.phases == {M3: MilestonePhase.PLANNED}


def test_a_milestone_without_tickets_is_planned() -> None:
    assert reconcile(m3()).phases == {M3: MilestonePhase.PLANNED}


def test_a_ticket_being_worked_without_a_session_keeps_the_milestone_implementing() -> None:
    decision = reconcile(m3().ticket("ALPHA-10").being_worked())

    assert decision.phases == {M3: MilestonePhase.IMPLEMENTING}


def test_an_active_session_keeps_the_milestone_implementing() -> None:
    builder = m3().ticket("ALPHA-10").awaiting_review().attempt_of("ALPHA-10").collecting()

    assert reconcile(builder).phases == {M3: MilestonePhase.IMPLEMENTING}


@pytest.mark.parametrize("overlay", ["paused", "kill-switch"])
def test_an_overlay_hides_the_report_of_a_milestone_waiting_for_the_human(overlay: str) -> None:
    builder = m3().ticket("ALPHA-10").needs_human()
    builder = builder.paused() if overlay == "paused" else builder.kill_switch()

    decision = reconcile(builder)

    assert decision.actions == ()
    assert decision.phases == {M3: MilestonePhase.AWAITING_HUMAN}


def test_the_failing_rules_of_every_ticket_are_in_the_decision() -> None:
    builder = (
        m3().ticket("ALPHA-10").ready().ticket("ALPHA-11").ready().depends_on("ALPHA-10").paused()
    )

    decision = reconcile(builder)

    assert dict(decision.failing_rules) == {
        TicketKey("ALPHA-10"): (EligibilityRule.PROJECT_RUNNING,),
        TicketKey("ALPHA-11"): (
            EligibilityRule.SAME_MILESTONE_BLOCKERS,
            EligibilityRule.PROJECT_RUNNING,
        ),
    }


def test_a_passed_pause_does_not_fail_the_project_running_rule() -> None:
    builder = m3().ticket("ALPHA-10").ready().paused_until(NOW - timedelta(seconds=1))

    assert dict(reconcile(builder).failing_rules) == {TicketKey("ALPHA-10"): ()}


def test_deciding_twice_on_the_same_snapshot_gives_equal_decisions() -> None:
    snapshot: Snapshot = two_milestones().build()

    assert decide(snapshot, a_config(2)) == decide(snapshot, a_config(2))


def test_the_attempt_id_is_the_session_name_and_the_attempt_number() -> None:
    first = reconcile(m3().ticket("ALPHA-10").ready()).actions[0]
    assert isinstance(first, StartSession)
    assert first.attempt_id == "ALPHA-10-a1"


def test_the_failing_rules_of_a_decision_cannot_be_changed() -> None:
    decision = reconcile(m3().ticket("ALPHA-10").ready())

    with pytest.raises(TypeError):
        decision.failing_rules[TicketKey("ALPHA-10")] = ()  # type: ignore[index]


def test_a_session_of_another_milestone_does_not_keep_a_milestone_implementing() -> None:
    builder = (
        m3()
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .running()
        .milestone("M4")
        .ticket("ALPHA-20")
        .needs_human()
    )

    assert reconcile(builder, max_concurrent=2).phases == {
        M3: MilestonePhase.IMPLEMENTING,
        M4: MilestonePhase.AWAITING_HUMAN,
    }


@pytest.mark.parametrize("delivered", [WorkflowState.AWAITING_REVIEW, WorkflowState.FINISHED])
def test_the_report_of_a_milestone_waiting_for_the_human_leaves_out_delivered_tickets(
    delivered: WorkflowState,
) -> None:
    builder = m3().ticket("ALPHA-9")
    builder = (
        builder.awaiting_review()
        if delivered is WorkflowState.AWAITING_REVIEW
        else builder.finished()
    )
    builder = builder.ticket("ALPHA-10").needs_human()

    assert reconcile(builder).actions == (awaiting_human_of("M3", "ALPHA-10 needs_human"),)


@pytest.mark.parametrize(
    ("overlay", "notices"),
    [
        pytest.param("paused", (), id="paused"),
        pytest.param("kill-switch", (), id="kill-switch"),
        pytest.param(
            "precondition",
            (degraded("workspace_missing", "precondition failed: workspace_missing"),),
            id="failed-precondition",
        ),
    ],
)
def test_a_dependency_cycle_is_reported_whatever_the_overlay(
    overlay: str, notices: tuple[Notify, ...]
) -> None:
    builder = a_cycle_in_m3()
    if overlay == "paused":
        builder = builder.paused()
    elif overlay == "kill-switch":
        builder = builder.kill_switch()
    else:
        builder = builder.failing_precondition("workspace_missing")

    assert reconcile(builder).actions == (*notices, cycle_notice("M3", "ALPHA-10, ALPHA-11"))


def test_the_kill_switch_with_a_failed_precondition_reports_the_precondition_only() -> None:
    builder = m3().ticket("ALPHA-10").ready().kill_switch().failing_precondition("image_missing")

    assert reconcile(builder).actions == (
        degraded("image_missing", "precondition failed: image_missing"),
    )


def test_a_session_with_two_live_attempts_takes_one_slot() -> None:
    builder = (
        m3()
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .running()
        .attempt_of("ALPHA-10")
        .requested_in_state_entered_at(ENTERED - timedelta(days=1))
        .collecting()
        .milestone("M4")
        .ticket("ALPHA-20")
        .ready()
    )

    assert reconcile(builder, max_concurrent=2).actions == (
        RecordOutcome(
            rule="attempt.collect",
            reason="ALPHA-10-a2 ended failed",
            ticket=TicketKey("ALPHA-10"),
            session=SessionId("ALPHA-10"),
            attempt=Attempt(2),
            outcome=AttemptState.FAILED,
            tracker_actions=(),
        ),
        start_of("ALPHA-20", "M4"),
        first_session_of("M4"),
    )


def test_a_start_argv_with_a_placeholder_decide_does_not_provide_is_refused() -> None:
    config = with_situation(a_config(), Situation.START_TICKET, argv=("{workspace}",))

    with pytest.raises(MissingValue) as refused:
        decide(m3().ticket("ALPHA-10").ready().build(), config)

    assert refused.value.name == "workspace"
