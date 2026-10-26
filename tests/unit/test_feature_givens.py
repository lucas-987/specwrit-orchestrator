"""The Background and the Given steps of the M1 feature files, written with the builders."""

from datetime import UTC, datetime, timedelta

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.snapshot import (
    Dependency,
    HoldReason,
    Pause,
    PauseCause,
    PullRequestState,
    Snapshot,
)
from orchestrator.core.model.tracker_actions import CommentKind, MoveTicket, PostComment
from orchestrator.core.model.values import Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from support.configs import a_project_config, with_situation
from support.snapshots import ENTERED, NOW, given

M3 = Milestone("M3")
TEN = TicketKey("ALPHA-10")


def states(snapshot: Snapshot) -> dict[str, WorkflowState]:
    return {str(t.key): t.state for m in snapshot.milestones for t in m.tickets}


def test_background_of_the_eligibility_feature() -> None:
    snapshot = given().milestone("M3").build()

    assert [m.key for m in snapshot.milestones] == [M3]
    assert (snapshot.pause, snapshot.kill_switch, snapshot.preconditions.satisfied) == (
        None,
        False,
        True,
    )


def test_background_of_the_milestone_lifecycle_feature() -> None:
    snapshot = (
        given(repositories=("alpha", "alpha-spec"))
        .milestone("M3")
        .ticket("ALPHA-10")
        .ticket("ALPHA-11")
        .depends_on("ALPHA-10")
        .build()
    )

    assert [p.repository for p in snapshot.milestones[0].pull_requests] == ["alpha", "alpha-spec"]
    assert [(t.key, t.dependencies) for t in snapshot.milestones[0].tickets] == [
        (TEN, ()),
        (
            TicketKey("ALPHA-11"),
            (Dependency(key=TEN, milestone=M3, state=WorkflowState.NOT_READY),),
        ),
    ]
    assert (snapshot.pause, snapshot.kill_switch, snapshot.preconditions.satisfied) == (
        None,
        False,
        True,
    )


def test_background_of_the_session_outcome_feature() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .in_situation(Situation.START_TICKET)
        .running()
        .build()
    )
    config = a_project_config(auto_resume=1, retry_backoff=timedelta(minutes=10))

    assert states(snapshot) == {"ALPHA-10": WorkflowState.BEING_WORKED}
    assert [(a.id, a.situation, a.state) for a in snapshot.attempts] == [
        ("ALPHA-10-a1", Situation.START_TICKET, AttemptState.RUNNING)
    ]
    assert (config.auto_resume, config.retry_backoff) == (1, timedelta(minutes=10))


def test_background_of_the_tracker_actions_feature() -> None:
    snapshot = given().milestone("M3").build()

    assert [m.key for m in snapshot.milestones] == [M3]
    assert (snapshot.pause, snapshot.kill_switch, snapshot.preconditions.satisfied) == (
        None,
        False,
        True,
    )


def test_given_a_dependency_in_another_milestone_awaiting_review() -> None:
    snapshot = (
        given()
        .milestone("M2")
        .ticket("ALPHA-4")
        .awaiting_review()
        .milestone("M3")
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-4")
        .build()
    )

    assert snapshot.milestones[1].tickets[0].dependencies == (
        Dependency(
            key=TicketKey("ALPHA-4"),
            milestone=Milestone("M2"),
            state=WorkflowState.AWAITING_REVIEW,
        ),
    )


def test_given_a_ticket_being_worked_by_an_active_session() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .running()
        .ticket("ALPHA-12")
        .ready()
        .build()
    )

    assert states(snapshot) == {
        "ALPHA-10": WorkflowState.BEING_WORKED,
        "ALPHA-12": WorkflowState.READY_TO_PICK,
    }
    assert snapshot.containers == frozenset({SessionId("ALPHA-10")})


def test_given_a_ticket_that_blocks_another() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-13")
        .ready()
        .ticket("ALPHA-12")
        .ready()
        .ticket("ALPHA-14")
        .ready()
        .blocks("ALPHA-12")
        .build()
    )

    assert [d.key for d in snapshot.milestones[0].tickets[1].dependencies] == [
        TicketKey("ALPHA-14")
    ]


def test_given_two_tickets_that_depend_on_each_other() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .ready()
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-10")
        .ticket("ALPHA-10")
        .depends_on("ALPHA-11")
        .build()
    )

    assert [(t.key, [d.key for d in t.dependencies]) for t in snapshot.milestones[0].tickets] == [
        (TEN, [TicketKey("ALPHA-11")]),
        (TicketKey("ALPHA-11"), [TEN]),
    ]


def test_given_a_publishing_session_that_ended_claiming_pull_requests() -> None:
    snapshot = (
        given(repositories=("alpha", "alpha-spec"))
        .milestone("M3")
        .publish_attempt()
        .collecting()
        .exit_code(0)
        .final_message("DONE: 2 pull requests")
        .build()
    )

    record = snapshot.attempts[0]
    assert (
        record.id,
        record.exit_code,
        record.output is not None and record.output.final_message,
    ) == (
        "alpha-m3-publish-a1",
        0,
        "DONE: 2 pull requests",
    )
    assert [p.state for p in snapshot.milestones[0].pull_requests] == [PullRequestState.NONE] * 2


