from datetime import datetime, timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import StartSession
from orchestrator.core.model.snapshot import Preconditions
from orchestrator.core.model.tracker_actions import (
    ActionResult,
    CommentKind,
    Moved,
    MoveTicket,
    PostComment,
    Posted,
    Refused,
    ResultLost,
)
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.rules.decide import decide
from orchestrator.core.session.preparation import (
    MaintenanceStep,
    Preparation,
    maintenance_steps,
    prepare,
)
from support.configs import a_project_config, with_situation
from support.snapshots import given

KEY = TicketKey("ALPHA-10")
START = MoveTicket(ticket=KEY, transition=TransitionKey.START)
PICKED_UP = PostComment(issue=KEY, kind=CommentKind.PICKED_UP, text="Picked up")
RESUME = MoveTicket(ticket=KEY, transition=TransitionKey.RESUME)
RESUMED = PostComment(issue=KEY, kind=CommentKind.RESUMED, text="Resumed")
ADDRESSING = PostComment(issue=KEY, kind=CommentKind.ADDRESSING_REVIEW, text="Addressing review")
MOVED_AT = datetime(2026, 3, 2, 9, 30)
SAVE = MaintenanceStep(name="save-partial-state", output_file="save-partial-state.log")
RESET = MaintenanceStep(name="reset-workspace", output_file="reset-workspace.log")
OK = Preconditions()


def a_start(
    situation: Situation = Situation.START_TICKET,
    actions: tuple[MoveTicket | PostComment, ...] = (START, PICKED_UP),
    prepare_with: tuple[str, ...] = ("save-partial-state", "reset-workspace"),
) -> StartSession:
    return StartSession(
        rule="ticket.start",
        reason="",
        situation=situation,
        ticket=KEY,
        milestone=Milestone("M3"),
        session=SessionId("ALPHA-10"),
        attempt=Attempt(1),
        profile="work",
        argv=(),
        prepare=prepare_with,
        timeout=timedelta(hours=1),
        tracker_actions=actions,
    )


def moved(at: datetime = MOVED_AT) -> Moved:
    return Moved(entered_at=at)


def test_the_maintenance_steps_are_named_with_their_output_file_in_order() -> None:
    assert maintenance_steps(a_start()) == (SAVE, RESET)


def test_no_maintenance_step_gives_no_step() -> None:
    assert maintenance_steps(a_start(prepare_with=())) == ()


def test_the_first_tracker_action_comes_first() -> None:
    assert prepare(a_start(), OK, [], []) == Preparation(
        state=AttemptState.PREPARING, reason="preparing", next=START
    )


def test_the_comment_follows_an_applied_move_and_the_entry_time_is_recorded() -> None:
    assert prepare(a_start(), OK, [moved()], []) == Preparation(
        state=AttemptState.PREPARING,
        reason="preparing",
        next=PICKED_UP,
        moved_state_entered_at=MOVED_AT,
    )


def test_the_first_maintenance_step_follows_the_tracker_actions() -> None:
    assert prepare(a_start(), OK, [moved(), Posted()], []) == Preparation(
        state=AttemptState.PREPARING,
        reason="preparing",
        next=SAVE,
        moved_state_entered_at=MOVED_AT,
    )


@pytest.mark.scenario("M1-S19")
def test_the_partial_state_is_saved_before_the_workspace_is_reset() -> None:
    """The partial state is saved before the workspace is reset."""
    start = a_start()
    steps = maintenance_steps(start)
    after_save = prepare(start, OK, [moved(), Posted()], [0])
    after_reset = prepare(start, OK, [moved(), Posted()], [0, 0])
    failed_save = prepare(start, OK, [moved(), Posted()], [1])

    assert steps == (SAVE, RESET)
    assert after_save == Preparation(
        state=AttemptState.PREPARING,
        reason="preparing",
        next=RESET,
        moved_state_entered_at=MOVED_AT,
        output_files=("save-partial-state.log",),
    )
    assert after_reset == Preparation(
        state=AttemptState.STARTING,
        reason="preparation succeeded",
        moved_state_entered_at=MOVED_AT,
        output_files=("save-partial-state.log", "reset-workspace.log"),
    )
    assert failed_save == Preparation(
        state=AttemptState.FAILED,
        reason="preparation failed: the maintenance step save-partial-state exited with code 1",
        moved_state_entered_at=MOVED_AT,
        output_files=("save-partial-state.log",),
    )


