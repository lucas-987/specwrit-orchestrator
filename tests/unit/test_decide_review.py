import pytest

from orchestrator.core.model.decision import Decision, MilestonePhase, Notify, Severity, TrackerStep
from orchestrator.core.model.snapshot import PullRequestState
from orchestrator.core.model.tracker_actions import MoveTicket
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config
from support.snapshots import SnapshotBuilder, given

M3 = Milestone("M3")
REPOSITORIES = ("alpha", "alpha-spec")
OPEN = PullRequestState.OPEN
MERGED = PullRequestState.MERGED
NONE = PullRequestState.NONE


def m3() -> SnapshotBuilder:
    return given(repositories=REPOSITORIES).milestone("M3")


def reconcile(builder: SnapshotBuilder) -> Decision:
    return decide(builder.build(), a_project_config(repositories=REPOSITORIES))


def pull_requests(
    builder: SnapshotBuilder, alpha: PullRequestState, spec: PullRequestState
) -> SnapshotBuilder:
    return builder.pull_request("alpha", alpha).pull_request("alpha-spec", spec)


def finish_of(ticket: str) -> TrackerStep:
    return TrackerStep(
        rule="milestone.finish",
        reason=f"{ticket} is awaiting review and every pull request of M3 is merged",
        action=MoveTicket(ticket=TicketKey(ticket), transition=TransitionKey.FINISH),
    )


def report_of_m3() -> Notify:
    return Notify(
        rule="milestone.report",
        reason="every ticket of M3 is finished",
        event="milestone.done",
        severity=Severity.INFO,
        subject="alpha:M3",
        one_time=True,
    )


def two_awaiting_review() -> SnapshotBuilder:
    return m3().ticket("ALPHA-10").awaiting_review().ticket("ALPHA-11").awaiting_review()


@pytest.mark.scenario("M1-S11")
def test_both_pull_requests_merged_every_ticket_is_finished() -> None:
    """Both pull requests merged: every ticket is finished."""
    merged = two_awaiting_review().pull_requests_merged()

    first = reconcile(merged)

    assert first.phases == {M3: MilestonePhase.MERGED}
    assert first.actions == (finish_of("ALPHA-10"), finish_of("ALPHA-11"))

    finished = m3().ticket("ALPHA-10").finished().ticket("ALPHA-11").finished()
    done = finished.pull_requests_merged()
    second = reconcile(done)
    third = reconcile(done)

    assert second.phases == {M3: MilestonePhase.DONE}
    assert second.actions == third.actions == (report_of_m3(),)


@pytest.mark.scenario("M1-S09")
@pytest.mark.parametrize(
    ("alpha", "spec"),
    [
        pytest.param(OPEN, OPEN, id="both-open"),
        pytest.param(MERGED, OPEN, id="one-merged-one-open"),
        pytest.param(OPEN, MERGED, id="one-open-one-merged"),
    ],
)
def test_pull_requests_open_and_nothing_to_address_the_orchestrator_waits(
    alpha: PullRequestState, spec: PullRequestState
) -> None:
    """Pull requests open and nothing to address: the orchestrator waits."""
    decision = reconcile(pull_requests(two_awaiting_review(), alpha, spec))

    assert decision.phases == {M3: MilestonePhase.IN_REVIEW}
    assert decision.actions == ()


@pytest.mark.scenario("M1-S13")
def test_one_merged_pull_request_is_not_enough() -> None:
    """One merged pull request is not enough."""
    decision = reconcile(pull_requests(two_awaiting_review(), MERGED, OPEN))

    assert [a for a in decision.actions if isinstance(a, TrackerStep)] == []
    assert decision.phases == {M3: MilestonePhase.IN_REVIEW}


def test_a_milestone_with_every_ticket_finished_is_done_whatever_its_pull_requests() -> None:
    builder = pull_requests(m3().ticket("ALPHA-10").finished(), OPEN, NONE)

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.DONE}
    assert decision.actions == (report_of_m3(),)


def test_only_the_tickets_awaiting_review_are_finished_when_the_pull_requests_are_merged() -> None:
    builder = (
        m3()
        .ticket("ALPHA-10")
        .finished()
        .ticket("ALPHA-11")
        .awaiting_review()
        .ticket("ALPHA-12")
        .needs_human()
        .ticket("ALPHA-13")
        .awaiting_review()
        .pull_requests_merged()
    )

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.MERGED}
    assert decision.actions == (finish_of("ALPHA-11"), finish_of("ALPHA-13"))


def test_an_unknown_ticket_does_not_keep_a_milestone_from_being_done() -> None:
    builder = (
        m3()
        .ticket("ALPHA-7")
        .in_status("Archived")
        .ticket("ALPHA-10")
        .finished()
        .pull_requests_merged()
    )

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.DONE}
    assert [a.rule for a in decision.actions] == ["ticket.unknown_status", "milestone.report"]


def test_an_unknown_ticket_is_not_finished_when_the_pull_requests_are_merged() -> None:
    builder = (
        m3()
        .ticket("ALPHA-7")
        .in_status("Archived")
        .ticket("ALPHA-10")
        .awaiting_review()
        .pull_requests_merged()
    )

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.MERGED}
    assert decision.actions == (
        Notify(
            rule="ticket.unknown_status",
            reason='ALPHA-7 is in the status "Archived", which the mapping does not list',
            event="ticket.unknown_status",
            severity=Severity.WARNING,
            subject="alpha:ALPHA-7:Archived",
            one_time=True,
        ),
        finish_of("ALPHA-10"),
    )


def test_a_milestone_without_ticket_is_not_done_nor_merged() -> None:
    assert reconcile(m3().pull_requests_merged()).phases == {M3: MilestonePhase.PLANNED}


def test_no_ticket_is_finished_for_a_milestone_that_requires_no_repository() -> None:
    builder = given(repositories=()).milestone("M3").ticket("ALPHA-10").awaiting_review()

    decision = decide(builder.build(), a_project_config(repositories=()))

    assert decision.phases == {M3: MilestonePhase.READY_TO_PUBLISH}
    assert [a for a in decision.actions if isinstance(a, TrackerStep)] == []


@pytest.mark.parametrize("overlay", ["paused", "kill-switch"])
def test_an_overlay_hides_the_finish_and_the_report_but_not_the_phase(overlay: str) -> None:
    merged = two_awaiting_review().pull_requests_merged()
    merged = merged.paused() if overlay == "paused" else merged.kill_switch()

    decision = reconcile(merged)

    assert decision.phases == {M3: MilestonePhase.MERGED}
    assert decision.actions == ()
