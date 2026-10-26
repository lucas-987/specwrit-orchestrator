from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import (
    Action,
    Decision,
    HoldTicket,
    MilestonePhase,
    Notify,
    RecordOutcome,
    ReleaseHold,
    Severity,
    StartSession,
)
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import HoldReason, PullRequestState
from orchestrator.core.model.tracker_actions import (
    CommentKind,
    MoveTicket,
    PostComment,
    TrackerAction,
)
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.rules.decide import decide
from orchestrator.core.rules.eligibility import failing_rules
from orchestrator.core.rules.milestone import facts_of
from orchestrator.core.rules.starts import pick_review_session_to_start
from support.configs import a_project_config, with_situation
from support.histories import BEFORE_START, FIRST, Past, worked
from support.snapshots import ENTERED, SnapshotBuilder, given

M3 = Milestone("M3")
BACKOFF = timedelta(minutes=10)
REVIEW_SESSION_STOPPED_A_WHILE_AGO = Past(Situation.ADDRESS_REVIEW, BEFORE_START, ended_ago=BACKOFF)
ANOTHER_REVIEW_SESSION = Past(Situation.ADDRESS_REVIEW, ENTERED, ended_ago=BACKOFF)
ADDRESSING = (
    MoveTicket(ticket=TicketKey("ALPHA-10"), transition=TransitionKey.RESUME),
    PostComment(
        issue=TicketKey("ALPHA-10"), kind=CommentKind.ADDRESSING_REVIEW, text="Addressing review"
    ),
)


def a_config(**changes: object) -> ProjectConfig:
    return with_situation(
        a_project_config(
            **({"retry_backoff": BACKOFF, "repositories": ("alpha", "alpha-spec")} | changes)
        ),
        Situation.ADDRESS_REVIEW,
        profile="address",
        argv=("--address", "{ticket}", "--tag", "{session}-a{attempt}"),
        prepare=("reset-workspace",),
        timeout=timedelta(hours=2),
    )


def in_review() -> SnapshotBuilder:
    return given(repositories=("alpha", "alpha-spec")).milestone("M3").pull_requests_open()


def reconcile(builder: SnapshotBuilder, **changes: object) -> Decision:
    return decide(builder.build(), a_config(**changes))


def actions_of(builder: SnapshotBuilder, **changes: object) -> tuple[Action, ...]:
    return reconcile(builder, **changes).actions


def review_session_of(
    ticket: str,
    *,
    attempt: int = 1,
    rule: str = "review.address_next",
    reason: str | None = None,
    tracker_actions: tuple[TrackerAction, ...] | None = None,
) -> StartSession:
    key = TicketKey(ticket)
    return StartSession(
        rule=rule,
        reason=reason or f"{ticket} has changes to address and comes first in {M3}",
        situation=Situation.ADDRESS_REVIEW,
        ticket=key,
        milestone=M3,
        session=SessionId(ticket),
        attempt=Attempt(attempt),
        profile="address",
        argv=("--address", ticket, "--tag", f"{ticket}-a{attempt}"),
        prepare=("reset-workspace",),
        timeout=timedelta(hours=2),
        tracker_actions=(
            (
                MoveTicket(ticket=key, transition=TransitionKey.RESUME),
                PostComment(
                    issue=key, kind=CommentKind.ADDRESSING_REVIEW, text="Addressing review"
                ),
            )
            if tracker_actions is None
            else tracker_actions
        ),
    )


def second_review_session(attempt: int) -> StartSession:
    return review_session_of(
        "ALPHA-10",
        attempt=attempt,
        rule="review.address_again",
        reason=f"ALPHA-10 can address its review again: attempt {attempt - 1} ended and the "
        "backoff passed",
        tracker_actions=(),
    )


