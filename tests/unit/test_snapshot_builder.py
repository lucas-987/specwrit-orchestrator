from datetime import UTC, datetime, timedelta

import pytest

from orchestrator.core.model.attempts import (
    AttemptState,
    PublishingAttempt,
    Situation,
    StopCause,
    TicketAttempt,
)
from orchestrator.core.model.output import ParsedOutput, Usage, UsageLimitNotice
from orchestrator.core.model.snapshot import (
    Dependency,
    Hold,
    HoldReason,
    MilestoneSnapshot,
    Pause,
    PauseCause,
    Preconditions,
    PullRequest,
    PullRequestState,
    Snapshot,
    Ticket,
)
from orchestrator.core.model.tracker_actions import CommentKind, MoveTicket, PostComment
from orchestrator.core.model.values import (
    Attempt,
    InvalidValue,
    Milestone,
    ProjectId,
    SessionId,
    TicketKey,
)
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from support.snapshots import (
    ARGV,
    ENTERED,
    IMAGE,
    NOW,
    PROFILE,
    NoAttemptGiven,
    NoMilestoneGiven,
    NotAnOutcome,
    NotARequiredRepository,
    UnknownTicket,
    given,
)

M3 = Milestone("M3")


def key(text: str) -> TicketKey:
    return TicketKey(text)


def ticket_of(snapshot: Snapshot, text: str) -> Ticket:
    (found,) = [t for m in snapshot.milestones for t in m.tickets if t.key == key(text)]
    return found


def test_an_empty_snapshot_is_for_project_alpha_at_the_fixed_time() -> None:
    assert given().build() == Snapshot(
        project=ProjectId("alpha"),
        now=NOW,
        milestones=(),
        containers=frozenset(),
        attempts=(),
        holds={},
        pause=None,
        kill_switch=False,
        preconditions=Preconditions(failures=()),
    )


def test_the_project_can_be_named() -> None:
    assert given(project="beta").build().project == ProjectId("beta")


def test_a_ready_ticket_of_a_milestone_has_its_tracker_status_and_defaults() -> None:
    snapshot = given().milestone("M3").ticket("ALPHA-10").ready().build()

    assert snapshot.milestones == (
        MilestoneSnapshot(
            key=M3,
            issue=key("ALPHA-903"),
            tickets=(
                Ticket(
                    key=key("ALPHA-10"),
                    state=WorkflowState.READY_TO_PICK,
                    status="Ready",
                    dependencies=(),
                    rank="0001",
                    state_entered_at=ENTERED,
                ),
            ),
            pull_requests=(PullRequest(repository="alpha", state=PullRequestState.NONE),),
        ),
    )


def test_a_milestone_can_name_its_tracker_issue() -> None:
    snapshot = given().milestone("M3", issue="ALPHA-5").build()

    assert snapshot.milestones[0].issue == key("ALPHA-5")


@pytest.mark.parametrize(
    ("setter", "state", "status"),
    [
        ("not_ready", WorkflowState.NOT_READY, "Backlog"),
        ("ready", WorkflowState.READY_TO_PICK, "Ready"),
        ("being_worked", WorkflowState.BEING_WORKED, "In Progress"),
        ("needs_human", WorkflowState.NEEDS_HUMAN, "Blocked"),
        ("awaiting_review", WorkflowState.AWAITING_REVIEW, "In Review"),
        ("changes_to_address", WorkflowState.CHANGES_TO_ADDRESS, "Changes Requested"),
        ("finished", WorkflowState.FINISHED, "Done"),
    ],
)
def test_each_state_setter_gives_the_state_and_a_status_of_the_minimal_mapping(
    setter: str, state: WorkflowState, status: str
) -> None:
    builder = given().milestone("M3").ticket("ALPHA-10")
    getattr(builder, setter)()

    found = ticket_of(builder.build(), "ALPHA-10")

    assert (found.state, found.status) == (state, status)


def test_a_ticket_in_a_status_the_mapping_does_not_list_is_unknown() -> None:
    snapshot = given().milestone("M3").ticket("ALPHA-7").in_status("Archived").build()

    found = ticket_of(snapshot, "ALPHA-7")

    assert (found.state, found.status) == (WorkflowState.UNKNOWN, "Archived")


def test_a_ticket_selected_again_is_the_same_ticket() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .ready()
        .milestone("M4")
        .ticket("ALPHA-10")
        .build()
    )

    assert [m.key for m in snapshot.milestones] == [M3, Milestone("M4")]
    assert [len(m.tickets) for m in snapshot.milestones] == [1, 0]


