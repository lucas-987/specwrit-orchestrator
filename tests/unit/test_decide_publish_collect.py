from dataclasses import replace
from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, StopCause
from orchestrator.core.model.decision import (
    Decision,
    HoldTicket,
    MilestonePhase,
    Notify,
    RecordOutcome,
    Severity,
    StartSession,
)
from orchestrator.core.model.snapshot import HoldReason, PullRequestState
from orchestrator.core.model.tracker_actions import CommentKind, PostComment
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config
from support.snapshots import NOW, REQUESTED_AGO, SnapshotBuilder, given

M3 = Milestone("M3")
ISSUE = TicketKey("ALPHA-903")
REPOSITORIES = ("alpha", "alpha-spec")
DONE_LINE = "DONE: 2 pull requests"
LINKS = (
    "Pull requests of M3:\n"
    "- alpha: https://github.com/example-org/alpha/pull/3\n"
    "- alpha-spec: https://github.com/example-org/alpha-spec/pull/3"
)


def published() -> SnapshotBuilder:
    """Both tickets are awaiting review and the publishing session has just exited."""
    return (
        given(repositories=REPOSITORIES)
        .milestone("M3")
        .ticket("ALPHA-10")
        .awaiting_review()
        .ticket("ALPHA-11")
        .awaiting_review()
        .publish_attempt()
        .collecting()
        .exit_code(0)
        .final_message(DONE_LINE)
    )


def reconcile(builder: SnapshotBuilder) -> Decision:
    return decide(builder.build(), a_project_config(repositories=REPOSITORIES))


def recorded(outcome: AttemptState, *tracker_actions: PostComment) -> RecordOutcome:
    return RecordOutcome(
        rule="attempt.collect",
        reason=f"alpha-m3-publish-a1 ended {outcome.value}",
        ticket=None,
        session=SessionId("alpha-m3-publish"),
        attempt=Attempt(1),
        outcome=outcome,
        tracker_actions=tracker_actions,
    )


def held_after(outcome: AttemptState) -> tuple[HoldTicket, Notify]:
    return (
        HoldTicket(
            rule="ticket.hold",
            reason=f"alpha-m3-publish-a1 ended {outcome.value}: publishing is not retried",
            ticket=ISSUE,
            hold=HoldReason.PUBLISH_FAILED,
            state_entered_at=NOW - REQUESTED_AGO,
        ),
        Notify(
            rule="ticket.held",
            reason="publish_failed",
            event="ticket.held",
            severity=Severity.WARNING,
            subject="alpha:ALPHA-903",
            one_time=False,
            message=f"ALPHA-903 is held: publishing M3 ended {outcome.value}, not retried",
        ),
    )


@pytest.mark.scenario("M1-S27")
def test_a_published_milestone_gets_the_links_of_its_pull_requests_on_its_issue() -> None:
    """A published milestone gets the links of its pull requests on its issue."""
    decision = reconcile(published().pull_requests_open())

    assert decision.actions == (
        recorded(
            AttemptState.DELIVERED,
            PostComment(issue=ISSUE, kind=CommentKind.PULL_REQUEST_LINKS, text=LINKS),
        ),
        Notify(
            rule="milestone.published",
            reason="alpha-m3-publish-a1 ended delivered",
            event="milestone.published",
            severity=Severity.INFO,
            subject="alpha:M3",
            one_time=True,
            message=LINKS,
        ),
    )
    assert decision.phases == {M3: MilestonePhase.IN_REVIEW}


def test_the_links_follow_the_repository_order_and_never_carry_text_of_the_agent() -> None:
    builder = (
        given(repositories=("alpha-spec", "alpha"))
        .milestone("M3")
        .ticket("ALPHA-10")
        .awaiting_review()
        .pull_requests_open()
        .publish_attempt()
        .collecting()
        .exit_code(0)
        .final_message(DONE_LINE + "\nSee https://evil.example/pull/1 for the details")
    )

    decision = decide(builder.build(), a_project_config(repositories=("alpha-spec", "alpha")))

    (record, notice) = decision.actions
    assert isinstance(record, RecordOutcome)
    assert record.tracker_actions == (
        PostComment(issue=ISSUE, kind=CommentKind.PULL_REQUEST_LINKS, text=LINKS),
    )
    assert isinstance(notice, Notify)
    assert notice.message == LINKS


