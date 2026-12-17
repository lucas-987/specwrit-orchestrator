import dataclasses
from collections.abc import Callable
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any

import pytest

from orchestrator.core.model.attempts import (
    AttemptState,
    PublishingAttempt,
    Situation,
    TicketAttempt,
    publish_session,
)
from orchestrator.core.model.decision import Action, Decision, MilestonePhase, TrackerStep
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
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.session.profiles import SITUATIONS
from support.snapshots import given

NOW = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
TEN = TicketKey("ALPHA-10")


def dependency() -> Dependency:
    return Dependency(
        key=TicketKey("ALPHA-4"), milestone=Milestone("M2"), state=WorkflowState.FINISHED
    )


def ticket() -> Ticket:
    return Ticket(
        key=TEN,
        state=WorkflowState.READY_TO_PICK,
        status="Ready",
        dependencies=(dependency(),),
        rank="0001",
        state_entered_at=NOW,
    )


def pull_request() -> PullRequest:
    return PullRequest(
        repository="alpha", state=PullRequestState.OPEN, url="https://example.org/alpha/pull/1"
    )


def milestone() -> MilestoneSnapshot:
    return MilestoneSnapshot(
        key=Milestone("M3"),
        issue=TicketKey("ALPHA-100"),
        tickets=(ticket(),),
        pull_requests=(pull_request(),),
    )


def usage() -> Usage:
    return Usage(input_tokens=10, output_tokens=20, turns=3, cost=0.5)


def output() -> ParsedOutput:
    return ParsedOutput(
        final_message="DONE: ALPHA-10 In Review",
        usage_limit=UsageLimitNotice(message="limit reached", reset_at=NOW),
        usage=usage(),
    )


def move() -> MoveTicket:
    return MoveTicket(ticket=TEN, transition=TransitionKey.SUBMIT)


def attempt() -> TicketAttempt:
    return TicketAttempt(
        session=SessionId("ALPHA-10"),
        attempt=Attempt(1),
        ticket=TEN,
        milestone=Milestone("M3"),
        situation=Situation.START_TICKET,
        state=AttemptState.COLLECTING,
        requested_at=NOW,
        profile="work",
        image="agent-runner",
        argv=("claude",),
        request_state_entered_at=NOW,
        pending_tracker_actions=(move(),),
        exit_code=0,
        output=output(),
    )


def hold() -> Hold:
    return Hold(
        ticket=TEN,
        reason=HoldReason.BUDGET_EXHAUSTED,
        held_at=NOW,
        held_state_entered_at=NOW,
    )


def pause() -> Pause:
    return Pause(cause=PauseCause.USAGE_LIMIT, since=NOW, until=NOW + timedelta(hours=1))


def snapshot() -> Snapshot:
    return Snapshot(
        project=ProjectId("alpha"),
        now=NOW,
        milestones=(milestone(),),
        containers=frozenset({SessionId("ALPHA-10")}),
        attempts=(attempt(),),
        holds={TEN: hold()},
        pause=pause(),
        kill_switch=False,
        preconditions=Preconditions(failures=("docker",)),
    )


def step() -> TrackerStep:
    return TrackerStep(rule="tracker.reapply", reason="left over", action=move())


def decision() -> Decision:
    return Decision(actions=(step(),), phases={Milestone("M3"): MilestonePhase.IMPLEMENTING})


VALUES: dict[str, tuple[Callable[[], Any], str]] = {
    "dependency": (dependency, "state"),
    "ticket": (ticket, "state"),
    "pull request": (pull_request, "state"),
    "milestone": (milestone, "tickets"),
    "usage": (usage, "turns"),
    "output": (output, "final_message"),
    "move": (move, "transition"),
    "comment": (
        lambda: PostComment(issue=TEN, kind=CommentKind.PICKED_UP, text="Picked up"),
        "text",
    ),
    "attempt": (attempt, "state"),
    "hold": (hold, "reason"),
    "pause": (pause, "until"),
    "preconditions": (lambda: Preconditions(failures=()), "failures"),
    "snapshot": (snapshot, "kill_switch"),
    "tracker step": (step, "rule"),
    "decision": (decision, "actions"),
}


@pytest.mark.parametrize("name", VALUES)
def test_a_value_is_immutable(name: str) -> None:
    build, field = VALUES[name]
    value = build()

    with pytest.raises(FrozenInstanceError):
        setattr(value, field, None)


@pytest.mark.parametrize("name", VALUES)
def test_values_built_from_equal_parts_are_equal(name: str) -> None:
    build, _ = VALUES[name]

    assert build() == build()


def test_values_built_from_different_parts_differ() -> None:
    other = Hold(ticket=TEN, reason=HoldReason.ORPHAN, held_at=NOW, held_state_entered_at=NOW)

    assert hold() != other


def test_the_phases_of_a_decision_are_read_only_even_when_given_as_a_dict() -> None:
    phases = decision().phases

    assert isinstance(phases, MappingProxyType)
    with pytest.raises(TypeError):
        phases[Milestone("M4")] = MilestonePhase.DONE  # type: ignore[index]


def test_a_decision_with_no_action_and_no_milestone_is_empty() -> None:
    assert Decision(actions=(), phases={}) == Decision(actions=(), phases={})


def test_a_tracker_step_is_an_action_with_its_rule_and_reason() -> None:
    assert isinstance(step(), Action)
    assert (step().rule, step().reason) == ("tracker.reapply", "left over")