def test_tickets_get_a_rank_in_the_order_they_are_given() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-13")
        .ticket("ALPHA-12")
        .milestone("M4")
        .ticket("ALPHA-20")
    ).build()

    assert [(t.key, t.rank) for m in snapshot.milestones for t in m.tickets] == [
        (key("ALPHA-13"), "0001"),
        (key("ALPHA-12"), "0002"),
        (key("ALPHA-20"), "0003"),
    ]


def test_a_ticket_can_have_its_own_rank_and_state_entry_time() -> None:
    entered = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
    snapshot = given().milestone("M3").ticket("ALPHA-10").rank("0|a").entered(entered).build()

    found = ticket_of(snapshot, "ALPHA-10")

    assert (found.rank, found.state_entered_at) == ("0|a", entered)


def test_a_ticket_depends_on_a_ticket_of_its_milestone_with_the_state_it_has_at_the_end() -> None:
    builder = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-10")
        .ticket("ALPHA-10")
        .awaiting_review()
    )

    assert ticket_of(builder.build(), "ALPHA-11").dependencies == (
        Dependency(key=key("ALPHA-10"), milestone=M3, state=WorkflowState.AWAITING_REVIEW),
    )


def test_a_ticket_depends_on_a_ticket_of_another_milestone() -> None:
    builder = (
        given()
        .milestone("M2")
        .ticket("ALPHA-4")
        .awaiting_review()
        .milestone("M3")
        .ticket("ALPHA-11")
        .depends_on("ALPHA-4")
    )

    assert ticket_of(builder.build(), "ALPHA-11").dependencies == (
        Dependency(
            key=key("ALPHA-4"), milestone=Milestone("M2"), state=WorkflowState.AWAITING_REVIEW
        ),
    )


def test_a_ticket_depends_on_several_tickets_in_the_order_given() -> None:
    builder = (
        given()
        .milestone("M3")
        .ticket("ALPHA-1")
        .ticket("ALPHA-2")
        .ticket("ALPHA-3")
        .depends_on("ALPHA-2", "ALPHA-1")
    )

    assert [d.key for d in ticket_of(builder.build(), "ALPHA-3").dependencies] == [
        key("ALPHA-2"),
        key("ALPHA-1"),
    ]


def test_a_ticket_that_blocks_another_is_one_of_its_dependencies() -> None:
    builder = (
        given()
        .milestone("M3")
        .ticket("ALPHA-12")
        .ready()
        .ticket("ALPHA-14")
        .ready()
        .blocks("ALPHA-12")
    )

    snapshot = builder.build()

    assert ticket_of(snapshot, "ALPHA-12").dependencies == (
        Dependency(key=key("ALPHA-14"), milestone=M3, state=WorkflowState.READY_TO_PICK),
    )
    assert ticket_of(snapshot, "ALPHA-14").dependencies == ()


def test_a_dependency_on_a_ticket_the_builder_does_not_know_is_refused() -> None:
    builder = given().milestone("M3").ticket("ALPHA-10")

    with pytest.raises(UnknownTicket) as refused:
        builder.depends_on("ALPHA-99")

    assert refused.value.key == "ALPHA-99"


def test_a_ticket_that_blocks_a_ticket_the_builder_does_not_know_is_refused() -> None:
    builder = given().milestone("M3").ticket("ALPHA-10")

    with pytest.raises(UnknownTicket) as refused:
        builder.blocks("ALPHA-99")

    assert refused.value.key == "ALPHA-99"


@pytest.mark.parametrize("text", ["alpha-10", "ALPHA", "10", "ALPHA-10 "])
def test_a_ticket_key_that_is_not_a_ticket_key_is_refused(text: str) -> None:
    builder = given().milestone("M3")

    with pytest.raises(InvalidValue):
        builder.ticket(text)


def test_a_dependency_that_is_not_a_ticket_key_is_refused() -> None:
    builder = given().milestone("M3").ticket("ALPHA-10")

    with pytest.raises(InvalidValue):
        builder.depends_on("nope")


def test_a_milestone_that_is_not_a_milestone_is_refused() -> None:
    with pytest.raises(InvalidValue):
        given().milestone("3")


def test_a_ticket_given_before_any_milestone_is_refused() -> None:
    with pytest.raises(NoMilestoneGiven):
        given().ticket("ALPHA-10")