def test_the_second_step_failing_still_names_the_output_of_the_first() -> None:
    assert prepare(a_start(), OK, [moved(), Posted()], [0, 2]) == Preparation(
        state=AttemptState.FAILED,
        reason="preparation failed: the maintenance step reset-workspace exited with code 2",
        moved_state_entered_at=MOVED_AT,
        output_files=("save-partial-state.log", "reset-workspace.log"),
    )


def test_no_maintenance_step_goes_to_starting_after_the_tracker_actions() -> None:
    assert prepare(a_start(prepare_with=()), OK, [moved(), Posted()], []) == Preparation(
        state=AttemptState.STARTING,
        reason="preparation succeeded",
        moved_state_entered_at=MOVED_AT,
    )


@pytest.mark.scenario("M1-S29")
def test_a_refused_move_before_a_session_starts_no_container() -> None:
    """A refused move before a session starts no container."""
    snapshot = given().milestone("M3").ticket("ALPHA-10").ready().build()
    (session,) = [
        action
        for action in decide(
            snapshot,
            with_situation(
                a_project_config(), Situation.START_TICKET, prepare=("save-partial-state",)
            ),
        ).actions
        if isinstance(action, StartSession)
    ]

    refused = prepare(session, OK, [Refused()], [])
    reason = "preparation failed: the transition start of ALPHA-10 was refused"
    after = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .ready()
        .attempt_of("ALPHA-10")
        .ended(refused.state, refused.reason)
        .build()
    )
    again = [
        action
        for action in decide(
            after, with_situation(a_project_config(), Situation.START_TICKET)
        ).actions
        if isinstance(action, StartSession)
    ]

    assert session.tracker_actions[0] == START
    assert refused == Preparation(state=AttemptState.FAILED, reason=reason)
    assert [(a.rule, a.ticket, a.attempt) for a in again] == [("ticket.start", KEY, Attempt(2))]


@pytest.mark.parametrize(
    ("prepare_with", "expected"),
    [
        (
            ("save-partial-state", "reset-workspace"),
            Preparation(
                state=AttemptState.PREPARING,
                reason="preparing",
                next=SAVE,
                moved_state_entered_at=MOVED_AT,
            ),
        ),
        (
            (),
            Preparation(
                state=AttemptState.STARTING,
                reason="preparation succeeded",
                moved_state_entered_at=MOVED_AT,
            ),
        ),
    ],
)
def test_a_refused_comment_does_not_stop_the_session(
    prepare_with: tuple[str, ...], expected: Preparation
) -> None:
    assert prepare(a_start(prepare_with=prepare_with), OK, [moved(), Refused()], []) == expected


def test_a_refused_resume_before_an_address_review_runs_no_step() -> None:
    start = a_start(Situation.ADDRESS_REVIEW, (RESUME, ADDRESSING))

    assert prepare(start, OK, [Refused()], []) == Preparation(
        state=AttemptState.FAILED,
        reason="preparation failed: the transition resume of ALPHA-10 was refused",
    )


def test_a_lost_resume_on_a_ticket_left_in_changes_to_address_fails_the_attempt() -> None:
    start = a_start(Situation.ADDRESS_REVIEW, (RESUME, ADDRESSING))
    lost = ResultLost(state=WorkflowState.CHANGES_TO_ADDRESS, entered_at=MOVED_AT)

    assert prepare(start, OK, [lost], []) == Preparation(
        state=AttemptState.FAILED,
        reason="preparation failed: the transition resume of ALPHA-10 was refused",
    )


def test_a_resumed_ticket_posts_its_comment_and_records_no_entry_time() -> None:
    start = a_start(Situation.RESUME_TICKET, (RESUMED,), prepare_with=())

    assert prepare(start, OK, [], []).next == RESUMED
    assert prepare(start, OK, [Posted()], []) == Preparation(
        state=AttemptState.STARTING, reason="preparation succeeded"
    )


