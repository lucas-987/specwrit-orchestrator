from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import (
    Decision,
    EligibilityRule,
    MilestonePhase,
    Notify,
    RecordOutcome,
    Severity,
    StartSession,
    TrackerStep,
)
from orchestrator.core.model.tracker_actions import MoveTicket
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config, with_situation
from support.snapshots import SnapshotBuilder, given

M3 = Milestone("M3")
M4 = Milestone("M4")
REPOSITORIES = ("alpha", "alpha-spec")
TEN = TicketKey("ALPHA-10")


def reconcile(builder: SnapshotBuilder) -> Decision:
    config = with_situation(
        a_project_config(repositories=REPOSITORIES, max_concurrent=2),
        Situation.PUBLISH_MILESTONE,
        profile="publish",
        argv=("--session", "{session}"),
        prepare=("sync",),
        timeout=timedelta(hours=1),
    )
    return decide(builder.build(), config)


def m3() -> SnapshotBuilder:
    return given(repositories=REPOSITORIES).milestone("M3")


def starts(decision: Decision) -> list[StartSession]:
    return [action for action in decision.actions if isinstance(action, StartSession)]


def test_an_unknown_code_host_publishes_nothing_for_a_milestone_ready_to_publish() -> None:
    builder = m3().ticket("ALPHA-10").awaiting_review().code_host_unknown()

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.READY_TO_PUBLISH}
    assert decision.actions == ()


def test_a_known_code_host_publishes_the_same_milestone() -> None:
    decision = reconcile(m3().ticket("ALPHA-10").awaiting_review())

    assert [action.rule for action in starts(decision)] == ["milestone.publish"]


def test_an_unknown_code_host_finishes_nothing_for_a_merged_milestone() -> None:
    builder = m3().ticket("ALPHA-10").awaiting_review().pull_requests_merged().code_host_unknown()

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.MERGED}
    assert decision.actions == ()


def test_a_known_code_host_finishes_the_same_merged_milestone() -> None:
    decision = reconcile(m3().ticket("ALPHA-10").awaiting_review().pull_requests_merged())

    assert decision.actions == (
        TrackerStep(
            rule="milestone.finish",
            reason="ALPHA-10 is awaiting review and every pull request of M3 is merged",
            action=MoveTicket(ticket=TEN, transition=TransitionKey.FINISH),
        ),
    )


def test_an_unknown_code_host_still_starts_a_ticket_of_an_implementing_milestone() -> None:
    builder = (
        m3()
        .ticket("ALPHA-10")
        .awaiting_review()
        .milestone("M4")
        .ticket("ALPHA-20")
        .ready()
        .code_host_unknown()
    )

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.READY_TO_PUBLISH, M4: MilestonePhase.IMPLEMENTING}
    assert [(a.rule, a.milestone, a.ticket) for a in starts(decision)] == [
        ("ticket.start", M4, TicketKey("ALPHA-20"))
    ]


def test_a_degraded_project_starts_nothing_and_keeps_every_phase() -> None:
    builder = (
        m3()
        .ticket("ALPHA-10")
        .ready()
        .milestone("M4")
        .ticket("ALPHA-20")
        .awaiting_review()
        .degraded_by("tracker_unreachable")
    )

    decision = reconcile(builder)

    assert decision.actions == ()
    assert decision.phases == {M3: MilestonePhase.IMPLEMENTING, M4: MilestonePhase.READY_TO_PUBLISH}
    assert decision.failing_rules[TEN] == (EligibilityRule.PROJECT_RUNNING,)


def test_a_degraded_project_still_collects_the_session_that_ended() -> None:
    builder = (
        m3()
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .collecting()
        .exit_code(0)
        .final_message("DONE: ALPHA-10 In Review")
        .degraded_by("codehost_unreachable")
    )

    decision = reconcile(builder)

    assert decision.actions == (
        RecordOutcome(
            rule="attempt.collect",
            reason="ALPHA-10-a1 ended delivered",
            ticket=TEN,
            session=SessionId("ALPHA-10"),
            attempt=Attempt(1),
            outcome=AttemptState.DELIVERED,
            tracker_actions=(MoveTicket(ticket=TEN, transition=TransitionKey.SUBMIT),),
        ),
        Notify(
            rule="ticket.delivered",
            reason="ALPHA-10-a1 ended delivered",
            event="ticket.delivered",
            severity=Severity.INFO,
            subject="alpha:ALPHA-10-a1",
            one_time=True,
            message="ALPHA-10 is in review",
        ),
    )


@pytest.mark.parametrize("reason", ["mapping_invalid", "reconcile_abandoned"])
def test_a_degraded_project_still_makes_the_move_a_session_owes(reason: str) -> None:
    submit = MoveTicket(ticket=TEN, transition=TransitionKey.SUBMIT)
    builder = (
        m3()
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .ended(AttemptState.DELIVERED)
        .owing(submit)
        .degraded_by(reason)
    )

    decision = reconcile(builder)

    assert [(action.rule, getattr(action, "action", None)) for action in decision.actions] == [
        ("tracker.reapply", submit)
    ]