def test_the_pull_requests_of_a_milestone_are_open_in_every_required_repository() -> None:
    snapshot = (
        given(repositories=("alpha", "alpha-spec")).milestone("M3").pull_requests_open().build()
    )

    assert snapshot.milestones[0].pull_requests == (
        PullRequest(
            repository="alpha",
            state=PullRequestState.OPEN,
            url="https://github.com/example-org/alpha/pull/3",
        ),
        PullRequest(
            repository="alpha-spec",
            state=PullRequestState.OPEN,
            url="https://github.com/example-org/alpha-spec/pull/3",
        ),
    )


def test_the_pull_requests_of_a_milestone_are_merged_in_every_required_repository() -> None:
    snapshot = (
        given(repositories=("alpha", "alpha-spec")).milestone("M3").pull_requests_merged().build()
    )

    assert [(p.repository, p.state) for p in snapshot.milestones[0].pull_requests] == [
        ("alpha", PullRequestState.MERGED),
        ("alpha-spec", PullRequestState.MERGED),
    ]


def test_the_pull_request_of_one_repository_can_differ_from_the_other() -> None:
    snapshot = (
        given(repositories=("alpha", "alpha-spec"))
        .milestone("M3")
        .pull_request("alpha", PullRequestState.MERGED)
        .pull_request("alpha-spec", PullRequestState.OPEN)
        .build()
    )

    assert [(p.repository, p.state) for p in snapshot.milestones[0].pull_requests] == [
        ("alpha", PullRequestState.MERGED),
        ("alpha-spec", PullRequestState.OPEN),
    ]


def test_a_pull_request_in_one_repository_leaves_the_others_without() -> None:
    snapshot = (
        given(repositories=("alpha", "alpha-spec"))
        .milestone("M3")
        .pull_request("alpha", PullRequestState.OPEN)
        .build()
    )

    assert [(p.repository, p.state) for p in snapshot.milestones[0].pull_requests] == [
        ("alpha", PullRequestState.OPEN),
        ("alpha-spec", PullRequestState.NONE),
    ]


def test_a_pull_request_in_a_repository_the_project_does_not_require_is_refused() -> None:
    builder = given().milestone("M3")

    with pytest.raises(NotARequiredRepository) as refused:
        builder.pull_request("beta", PullRequestState.OPEN)

    assert refused.value.repository == "beta"


def test_the_pull_requests_of_one_milestone_do_not_touch_another() -> None:
    snapshot = given().milestone("M3").pull_requests_open().milestone("M4").build()

    assert [m.pull_requests[0].state for m in snapshot.milestones] == [
        PullRequestState.OPEN,
        PullRequestState.NONE,
    ]


def test_a_container_is_known_by_its_session() -> None:
    snapshot = given().container("ALPHA-10").container("alpha-m3-publish").build()

    assert snapshot.containers == frozenset({SessionId("ALPHA-10"), SessionId("alpha-m3-publish")})


def test_a_running_attempt_of_a_ticket_is_in_its_situation_with_a_container() -> None:
    snapshot = (
        given().milestone("M3").ticket("ALPHA-10").being_worked().attempt_of("ALPHA-10").running()
    ).build()

    assert snapshot.attempts == (
        TicketAttempt(
            session=SessionId("ALPHA-10"),
            attempt=Attempt(1),
            ticket=key("ALPHA-10"),
            milestone=M3,
            situation=Situation.START_TICKET,
            state=AttemptState.RUNNING,
            requested_at=NOW - timedelta(hours=2),
            profile=PROFILE,
            image=IMAGE,
            argv=ARGV,
            request_state_entered_at=ENTERED,
            started_at=NOW - timedelta(hours=1),
        ),
    )
    assert snapshot.containers == frozenset({SessionId("ALPHA-10")})


def test_an_attempt_that_is_not_running_has_no_container_and_no_start() -> None:
    snapshot = given().milestone("M3").ticket("ALPHA-10").attempt_of("ALPHA-10").build()

    assert (snapshot.attempts[0].state, snapshot.attempts[0].started_at) == (
        AttemptState.REQUESTED,
        None,
    )
    assert snapshot.containers == frozenset()


def test_an_attempt_runs_for_a_duration_before_now() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .running_for(timedelta(hours=3))
        .at(datetime(2026, 10, 15, 18, 0, tzinfo=UTC))
        .build()
    )

    assert snapshot.attempts[0].started_at == datetime(2026, 10, 15, 15, 0, tzinfo=UTC)


def test_the_attempts_of_a_session_are_numbered_from_one() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .ticket("ALPHA-11")
        .attempt_of("ALPHA-10")
        .ended(AttemptState.FAILED)
        .attempt_of("ALPHA-10")
        .in_situation(Situation.RESUME_TICKET)
        .running()
        .attempt_of("ALPHA-11")
        .build()
    )

    assert [(a.id, a.situation) for a in snapshot.attempts] == [
        ("ALPHA-10-a1", Situation.START_TICKET),
        ("ALPHA-10-a2", Situation.RESUME_TICKET),
        ("ALPHA-11-a1", Situation.START_TICKET),
    ]