@pytest.mark.scenario("M1-S10")
def test_changes_requested_are_addressed_one_ticket_at_a_time_in_dependency_order() -> None:
    """Changes requested are addressed one ticket at a time, in dependency order."""
    both = (
        in_review()
        .ticket("ALPHA-11")
        .changes_to_address()
        .ticket("ALPHA-10")
        .changes_to_address()
        .blocks("ALPHA-11")
    )

    first = reconcile(both)

    assert first.phases == {M3: MilestonePhase.ADDRESSING_REVIEW}
    assert first.actions == (
        review_session_of(
            "ALPHA-10",
            reason="ALPHA-10 has changes to address and comes first in M3",
        ),
    )

    delivered = (
        in_review()
        .ticket("ALPHA-11")
        .changes_to_address()
        .ticket("ALPHA-10")
        .awaiting_review()
        .blocks("ALPHA-11")
        .attempt_of("ALPHA-10")
        .in_situation(Situation.ADDRESS_REVIEW)
        .ended(AttemptState.DELIVERED)
    )

    second = reconcile(delivered)

    assert second.phases == {M3: MilestonePhase.ADDRESSING_REVIEW}
    assert second.actions == (review_session_of("ALPHA-11"),)


def row_start_ticket() -> SnapshotBuilder:
    return given().milestone("M3").ticket("ALPHA-10").ready()


def row_resume_ticket() -> SnapshotBuilder:
    return worked(replace(FIRST, ended_ago=BACKOFF))


def row_address_review() -> SnapshotBuilder:
    return given().milestone("M3").pull_requests_open().ticket("ALPHA-10").changes_to_address()


def a_work_session(*, rule: str, reason: str, situation: Situation, attempt: int) -> StartSession:
    """The session of a situation the test configuration leaves at its defaults."""
    return StartSession(
        rule=rule,
        reason=reason,
        situation=situation,
        ticket=TicketKey("ALPHA-10"),
        milestone=M3,
        session=SessionId("ALPHA-10"),
        attempt=Attempt(attempt),
        profile="work",
        argv=(),
        prepare=(),
        timeout=timedelta(hours=3),
        tracker_actions=(),
    )


@pytest.mark.scenario("M1-S28")
@pytest.mark.parametrize(
    ("builder", "start", "notices"),
    [
        pytest.param(
            row_start_ticket,
            replace(
                a_work_session(
                    rule="ticket.start",
                    reason="ALPHA-10 is the first eligible ticket of M3",
                    situation=Situation.START_TICKET,
                    attempt=1,
                ),
                tracker_actions=(
                    MoveTicket(ticket=TicketKey("ALPHA-10"), transition=TransitionKey.START),
                    PostComment(
                        issue=TicketKey("ALPHA-10"), kind=CommentKind.PICKED_UP, text="Picked up"
                    ),
                ),
            ),
            (
                Notify(
                    rule="milestone.started",
                    reason="first session of M3",
                    event="milestone.started",
                    severity=Severity.INFO,
                    subject="alpha:M3",
                    one_time=True,
                ),
            ),
            id="ready-to-pick",
        ),
        pytest.param(
            row_resume_ticket,
            replace(
                a_work_session(
                    rule="ticket.resume",
                    reason="ALPHA-10 can be resumed: attempt 1 ended and the backoff passed",
                    situation=Situation.RESUME_TICKET,
                    attempt=2,
                ),
                tracker_actions=(
                    PostComment(
                        issue=TicketKey("ALPHA-10"), kind=CommentKind.RESUMED, text="Resumed"
                    ),
                ),
            ),
            (),
            id="being-worked-after-a-stopped-attempt",
        ),
        pytest.param(
            row_address_review,
            review_session_of("ALPHA-10"),
            (),
            id="changes-to-address-with-pull-requests-open",
        ),
    ],
)
def test_the_moves_before_a_session_depend_on_its_situation(
    builder: Callable[[], SnapshotBuilder],
    start: StartSession,
    notices: tuple[Action, ...],
) -> None:
    """The moves before a session depend on its situation."""
    assert actions_of(builder(), repositories=("alpha",)) == (start, *notices)


def test_a_review_session_active_starts_no_second_review_session() -> None:
    running = (
        in_review()
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .in_situation(Situation.ADDRESS_REVIEW)
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .running()
        .ticket("ALPHA-11")
        .changes_to_address()
    )

    decision = reconcile(running, max_concurrent=2)

    assert decision.phases == {M3: MilestonePhase.ADDRESSING_REVIEW}
    assert decision.actions == ()


def test_a_session_of_another_kind_active_in_the_milestone_starts_no_review_session() -> None:
    busy = (
        in_review()
        .ticket("ALPHA-10")
        .changes_to_address()
        .ticket("ALPHA-12")
        .being_worked()
        .attempt_of("ALPHA-12")
        .running()
    )

    assert actions_of(busy, max_concurrent=2) == ()