def test_given_a_session_that_hit_a_usage_limit_with_a_reset_time() -> None:
    reset = datetime(2026, 10, 15, 14, 0, tzinfo=UTC)
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .collecting()
        .usage_limit(reset)
        .build()
    )

    output = snapshot.attempts[0].output
    assert output is not None and output.usage_limit is not None
    assert output.usage_limit.reset_at == reset


def test_given_a_ticket_already_resumed_once_since_it_entered_its_state() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .ended(AttemptState.AGENT_STOPPED)
        .attempt_of("ALPHA-10")
        .in_situation(Situation.RESUME_TICKET)
        .collecting()
        .exit_code(1)
        .build()
    )

    assert [(a.id, a.situation, a.request_state_entered_at) for a in snapshot.attempts] == [
        ("ALPHA-10-a1", Situation.START_TICKET, ENTERED),
        ("ALPHA-10-a2", Situation.RESUME_TICKET, ENTERED),
    ]


def test_given_a_prepare_with_two_maintenance_steps() -> None:
    config = with_situation(
        a_project_config(),
        Situation.START_TICKET,
        prepare=("save-partial-state", "reset-workspace"),
    )

    assert config.situations[Situation.START_TICKET].prepare == (
        "save-partial-state",
        "reset-workspace",
    )


def test_given_a_session_running_for_the_timeout_of_its_profile() -> None:
    timeout = timedelta(hours=3)
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .running_for(timeout)
        .build()
    )
    config = with_situation(a_project_config(), Situation.START_TICKET, timeout=timeout)

    started_at = snapshot.attempts[0].started_at
    assert started_at is not None
    assert snapshot.now - started_at == config.situations[Situation.START_TICKET].timeout


def test_given_a_ticket_being_worked_that_nobody_known_works_on() -> None:
    snapshot = given().milestone("M3").ticket("ALPHA-12").being_worked().build()

    assert (snapshot.containers, snapshot.attempts) == (frozenset(), ())


def test_given_a_ticket_held_because_its_retry_budget_is_exhausted() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .held(HoldReason.BUDGET_EXHAUSTED)
        .build()
    )

    assert [(h.ticket, h.reason, h.held_state_entered_at) for h in snapshot.holds.values()] == [
        (TEN, HoldReason.BUDGET_EXHAUSTED, ENTERED)
    ]


def test_given_a_paused_degraded_or_stopped_project_with_a_session_running() -> None:
    base = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .running()
        .milestone("M4")
        .ticket("ALPHA-20")
        .ready()
    )

    assert base.paused().build().pause == Pause(
        cause=PauseCause.MANUAL, since=NOW - timedelta(hours=1)
    )
    assert base.failing_precondition("docker").build().preconditions.satisfied is False
    assert base.kill_switch().build().kill_switch is True


def test_given_a_ticket_in_a_status_the_mapping_does_not_list() -> None:
    snapshot = given().milestone("M3").ticket("ALPHA-7").in_status("Archived").build()

    assert states(snapshot) == {"ALPHA-7": WorkflowState.UNKNOWN}


def test_given_a_session_that_ended_with_each_exit_code_and_final_message() -> None:
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .attempt_of("ALPHA-10")
        .collecting()
        .exit_code(0)
        .final_message("")
        .build()
    )

    output = snapshot.attempts[0].output
    assert (snapshot.attempts[0].exit_code, output and output.final_message) == (0, "")


def test_given_a_delivered_session_whose_submit_was_not_made() -> None:
    submit = MoveTicket(ticket=TEN, transition=TransitionKey.SUBMIT)
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .ended(AttemptState.DELIVERED)
        .owing(submit)
        .ticket("ALPHA-11")
        .ready()
        .depends_on("ALPHA-10")
        .build()
    )

    assert snapshot.attempts[0].pending_tracker_actions == (submit,)


def test_given_pending_actions_overtaken_by_a_human_move() -> None:
    owed = (
        MoveTicket(ticket=TEN, transition=TransitionKey.SUBMIT),
        PostComment(
            issue=TEN,
            kind=CommentKind.REVIEW_REPLIES,
            text="Changes addressed — see the pull request replies",
        ),
    )
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .ready()
        .attempt_of("ALPHA-10")
        .in_situation(Situation.ADDRESS_REVIEW)
        .ended(AttemptState.DELIVERED)
        .owing(*owed)
        .build()
    )

    assert states(snapshot) == {"ALPHA-10": WorkflowState.READY_TO_PICK}
    assert snapshot.attempts[0].pending_tracker_actions == owed


def test_given_a_start_interrupted_before_its_container_started() -> None:
    moved = datetime(2026, 10, 15, 9, 0, tzinfo=UTC)
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .entered(moved)
        .attempt_of("ALPHA-10")
        .ended(AttemptState.FAILED, reason="interrupted")
        .moved_to_state_entered_at(moved)
        .build()
    )

    record = snapshot.attempts[0]
    assert (record.outcome_reason, record.moved_state_entered_at, snapshot.containers) == (
        "interrupted",
        moved,
        frozenset(),
    )


def test_given_pull_requests_merged_in_one_repository_and_open_in_the_other() -> None:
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