def test_a_publishing_attempt_is_of_the_current_milestone_and_has_no_ticket() -> None:
    snapshot = given().milestone("M3").publish_attempt().build()

    assert snapshot.attempts == (
        PublishingAttempt(
            session=SessionId("alpha-m3-publish"),
            attempt=Attempt(1),
            milestone=M3,
            state=AttemptState.REQUESTED,
            requested_at=NOW - timedelta(hours=2),
            profile=PROFILE,
            image=IMAGE,
            argv=ARGV,
        ),
    )


def test_an_attempt_of_a_ticket_belongs_to_the_milestone_of_the_ticket() -> None:
    snapshot = (
        given().milestone("M3").ticket("ALPHA-10").milestone("M4").attempt_of("ALPHA-10").build()
    )

    assert snapshot.attempts[0].milestone == M3


def test_an_attempt_of_a_ticket_the_builder_does_not_know_is_refused() -> None:
    with pytest.raises(UnknownTicket) as refused:
        given().milestone("M3").attempt_of("ALPHA-10")

    assert refused.value.key == "ALPHA-10"


def test_a_publishing_attempt_given_before_any_milestone_is_refused() -> None:
    with pytest.raises(NoMilestoneGiven):
        given().publish_attempt()


def test_an_attempt_given_before_any_attempt_cannot_be_changed() -> None:
    with pytest.raises(NoAttemptGiven):
        given().milestone("M3").running()


def test_an_attempt_can_say_who_stopped_it() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .stopped_by(StopCause.TIMEOUT)
        .attempt_of("ALPHA-10")
        .build()
    )

    assert [record.stop_cause for record in snapshot.attempts] == [StopCause.TIMEOUT, None]


def test_a_collected_attempt_has_its_exit_code_and_final_message() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .collecting()
        .exit_code(0)
        .final_message("DONE: ALPHA-10 In Review")
        .build()
    )

    record = snapshot.attempts[0]
    assert (record.state, record.exit_code, record.output) == (
        AttemptState.COLLECTING,
        0,
        ParsedOutput(final_message="DONE: ALPHA-10 In Review"),
    )


def test_an_empty_final_message_is_not_a_missing_one() -> None:
    snapshot = (
        given().milestone("M3").ticket("ALPHA-10").attempt_of("ALPHA-10").final_message("").build()
    )

    assert snapshot.attempts[0].output == ParsedOutput(final_message="")


def test_an_attempt_without_output_has_none() -> None:
    snapshot = (
        given().milestone("M3").ticket("ALPHA-10").attempt_of("ALPHA-10").exit_code(1).build()
    )

    assert snapshot.attempts[0].output is None


def test_a_usage_limit_message_gives_its_reset_time() -> None:
    reset = datetime(2026, 10, 15, 14, 0, tzinfo=UTC)
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .collecting()
        .usage_limit(reset)
        .build()
    )

    assert snapshot.attempts[0].output == ParsedOutput(
        usage_limit=UsageLimitNotice(message="usage limit reached", reset_at=reset)
    )


def test_a_usage_limit_message_may_have_no_readable_reset_time() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .usage_limit()
        .final_message("limit")
        .build()
    )

    assert snapshot.attempts[0].output == ParsedOutput(
        final_message="limit",
        usage_limit=UsageLimitNotice(message="usage limit reached", reset_at=None),
    )


def test_an_ended_attempt_has_its_outcome_and_the_time_it_ended() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .ended(AttemptState.FAILED, reason="interrupted")
        .build()
    )

    record = snapshot.attempts[0]
    assert (record.state, record.outcome_reason, record.ended_at) == (
        AttemptState.FAILED,
        "interrupted",
        NOW,
    )


def test_an_attempt_ended_some_time_ago_has_that_end_time() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .ended(AttemptState.FAILED)
        .ended_ago(timedelta(minutes=10))
        .build()
    )

    assert snapshot.attempts[0].ended_at == NOW - timedelta(minutes=10)


def test_an_attempt_that_ran_has_a_start_time_but_no_container() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .collecting()
        .ran_for(timedelta(hours=2))
        .build()
    )

    assert snapshot.attempts[0].started_at == NOW - timedelta(hours=2)
    assert snapshot.containers == frozenset()