def test_a_review_session_needs_a_free_session_slot() -> None:
    busy = (
        in_review()
        .ticket("ALPHA-10")
        .changes_to_address()
        .milestone("M4")
        .ticket("ALPHA-20")
        .being_worked()
        .attempt_of("ALPHA-20")
        .running()
    )

    assert actions_of(busy) == ()
    assert actions_of(busy, max_concurrent=2) == (review_session_of("ALPHA-10"),)


@pytest.mark.parametrize("overlay", ["paused", "kill_switch"])
def test_a_paused_project_or_the_kill_switch_starts_no_review_session(overlay: str) -> None:
    builder = getattr(in_review().ticket("ALPHA-10").changes_to_address(), overlay)()

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.ADDRESSING_REVIEW}
    assert decision.actions == ()


def test_a_ticket_to_address_while_one_pull_request_is_merged_and_another_open() -> None:
    builder = (
        given(repositories=("alpha", "alpha-spec"))
        .milestone("M3")
        .pull_request("alpha", PullRequestState.MERGED)
        .pull_request("alpha-spec", PullRequestState.OPEN)
        .ticket("ALPHA-10")
        .changes_to_address()
    )

    decision = reconcile(builder)

    assert decision.phases == {M3: MilestonePhase.ADDRESSING_REVIEW}
    assert decision.actions == (review_session_of("ALPHA-10"),)


@pytest.mark.parametrize(
    ("alpha", "spec", "phase", "actions"),
    [
        pytest.param(
            PullRequestState.OPEN,
            PullRequestState.NONE,
            MilestonePhase.AWAITING_HUMAN,
            (
                Notify(
                    rule="milestone.awaiting_human",
                    reason="M3 waits for the human: ALPHA-10 changes_to_address",
                    event="milestone.awaiting_human",
                    severity=Severity.INFO,
                    subject="alpha:M3",
                    one_time=True,
                ),
            ),
            id="one-pull-request-missing",
        ),
        pytest.param(
            PullRequestState.MERGED,
            PullRequestState.MERGED,
            MilestonePhase.MERGED,
            (),
            id="all-merged",
        ),
    ],
)
def test_without_an_open_pull_request_in_every_repository_no_review_session_starts(
    alpha: PullRequestState,
    spec: PullRequestState,
    phase: MilestonePhase,
    actions: tuple[Action, ...],
) -> None:
    builder = (
        given(repositories=("alpha", "alpha-spec"))
        .milestone("M3")
        .pull_request("alpha", alpha)
        .pull_request("alpha-spec", spec)
        .ticket("ALPHA-10")
        .changes_to_address()
    )

    decision = reconcile(builder)

    assert decision.phases == {M3: phase}
    assert decision.actions == actions


def test_a_review_session_wins_over_a_ticket_ready_to_pick() -> None:
    builder = in_review().ticket("ALPHA-10").changes_to_address().ticket("ALPHA-11").ready()

    decision = reconcile(builder, max_concurrent=2)

    assert decision.phases == {M3: MilestonePhase.ADDRESSING_REVIEW}
    assert decision.actions == (review_session_of("ALPHA-10"),)


def test_two_tickets_without_dependency_are_taken_by_tracker_rank() -> None:
    builder = (
        in_review()
        .ticket("ALPHA-10")
        .changes_to_address()
        .rank("0002")
        .ticket("ALPHA-11")
        .changes_to_address()
        .rank("0001")
    )

    assert actions_of(builder) == (review_session_of("ALPHA-11"),)


def test_only_a_ticket_to_address_gets_a_review_session() -> None:
    builder = (
        in_review()
        .ticket("ALPHA-9")
        .awaiting_review()
        .ticket("ALPHA-10")
        .needs_human()
        .ticket("ALPHA-11")
        .changes_to_address()
    )

    assert actions_of(builder) == (review_session_of("ALPHA-11"),)