def test_an_attempt_id_is_the_session_then_a_and_the_number() -> None:
    assert attempt().id == "ALPHA-10-a1"


def test_the_id_of_the_third_attempt_of_a_publishing_session() -> None:
    publishing = PublishingAttempt(
        session=publish_session(ProjectId("alpha"), Milestone("M3")),
        attempt=Attempt(3),
        milestone=Milestone("M3"),
        state=AttemptState.RUNNING,
        requested_at=NOW,
        profile="work",
        image="agent-runner",
        argv=("claude",),
    )

    assert publishing.id == "alpha-m3-publish-a3"


def test_the_publishing_session_of_alpha_and_m3_is_alpha_m3_publish() -> None:
    assert publish_session(ProjectId("alpha"), Milestone("M3")) == SessionId("alpha-m3-publish")


def test_an_attempt_record_has_the_defaults_of_the_data_model() -> None:
    record = TicketAttempt(
        session=SessionId("ALPHA-10"),
        attempt=Attempt(1),
        ticket=TEN,
        milestone=Milestone("M3"),
        situation=Situation.START_TICKET,
        state=AttemptState.REQUESTED,
        requested_at=NOW,
        profile="work",
        image="agent-runner",
        argv=("claude",),
    )

    assert (
        record.outcome_reason,
        record.request_state_entered_at,
        record.moved_state_entered_at,
        record.pending_tracker_actions,
        record.counts_against_budget,
        record.started_at,
        record.ended_at,
        record.exit_code,
        record.container_id,
        record.sidecar_id,
        record.output,
    ) == (None, None, None, (), True, None, None, None, None, None, None)


def test_the_situations_are_the_four_of_the_profiles() -> None:
    assert tuple(situation.value for situation in Situation) == SITUATIONS


@pytest.mark.parametrize(
    ("state", "terminal"),
    [
        (AttemptState.REQUESTED, False),
        (AttemptState.PREPARING, False),
        (AttemptState.STARTING, False),
        (AttemptState.RUNNING, False),
        (AttemptState.COLLECTING, False),
        (AttemptState.DELIVERED, True),
        (AttemptState.HANDED_TO_HUMAN, True),
        (AttemptState.AGENT_STOPPED, True),
        (AttemptState.FAILED, True),
        (AttemptState.TIMED_OUT, True),
        (AttemptState.USAGE_LIMITED, True),
        (AttemptState.CANCELLED, True),
    ],
    ids=lambda value: str(getattr(value, "value", value)),
)
def test_only_an_outcome_is_a_terminal_attempt_state(state: AttemptState, terminal: bool) -> None:
    assert state.is_terminal is terminal


def test_the_attempt_states_are_those_of_the_state_machine() -> None:
    assert [state.value for state in AttemptState] == [
        "requested",
        "preparing",
        "starting",
        "running",
        "collecting",
        "delivered",
        "handed_to_human",
        "agent_stopped",
        "failed",
        "timed_out",
        "usage_limited",
        "cancelled",
    ]


def test_the_hold_reasons_and_pause_causes_are_those_of_the_data_model() -> None:
    assert [reason.value for reason in HoldReason] == [
        "budget_exhausted",
        "timed_out",
        "cancelled",
        "orphan",
        "publish_failed",
        "action_refused",
    ]
    assert [cause.value for cause in PauseCause] == ["manual", "usage_limit"]


def test_the_pull_request_states_are_none_open_and_merged() -> None:
    assert [state.value for state in PullRequestState] == ["none", "open", "merged"]


def test_the_phases_are_those_of_the_phase_table() -> None:
    assert [phase.value for phase in MilestonePhase] == [
        "done",
        "merged",
        "addressing_review",
        "in_review",
        "publishing",
        "ready_to_publish",
        "implementing",
        "awaiting_human",
        "planned",
    ]


def test_preconditions_are_satisfied_when_none_fails() -> None:
    assert (
        Preconditions(failures=()).satisfied,
        Preconditions(failures=("docker",)).satisfied,
    ) == (
        True,
        False,
    )


def test_the_holds_of_a_snapshot_are_read_only_even_when_given_as_a_dict() -> None:
    held = Hold(ticket=TEN, reason=HoldReason.TIMED_OUT, held_at=NOW, held_state_entered_at=NOW)
    snapshot = dataclasses.replace(given().build(), holds={TEN: held})

    assert isinstance(snapshot.holds, MappingProxyType)
    with pytest.raises(TypeError):
        snapshot.holds[TicketKey("ALPHA-11")] = held  # type: ignore[index]


def test_the_releases_of_a_snapshot_are_read_only_even_when_given_as_a_dict() -> None:
    snapshot = dataclasses.replace(given().build(), releases={TEN: NOW})

    assert isinstance(snapshot.releases, MappingProxyType)
    with pytest.raises(TypeError):
        snapshot.releases[TicketKey("ALPHA-11")] = NOW  # type: ignore[index]


def test_a_snapshot_has_no_release_unless_given_one() -> None:
    assert dict(given().build().releases) == {}


def test_a_pause_has_no_reason_unless_one_is_given() -> None:
    assert pause().reason is None
    assert Pause(cause=PauseCause.MANUAL, since=NOW, reason="deploy window").reason == (
        "deploy window"
    )