def test_an_attempt_reports_the_tokens_it_used() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .used_tokens(input_tokens=1000, output_tokens=500)
        .build()
    )

    assert snapshot.attempts[0].output == ParsedOutput(
        usage=Usage(input_tokens=1000, output_tokens=500)
    )


def test_an_attempt_cannot_end_in_a_state_that_is_not_an_outcome() -> None:
    builder = given().milestone("M3").ticket("ALPHA-10").attempt_of("ALPHA-10")

    with pytest.raises(NotAnOutcome) as refused:
        builder.ended(AttemptState.RUNNING)

    assert refused.value.state is AttemptState.RUNNING


def test_an_attempt_has_the_entry_times_of_the_states_it_was_requested_and_moved_in() -> None:
    requested = datetime(2026, 10, 14, 8, 0, tzinfo=UTC)
    moved = datetime(2026, 10, 14, 9, 0, tzinfo=UTC)
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .requested_in_state_entered_at(requested)
        .moved_to_state_entered_at(moved)
        .build()
    )

    record = snapshot.attempts[0]
    assert (record.request_state_entered_at, record.moved_state_entered_at) == (requested, moved)


def test_an_attempt_may_owe_the_tracker_moves_and_comments() -> None:
    owed = (
        MoveTicket(ticket=key("ALPHA-10"), transition=TransitionKey.SUBMIT),
        PostComment(issue=key("ALPHA-10"), kind=CommentKind.PICKED_UP, text="Picked up"),
    )
    snapshot = (
        given().milestone("M3").ticket("ALPHA-10").attempt_of("ALPHA-10").owing(*owed).build()
    )

    assert snapshot.attempts[0].pending_tracker_actions == owed


def test_an_attempt_may_not_count_against_the_retry_budget() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .not_counting_against_the_budget()
        .build()
    )

    assert snapshot.attempts[0].counts_against_budget is False


def test_a_ticket_is_held_since_the_state_it_is_in() -> None:
    snapshot = given().milestone("M3").ticket("ALPHA-10").held(HoldReason.BUDGET_EXHAUSTED).build()

    assert snapshot.holds == {
        key("ALPHA-10"): Hold(
            ticket=key("ALPHA-10"),
            reason=HoldReason.BUDGET_EXHAUSTED,
            held_at=NOW - timedelta(minutes=30),
            held_state_entered_at=ENTERED,
        )
    }


def test_a_hold_keeps_the_entry_time_the_ticket_had_when_it_was_set() -> None:
    before = datetime(2026, 10, 10, 8, 0, tzinfo=UTC)
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .held(HoldReason.ORPHAN, state_entered_at=before)
        .build()
    )

    assert snapshot.holds[key("ALPHA-10")].held_state_entered_at == before


def test_the_issue_of_a_milestone_is_held_since_the_publishing_attempt_was_requested() -> None:
    snapshot = (
        given().milestone("M3", issue="ALPHA-903").milestone_held(HoldReason.PUBLISH_FAILED).build()
    )

    assert snapshot.holds == {
        key("ALPHA-903"): Hold(
            ticket=key("ALPHA-903"),
            reason=HoldReason.PUBLISH_FAILED,
            held_at=NOW - timedelta(minutes=30),
            held_state_entered_at=NOW - timedelta(hours=2),
        )
    }


def test_a_milestone_held_before_any_milestone_is_refused() -> None:
    with pytest.raises(NoMilestoneGiven):
        given().milestone_held(HoldReason.PUBLISH_FAILED)


def test_the_project_is_paused_by_the_operator() -> None:
    snapshot = given().paused().build()

    assert snapshot.pause == Pause(cause=PauseCause.MANUAL, since=NOW - timedelta(hours=1))


def test_the_project_is_paused_by_a_usage_limit_until_a_time() -> None:
    until = datetime(2026, 10, 15, 14, 0, tzinfo=UTC)

    snapshot = given().paused_until(until).build()

    assert snapshot.pause == Pause(
        cause=PauseCause.USAGE_LIMIT, since=NOW - timedelta(hours=1), until=until
    )


def test_the_kill_switch_can_be_on() -> None:
    assert given().kill_switch().build().kill_switch is True


def test_preconditions_that_fail_are_listed_in_the_order_given() -> None:
    snapshot = given().failing_precondition("docker").failing_precondition("disk").build()

    assert snapshot.preconditions == Preconditions(failures=("docker", "disk"))


def test_the_time_of_the_snapshot_can_be_set() -> None:
    at = datetime(2026, 10, 15, 14, 0, tzinfo=UTC)

    assert given().at(at).build().now == at
