from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import (
    Decision,
    MilestonePhase,
    Notify,
    Severity,
    StartSession,
)
from orchestrator.core.model.snapshot import HoldReason, PullRequestState
from orchestrator.core.model.values import Attempt, Milestone, SessionId
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config, with_situation
from support.snapshots import SnapshotBuilder, given

M3 = Milestone("M3")
M4 = Milestone("M4")
REPOSITORIES = ("alpha", "alpha-spec")
OPEN = PullRequestState.OPEN
MERGED = PullRequestState.MERGED
NONE = PullRequestState.NONE


def m3() -> SnapshotBuilder:
    return given(repositories=REPOSITORIES).milestone("M3")


def two_awaiting_review() -> SnapshotBuilder:
    return m3().ticket("ALPHA-10").awaiting_review().ticket("ALPHA-11").awaiting_review()


def reconcile(builder: SnapshotBuilder) -> Decision:
    config = with_situation(
        a_project_config(repositories=REPOSITORIES),
        Situation.PUBLISH_MILESTONE,
        profile="publish",
        argv=("--session", "{session}", "--tag", "{project}-{milestone_lower}-a{attempt}"),
        prepare=("sync",),
        timeout=timedelta(hours=1),
    )
    return decide(builder.build(), config)


def publish_of(attempt: int = 1) -> StartSession:
    return StartSession(
        rule="milestone.publish",
        reason="every ticket of M3 is delivered and no pull request is open",
        situation=Situation.PUBLISH_MILESTONE,
        ticket=None,
        milestone=M3,
        session=SessionId("alpha-m3-publish"),
        attempt=Attempt(attempt),
        profile="publish",
        argv=("--session", "alpha-m3-publish", "--tag", f"alpha-m3-a{attempt}"),
        prepare=("sync",),
        timeout=timedelta(hours=1),
        tracker_actions=(),
    )


@pytest.mark.scenario("M1-S08")
def test_every_ticket_delivered_and_no_pull_request_yet_the_milestone_is_published() -> None:
    """Every ticket delivered and no pull request yet: the milestone is published."""
    decision = reconcile(two_awaiting_review())

    assert decision.phases == {M3: MilestonePhase.READY_TO_PUBLISH}
    assert decision.actions == (publish_of(),)
    assert publish_of().attempt_id == "alpha-m3-publish-a1"


def test_a_finished_ticket_and_one_awaiting_review_make_the_milestone_ready_to_publish() -> None:
    builder = m3().ticket("ALPHA-10").finished().ticket("ALPHA-11").awaiting_review()

    assert reconcile(builder).phases == {M3: MilestonePhase.READY_TO_PUBLISH}


@pytest.mark.parametrize(
    "ticket_state",
    ["not_ready", "ready", "being_worked", "needs_human", "changes_to_address"],
)
def test_a_ticket_not_delivered_keeps_the_milestone_from_being_ready_to_publish(
    ticket_state: str,
) -> None:
    builder = two_awaiting_review().ticket("ALPHA-12")
    decision = reconcile(getattr(builder, ticket_state)())

    assert decision.phases[M3] is not MilestonePhase.READY_TO_PUBLISH
    assert not [a for a in decision.actions if isinstance(a, StartSession) and a.ticket is None]


def test_an_unknown_ticket_does_not_keep_the_milestone_from_being_ready_to_publish() -> None:
    builder = two_awaiting_review().ticket("ALPHA-7").in_status("Archived")

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.READY_TO_PUBLISH}
    assert [a.rule for a in decision.actions] == ["ticket.unknown_status", "milestone.publish"]


def test_a_pull_request_open_in_one_repository_and_none_in_the_other_waits_for_the_human() -> None:
    builder = two_awaiting_review().pull_request("alpha", OPEN)

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.AWAITING_HUMAN}
    assert decision.actions == (
        Notify(
            rule="milestone.awaiting_human",
            reason="M3 waits for the human: ",
            event="milestone.awaiting_human",
            severity=Severity.INFO,
            subject="alpha:M3",
            one_time=True,
        ),
    )


def test_a_pull_request_merged_in_one_repository_and_none_in_the_other_is_published() -> None:
    decision = reconcile(two_awaiting_review().pull_request("alpha", MERGED))

    assert decision.phases == {M3: MilestonePhase.READY_TO_PUBLISH}
    assert decision.actions == (publish_of(),)


def test_a_publishing_session_active_is_the_publishing_phase_and_starts_nothing() -> None:
    builder = two_awaiting_review().publish_attempt().running_for(timedelta(minutes=10))

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.PUBLISHING}
    assert decision.actions == ()


def test_a_ticket_session_active_keeps_the_milestone_implementing_not_ready_to_publish() -> None:
    builder = two_awaiting_review().attempt_of("ALPHA-10").running()

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.IMPLEMENTING}
    assert decision.actions == ()


def test_a_publishing_session_that_ended_is_followed_by_the_next_attempt_number() -> None:
    builder = two_awaiting_review().publish_attempt().ended(AttemptState.DELIVERED)

    assert reconcile(builder).actions == (publish_of(attempt=2),)


def test_the_publishing_of_a_held_milestone_issue_is_not_started_again() -> None:
    builder = two_awaiting_review().milestone_held(HoldReason.PUBLISH_FAILED)

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.READY_TO_PUBLISH}
    assert decision.actions == ()


def test_a_hold_on_a_ticket_does_not_stop_the_publishing_of_the_milestone() -> None:
    builder = two_awaiting_review().held(HoldReason.ORPHAN)

    assert reconcile(builder).actions == (publish_of(),)


def test_the_publishing_needs_a_free_slot() -> None:
    builder = (
        two_awaiting_review()
        .milestone("M4")
        .ticket("ALPHA-20")
        .being_worked()
        .attempt_of("ALPHA-20")
        .running()
    )

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.READY_TO_PUBLISH, M4: MilestonePhase.IMPLEMENTING}
    assert decision.actions == ()


@pytest.mark.parametrize("overlay", ["paused", "kill-switch"])
def test_an_overlay_hides_the_publishing_start_but_not_the_phase(overlay: str) -> None:
    builder = two_awaiting_review()
    builder = builder.paused() if overlay == "paused" else builder.kill_switch()

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.READY_TO_PUBLISH}
    assert decision.actions == ()


def ready_milestones(*numbers: int) -> SnapshotBuilder:
    builder = given(repositories=REPOSITORIES)
    for number in numbers:
        builder = builder.milestone(f"M{number}").ticket(f"ALPHA-{number}0").awaiting_review()
    return builder


@pytest.mark.parametrize(
    ("max_concurrent", "milestones", "started"),
    [
        pytest.param(1, (3, 4), ["alpha-m3-publish"], id="one-slot-two-milestones"),
        pytest.param(
            2, (3, 4, 5), ["alpha-m3-publish", "alpha-m4-publish"], id="two-slots-three-milestones"
        ),
        pytest.param(
            3,
            (3, 4),
            ["alpha-m3-publish", "alpha-m4-publish"],
            id="three-slots-two-milestones",
        ),
    ],
)
def test_each_publishing_takes_a_slot_in_the_order_of_the_milestones(
    max_concurrent: int, milestones: tuple[int, ...], started: list[str]
) -> None:
    config = a_project_config(repositories=REPOSITORIES, max_concurrent=max_concurrent)

    decision = decide(ready_milestones(*reversed(milestones)).build(), config)

    assert [str(a.session) for a in decision.actions if isinstance(a, StartSession)] == started