def test_a_review_session_is_not_started_in_a_milestone_with_a_dependency_cycle() -> None:
    cycle = (
        in_review()
        .ticket("ALPHA-10")
        .changes_to_address()
        .ticket("ALPHA-11")
        .changes_to_address()
        .depends_on("ALPHA-10")
        .ticket("ALPHA-10")
        .depends_on("ALPHA-11")
    )

    assert actions_of(cycle) == (
        Notify(
            rule="milestone.dependency_cycle",
            reason="M3 has a dependency cycle between ALPHA-10, ALPHA-11",
            event="project.degraded",
            severity=Severity.CRITICAL,
            subject="alpha:dependency_cycle:M3",
            one_time=False,
        ),
    )


@pytest.mark.parametrize("state", [AttemptState.AGENT_STOPPED, AttemptState.FAILED])
def test_a_review_session_that_stopped_or_failed_is_run_again_after_the_backoff(
    state: AttemptState,
) -> None:
    stopped = worked(replace(REVIEW_SESSION_STOPPED_A_WHILE_AGO, state=state)).pull_requests_open()

    decision = reconcile(stopped)

    assert decision.phases == {M3: MilestonePhase.ADDRESSING_REVIEW}
    assert decision.actions == (second_review_session(2),)


@pytest.mark.parametrize(
    ("since_the_end", "starts"),
    [
        pytest.param(BACKOFF - timedelta(seconds=1), False, id="one-second-before"),
        pytest.param(BACKOFF, True, id="at-the-backoff"),
    ],
)
def test_the_review_session_is_run_again_at_the_end_of_the_backoff(
    since_the_end: timedelta, starts: bool
) -> None:
    stopped = worked(
        replace(REVIEW_SESSION_STOPPED_A_WHILE_AGO, ended_ago=since_the_end)
    ).pull_requests_open()

    decision = reconcile(stopped)

    assert decision.phases == {M3: MilestonePhase.ADDRESSING_REVIEW}
    assert decision.actions == ((second_review_session(2),) if starts else ())


def test_the_interrupted_review_session_is_run_again_before_a_new_one_starts() -> None:
    builder = (
        worked(REVIEW_SESSION_STOPPED_A_WHILE_AGO)
        .pull_requests_open()
        .ticket("ALPHA-11")
        .changes_to_address()
    )

    assert actions_of(builder, max_concurrent=2) == (second_review_session(2),)


def test_while_the_backoff_runs_no_other_review_session_starts() -> None:
    builder = (
        worked(replace(REVIEW_SESSION_STOPPED_A_WHILE_AGO, ended_ago=timedelta(minutes=1)))
        .pull_requests_open()
        .ticket("ALPHA-11")
        .changes_to_address()
    )

    assert actions_of(builder, max_concurrent=2) == ()


def test_the_second_run_is_the_next_attempt_of_the_session() -> None:
    twice = worked(
        replace(REVIEW_SESSION_STOPPED_A_WHILE_AGO, ended_ago=BACKOFF * 3),
        replace(ANOTHER_REVIEW_SESSION, ended_ago=BACKOFF),
    ).pull_requests_open()

    assert actions_of(twice, auto_resume=2) == (second_review_session(3),)


def test_a_review_session_run_again_waits_for_a_free_session_slot() -> None:
    busy = (
        worked(REVIEW_SESSION_STOPPED_A_WHILE_AGO)
        .pull_requests_open()
        .milestone("M4")
        .ticket("ALPHA-20")
        .being_worked()
        .attempt_of("ALPHA-20")
        .running()
    )

    assert actions_of(busy) == ()


def a_budget_spent_review_session() -> SnapshotBuilder:
    return worked(
        replace(REVIEW_SESSION_STOPPED_A_WHILE_AGO, ended_ago=BACKOFF * 3),
        replace(ANOTHER_REVIEW_SESSION, ended_ago=BACKOFF),
    ).pull_requests_open()


def test_a_review_session_whose_budget_is_spent_is_not_run_again() -> None:
    decision = reconcile(a_budget_spent_review_session())

    assert decision.phases == {M3: MilestonePhase.ADDRESSING_REVIEW}
    assert decision.actions == ()


def test_a_review_session_whose_budget_is_spent_blocks_every_other_review_session() -> None:
    builder = a_budget_spent_review_session().ticket("ALPHA-11").changes_to_address()

    assert actions_of(builder, max_concurrent=2) == ()