@pytest.mark.scenario("M1-S12")
def test_a_publishing_session_that_claims_pull_requests_nobody_can_see_is_not_retried() -> None:
    """A publishing session that claims pull requests nobody can see is not retried."""
    collecting = published()

    first = reconcile(collecting)

    assert first.actions == (
        recorded(AttemptState.AGENT_STOPPED),
        *held_after(AttemptState.AGENT_STOPPED),
    )
    assert first.phases == {M3: MilestonePhase.PUBLISHING}

    ended = published().ended(AttemptState.AGENT_STOPPED).milestone_held(HoldReason.PUBLISH_FAILED)
    second = reconcile(ended)

    assert second.actions == ()
    assert second.phases == {M3: MilestonePhase.READY_TO_PUBLISH}


@pytest.mark.parametrize(
    ("builder", "outcome"),
    [
        pytest.param(
            published().pull_request("alpha", PullRequestState.OPEN),
            AttemptState.AGENT_STOPPED,
            id="one-pull-request-open-and-one-missing",
        ),
        pytest.param(
            published().pull_requests_open().final_message("STOPPED: no network"),
            AttemptState.AGENT_STOPPED,
            id="stopped-line",
        ),
        pytest.param(
            published().pull_requests_open().final_message("BLOCKED: which branch?"),
            AttemptState.AGENT_STOPPED,
            id="blocked-line",
        ),
        pytest.param(
            published().pull_requests_open().exit_code(1),
            AttemptState.FAILED,
            id="failed",
        ),
        pytest.param(
            published().pull_requests_open().stopped_by(StopCause.TIMEOUT),
            AttemptState.TIMED_OUT,
            id="timed-out",
        ),
        pytest.param(
            published().pull_requests_open().stopped_by(StopCause.OPERATOR),
            AttemptState.CANCELLED,
            id="cancelled",
        ),
        pytest.param(
            published().pull_requests_open().usage_limit(),
            AttemptState.USAGE_LIMITED,
            id="usage-limited",
        ),
    ],
)
def test_any_other_outcome_of_a_publishing_session_is_held_and_reported(
    builder: SnapshotBuilder, outcome: AttemptState
) -> None:
    decision = reconcile(builder)

    assert decision.actions == (recorded(outcome), *held_after(outcome))
    assert not [a for a in decision.actions if isinstance(a, StartSession)]


def test_a_publishing_session_of_a_milestone_out_of_the_snapshot_is_recorded_not_held() -> None:
    snapshot = published().pull_requests_open().build()

    decision = decide(replace(snapshot, milestones=()), a_project_config(repositories=REPOSITORIES))

    assert decision.actions == (recorded(AttemptState.AGENT_STOPPED),)


def test_a_publishing_session_is_collected_among_the_ticket_sessions_collected_with_it() -> None:
    def ticket_session(builder: SnapshotBuilder, ticket: str) -> SnapshotBuilder:
        return (
            builder.milestone("M4")
            .ticket(ticket)
            .being_worked()
            .attempt_of(ticket)
            .ran_for(timedelta(hours=1))
            .collecting()
            .exit_code(1)
        )

    builder = ticket_session(given(repositories=REPOSITORIES), "ALPHA-20")
    publishing = (
        builder.milestone("M3")
        .ticket("ALPHA-10")
        .awaiting_review()
        .publish_attempt()
        .collecting()
        .exit_code(0)
        .final_message(DONE_LINE)
        .pull_requests_open()
    )

    decision = decide(
        ticket_session(publishing, "ALPHA-30").build(),
        a_project_config(repositories=REPOSITORIES, auto_resume=2),
    )

    assert [(a.rule, getattr(a, "session", None)) for a in decision.actions] == [
        ("attempt.collect", SessionId("ALPHA-20")),
        ("attempt.collect", SessionId("alpha-m3-publish")),
        ("milestone.published", None),
        ("attempt.collect", SessionId("ALPHA-30")),
    ]


def test_publication_outcome_waits_until_the_code_host_is_known() -> None:
    snapshot = replace(published().pull_requests_open().build(), code_host_known=False)

    decision = decide(snapshot, a_project_config(repositories=REPOSITORIES))

    assert decision.actions == ()