def test_a_move_whose_result_was_lost_on_a_ticket_already_being_worked_records_its_entry() -> None:
    lost = ResultLost(state=WorkflowState.BEING_WORKED, entered_at=MOVED_AT)

    assert prepare(a_start(), OK, [lost], []) == Preparation(
        state=AttemptState.PREPARING,
        reason="preparing",
        next=PICKED_UP,
        moved_state_entered_at=MOVED_AT,
    )


def test_a_move_whose_result_was_lost_on_a_ticket_not_moved_fails_the_attempt() -> None:
    lost = ResultLost(state=WorkflowState.READY_TO_PICK, entered_at=MOVED_AT)

    assert prepare(a_start(), OK, [lost], []) == Preparation(
        state=AttemptState.FAILED,
        reason="preparation failed: the transition start of ALPHA-10 was refused",
    )


def test_a_comment_whose_result_was_lost_does_not_stop_the_session() -> None:
    lost = ResultLost(state=WorkflowState.BEING_WORKED, entered_at=MOVED_AT)

    assert prepare(a_start(), OK, [moved(), lost], []) == Preparation(
        state=AttemptState.PREPARING,
        reason="preparing",
        next=SAVE,
        moved_state_entered_at=MOVED_AT,
    )


def test_preconditions_checked_again_fail_the_attempt_before_any_tracker_action() -> None:
    failing = Preconditions(failures=("git_reachable", "disk_space"))

    assert prepare(a_start(), failing, [], []) == Preparation(
        state=AttemptState.FAILED,
        reason="preparation failed: precondition failed: git_reachable, disk_space",
    )


def test_a_failed_preparation_reason_is_not_an_exit_code_reason() -> None:
    steps = prepare(a_start(), OK, [moved(), Posted()], [1])
    move = prepare(a_start(), OK, [Refused()], [])
    checks = prepare(a_start(), Preconditions(failures=("disk_space",)), [], [])

    assert [p.reason.startswith("preparation failed: ") for p in (steps, move, checks)] == [
        True,
        True,
        True,
    ]


def test_results_beyond_the_plan_are_ignored() -> None:
    results: list[ActionResult] = [moved(), Posted(), Posted()]

    assert prepare(a_start(prepare_with=()), OK, results, [0]) == Preparation(
        state=AttemptState.STARTING,
        reason="preparation succeeded",
        moved_state_entered_at=MOVED_AT,
    )


def test_a_failing_step_hides_the_files_of_the_steps_after_it() -> None:
    assert prepare(a_start(), OK, [moved(), Posted()], [1, 0]) == Preparation(
        state=AttemptState.FAILED,
        reason="preparation failed: the maintenance step save-partial-state exited with code 1",
        moved_state_entered_at=MOVED_AT,
        output_files=("save-partial-state.log",),
    )


def test_exit_codes_beyond_the_steps_are_ignored() -> None:
    assert prepare(a_start(), OK, [moved(), Posted()], [0, 0, 1]) == Preparation(
        state=AttemptState.STARTING,
        reason="preparation succeeded",
        moved_state_entered_at=MOVED_AT,
        output_files=("save-partial-state.log", "reset-workspace.log"),
    )


def test_the_reconcile_after_a_refused_start_starts_the_ticket_again_as_a_new_attempt() -> None:
    config = with_situation(
        a_project_config(), Situation.START_TICKET, prepare=("save-partial-state",)
    )
    snapshot = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .ready()
        .attempt_of("ALPHA-10")
        .ended(
            AttemptState.FAILED,
            "preparation failed: the transition start of ALPHA-10 was refused",
        )
        .build()
    )

    (action,) = [a for a in decide(snapshot, config).actions if isinstance(a, StartSession)]

    assert (action.rule, action.situation, action.session, action.attempt) == (
        "ticket.start",
        Situation.START_TICKET,
        SessionId("ALPHA-10"),
        Attempt(2),
    )
    assert action.tracker_actions == (START, PICKED_UP)