def test_a_held_ticket_is_not_run_again() -> None:
    held = (
        worked(REVIEW_SESSION_STOPPED_A_WHILE_AGO)
        .pull_requests_open()
        .ticket("ALPHA-10")
        .held(HoldReason.BUDGET_EXHAUSTED, ENTERED)
    )

    decision = reconcile(held)

    assert decision.phases == {M3: MilestonePhase.ADDRESSING_REVIEW}
    assert decision.actions == ()


def test_a_held_review_session_blocks_every_other_review_session() -> None:
    held = (
        worked(REVIEW_SESSION_STOPPED_A_WHILE_AGO)
        .pull_requests_open()
        .ticket("ALPHA-10")
        .held(HoldReason.BUDGET_EXHAUSTED, ENTERED)
        .ticket("ALPHA-11")
        .changes_to_address()
    )

    assert actions_of(held, max_concurrent=2) == ()


def test_a_hold_of_an_earlier_state_entry_does_not_stop_the_review_session_being_run_again() -> (
    None
):
    old_hold = (
        worked(REVIEW_SESSION_STOPPED_A_WHILE_AGO)
        .pull_requests_open()
        .ticket("ALPHA-10")
        .held(HoldReason.BUDGET_EXHAUSTED, BEFORE_START)
    )

    assert actions_of(old_hold) == (
        ReleaseHold(
            rule="ticket.release",
            reason="ALPHA-10 left the state entry it was held in (budget_exhausted)",
            ticket=TicketKey("ALPHA-10"),
            hold=HoldReason.BUDGET_EXHAUSTED,
        ),
        second_review_session(2),
    )


def test_a_hold_of_another_ticket_does_not_stop_the_review_session_being_run_again() -> None:
    other_held = (
        worked(REVIEW_SESSION_STOPPED_A_WHILE_AGO)
        .pull_requests_open()
        .ticket("ALPHA-11")
        .changes_to_address()
        .held(HoldReason.BUDGET_EXHAUSTED, ENTERED)
    )

    assert actions_of(other_held) == (second_review_session(2),)


def test_with_two_interrupted_review_sessions_only_the_first_in_order_is_run_again() -> None:
    second_stopped = (
        worked(replace(REVIEW_SESSION_STOPPED_A_WHILE_AGO, ended_ago=timedelta(minutes=1)))
        .pull_requests_open()
        .ticket("ALPHA-11")
        .being_worked()
        .attempt_of("ALPHA-11")
        .in_situation(Situation.ADDRESS_REVIEW)
        .requested_in_state_entered_at(BEFORE_START)
        .moved_to_state_entered_at(ENTERED)
        .ended(AttemptState.AGENT_STOPPED)
        .ended_ago(BACKOFF)
    )

    assert actions_of(second_stopped, max_concurrent=2) == ()


def test_an_interrupted_review_session_left_out_of_the_order_starts_no_other_one() -> None:
    snapshot = worked(REVIEW_SESSION_STOPPED_A_WHILE_AGO).pull_requests_open().build()
    config = a_config()
    facts = facts_of(snapshot.milestones[0], failing_rules(snapshot, config), snapshot.attempts)

    assert pick_review_session_to_start(snapshot, config, facts, ()) is None


@pytest.mark.parametrize(
    "state",
    [
        AttemptState.DELIVERED,
        AttemptState.HANDED_TO_HUMAN,
        AttemptState.TIMED_OUT,
        AttemptState.CANCELLED,
        AttemptState.USAGE_LIMITED,
    ],
)
def test_only_a_stopped_or_failed_review_session_is_run_again(state: AttemptState) -> None:
    ended = worked(replace(REVIEW_SESSION_STOPPED_A_WHILE_AGO, state=state)).pull_requests_open()

    assert actions_of(ended) == ()


def test_a_stopped_ticket_session_under_open_pull_requests_is_not_a_review_session() -> None:
    plain = worked(replace(FIRST, ended_ago=BACKOFF)).pull_requests_open()

    decision = reconcile(plain)

    assert decision.phases == {M3: MilestonePhase.IN_REVIEW}
    assert decision.actions == ()


FIRST_REVIEW_SESSION_FAILED = Past(Situation.ADDRESS_REVIEW, BEFORE_START, state=None)
SECOND_REVIEW_SESSION_FAILED = Past(Situation.ADDRESS_REVIEW, ENTERED, state=None)


def stopped_review_session(attempt: int, outcome: AttemptState) -> RecordOutcome:
    return RecordOutcome(
        rule="attempt.collect",
        reason=f"ALPHA-10-a{attempt} ended {outcome.value}",
        ticket=TicketKey("ALPHA-10"),
        session=SessionId("ALPHA-10"),
        attempt=Attempt(attempt),
        outcome=outcome,
        tracker_actions=(),
    )


def held_after(attempt: int, outcome: AttemptState, spent: int, allowed: int) -> tuple[Action, ...]:
    return (
        HoldTicket(
            rule="ticket.hold",
            reason=f"retry budget exhausted: {spent} of {allowed} automatic resumptions used",
            ticket=TicketKey("ALPHA-10"),
            hold=HoldReason.BUDGET_EXHAUSTED,
            state_entered_at=ENTERED,
        ),
        Notify(
            rule="ticket.held",
            reason="budget_exhausted",
            event="ticket.held",
            severity=Severity.WARNING,
            subject="alpha:ALPHA-10",
            one_time=False,
            message=(
                "ALPHA-10 is held: retry budget exhausted after "
                f"ALPHA-10-a{attempt} ended {outcome.value}"
            ),
        ),
    )


def test_a_failed_review_session_within_the_budget_is_recorded_and_not_held() -> None:
    assert actions_of(worked(FIRST_REVIEW_SESSION_FAILED).pull_requests_open()) == (
        stopped_review_session(1, AttemptState.FAILED),
    )


def test_a_stopped_review_session_within_the_budget_is_recorded_and_not_held() -> None:
    # `state=None` is a review session that has just exited with code 1; with exit code 0 and no
    # final message the same record is collected as `agent_stopped`.
    stopped = worked(Past(Situation.ADDRESS_REVIEW, BEFORE_START, state=None)).pull_requests_open()
    snapshot = stopped.build()
    record = replace(snapshot.attempts[0], exit_code=0)
    agent_stopped = replace(snapshot, attempts=(record,))

    assert decide(agent_stopped, a_config()).actions == (
        stopped_review_session(1, AttemptState.AGENT_STOPPED),
    )


def test_a_review_session_that_fails_with_the_budget_spent_holds_the_ticket() -> None:
    again = worked(
        replace(REVIEW_SESSION_STOPPED_A_WHILE_AGO, ended_ago=BACKOFF * 2),
        SECOND_REVIEW_SESSION_FAILED,
    ).pull_requests_open()

    assert actions_of(again) == (
        stopped_review_session(2, AttemptState.FAILED),
        *held_after(2, AttemptState.FAILED, spent=1, allowed=1),
    )


def test_a_review_session_that_fails_with_no_automatic_resumption_allowed_holds_the_ticket() -> (
    None
):
    assert actions_of(worked(FIRST_REVIEW_SESSION_FAILED).pull_requests_open(), auto_resume=0) == (
        stopped_review_session(1, AttemptState.FAILED),
        *held_after(1, AttemptState.FAILED, spent=0, allowed=0),
    )


def test_a_ticket_session_active_under_open_pull_requests_is_not_a_review_session() -> None:
    working = in_review().ticket("ALPHA-12").being_worked().attempt_of("ALPHA-12").running()

    decision = reconcile(working)

    assert decision.phases == {M3: MilestonePhase.IN_REVIEW}
    assert decision.actions == ()


@pytest.mark.parametrize(
    ("max_concurrent", "started"),
    [
        pytest.param(1, ["ALPHA-30"], id="one-slot"),
        pytest.param(2, ["ALPHA-30", "ALPHA-40"], id="two-slots"),
        pytest.param(3, ["ALPHA-30", "ALPHA-40", "ALPHA-50"], id="three-slots"),
    ],
)
def test_each_review_session_takes_a_slot_in_the_order_of_the_milestones(
    max_concurrent: int, started: list[str]
) -> None:
    builder = given(repositories=("alpha", "alpha-spec"))
    for milestone, ticket in (("M3", "ALPHA-30"), ("M4", "ALPHA-40"), ("M5", "ALPHA-50")):
        builder = (
            builder.milestone(milestone).pull_requests_open().ticket(ticket).changes_to_address()
        )

    decision = reconcile(builder, max_concurrent=max_concurrent)

    assert [a.ticket for a in decision.actions if isinstance(a, StartSession)] == [
        TicketKey(key) for key in started
    ]
