"""The invariants of the state machines, checked on `decide` over generated scenarios.

Each property restates its invariant from the specification, not from the code: the
oracles below read the snapshot and the decision only.
"""

from collections import Counter
from datetime import timedelta

from hypothesis import HealthCheck, given, settings

from orchestrator.core.model.attempts import AttemptRecord, AttemptState, Situation
from orchestrator.core.model.decision import (
    Action,
    Decision,
    DropPending,
    HoldTicket,
    MilestonePhase,
    PauseProject,
    ReapplyStep,
    RecordOutcome,
    ReleaseHold,
    StartSession,
    StopSession,
    TrackerStep,
)
from orchestrator.core.model.snapshot import HoldReason, PullRequestState, Snapshot, Ticket
from orchestrator.core.model.tracker_actions import MoveTicket, PostComment
from orchestrator.core.model.values import Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import MOVES, TransitionKey, WorkflowState
from orchestrator.core.rules.decide import decide
from support.generators import Scenario, scenarios

# Fixed seeds keep the run reproducible; the example count is what the milestone asks for.
EXAMPLES = 500
PROPERTY = settings(
    max_examples=EXAMPLES,
    derandomize=True,
    deadline=None,
    database=None,
    suppress_health_check=list(HealthCheck),
)

_DELIVERED_STATES = (WorkflowState.AWAITING_REVIEW, WorkflowState.FINISHED)
_TICKET_SESSION_INTERRUPTIONS = (
    AttemptState.AGENT_STOPPED,
    AttemptState.FAILED,
    AttemptState.USAGE_LIMITED,
)
_REVIEW_SESSION_INTERRUPTIONS = (AttemptState.AGENT_STOPPED, AttemptState.FAILED)


def _tickets(snapshot: Snapshot) -> dict[TicketKey, tuple[Milestone, Ticket]]:
    return {
        ticket.key: (milestone.key, ticket)
        for milestone in snapshot.milestones
        for ticket in milestone.tickets
    }


def _starts(decision: Decision) -> list[StartSession]:
    return [action for action in decision.actions if isinstance(action, StartSession)]


def _active(snapshot: Snapshot) -> list[AttemptRecord]:
    return [attempt for attempt in snapshot.attempts if not attempt.state.is_terminal]


def _held(snapshot: Snapshot, ticket: Ticket) -> bool:
    hold = snapshot.holds.get(ticket.key)
    return hold is not None and hold.held_state_entered_at == ticket.state_entered_at


def _latest(snapshot: Snapshot, session: SessionId) -> AttemptRecord | None:
    history = [attempt for attempt in snapshot.attempts if attempt.session == session]
    return max(history, key=lambda attempt: attempt.attempt.number, default=None)


def _stopped(snapshot: Snapshot, decision: Decision) -> bool:
    """The project starts nothing: paused (a pause past its reset time is over), killed, or
    degraded, or a session of this reconcile hit a usage limit."""
    pause = snapshot.pause
    paused = pause is not None and (pause.until is None or pause.until > snapshot.now)
    return (
        paused
        or snapshot.kill_switch
        or bool(snapshot.preconditions.failures)
        or any(isinstance(action, PauseProject) for action in decision.actions)
    )


@PROPERTY
@given(scenarios())
def test_a_milestone_never_has_two_active_sessions(scenario: Scenario) -> None:
    snapshot, config = scenario
    decision = decide(snapshot, config)
    active = Counter(attempt.milestone for attempt in _active(snapshot))
    started = Counter(start.milestone for start in _starts(decision))
    for milestone in snapshot.milestones:
        assert active[milestone.key] + started[milestone.key] <= 1


@PROPERTY
@given(scenarios())
def test_no_session_starts_for_a_ticket_that_may_not(scenario: Scenario) -> None:
    snapshot, config = scenario
    decision = decide(snapshot, config)
    tickets = _tickets(snapshot)
    for start in _starts(decision):
        if start.situation is Situation.PUBLISH_MILESTONE:
            assert start.ticket is None
            assert decision.phases[start.milestone] is MilestonePhase.READY_TO_PUBLISH
            continue
        assert start.ticket is not None
        milestone, ticket = tickets[start.ticket]
        assert milestone == start.milestone
        assert not _held(snapshot, ticket) or start.situation is Situation.ADDRESS_REVIEW
        match start.situation:
            case Situation.START_TICKET:
                assert _may_start(snapshot, config.max_concurrent, milestone, ticket)
            case Situation.RESUME_TICKET:
                assert _may_resume(snapshot, config.retry_backoff, config.auto_resume, ticket)
            case _:
                assert _may_address(snapshot, decision, config.retry_backoff, milestone, ticket)


def _may_start(snapshot: Snapshot, capacity: int, milestone: Milestone, ticket: Ticket) -> bool:
    """The eligibility table of the specification, rule by rule."""
    in_milestone = next(m for m in snapshot.milestones if m.key == milestone)
    sessions = {attempt.session for attempt in _active(snapshot)}
    return (
        ticket.state is WorkflowState.READY_TO_PICK
        and all(
            dependency.state in _DELIVERED_STATES
            for dependency in ticket.dependencies
            if dependency.milestone == milestone
        )
        and all(
            dependency.state is WorkflowState.FINISHED
            for dependency in ticket.dependencies
            if dependency.milestone != milestone
        )
        and not any(t.state is WorkflowState.BEING_WORKED for t in in_milestone.tickets)
        and not any(attempt.milestone == milestone for attempt in _active(snapshot))
        and not _held(snapshot, ticket)
        and len(sessions) < capacity
    )


def _may_resume(snapshot: Snapshot, backoff: timedelta, budget: int, ticket: Ticket) -> bool:
    last = _latest(snapshot, SessionId(str(ticket.key)))
    return (
        ticket.state is WorkflowState.BEING_WORKED
        and last is not None
        and last.situation in (Situation.START_TICKET, Situation.RESUME_TICKET)
        and last.state in _TICKET_SESSION_INTERRUPTIONS
        and last.ended_at is not None
        and last.ended_at + backoff <= snapshot.now
        and (last.state is AttemptState.USAGE_LIMITED or budget > 0)
    )


def _may_address(
    snapshot: Snapshot,
    decision: Decision,
    backoff: timedelta,
    milestone: Milestone,
    ticket: Ticket,
) -> bool:
    last = _latest(snapshot, SessionId(str(ticket.key)))
    again = (
        ticket.state is WorkflowState.BEING_WORKED
        and last is not None
        and last.situation is Situation.ADDRESS_REVIEW
        and last.state in _REVIEW_SESSION_INTERRUPTIONS
        and last.ended_at is not None
        and last.ended_at + backoff <= snapshot.now
    )
    return decision.phases[milestone] is MilestonePhase.ADDRESSING_REVIEW and (
        again or ticket.state is WorkflowState.CHANGES_TO_ADDRESS
    )


def _move(step: TrackerStep) -> MoveTicket:
    assert isinstance(step.action, MoveTicket)
    return step.action


def _finishes(decision: Decision) -> list[TrackerStep]:
    return [
        action
        for action in decision.actions
        if isinstance(action, TrackerStep)
        and not isinstance(action, ReapplyStep)
        and _move(action).transition is TransitionKey.FINISH
    ]


@PROPERTY
@given(scenarios())
def test_finish_needs_every_pull_request_merged(scenario: Scenario) -> None:
    snapshot, config = scenario
    decision = decide(snapshot, config)
    tickets = _tickets(snapshot)
    pull_requests = {m.key: m.pull_requests for m in snapshot.milestones}
    for step in _finishes(decision):
        required = pull_requests[tickets[_move(step).ticket][0]]
        assert required
        assert all(pr.state is PullRequestState.MERGED for pr in required)


@PROPERTY
@given(scenarios())
def test_every_argument_list_comes_from_a_profile(scenario: Scenario) -> None:
    snapshot, config = scenario
    for start in _starts(decide(snapshot, config)):
        settings_of = config.situations[start.situation]
        values = {
            "{project}": str(snapshot.project),
            "{milestone}": str(start.milestone),
            "{milestone_lower}": start.milestone.lower,
            "{session}": str(start.session),
            "{attempt}": str(start.attempt),
            "{ticket}": "" if start.ticket is None else str(start.ticket),
        }
        expected = []
        for element in settings_of.argv:
            for placeholder, text in values.items():
                element = element.replace(placeholder, text)
            expected.append(element)
        assert start.argv == tuple(expected)
        assert start.profile == settings_of.profile
        assert start.prepare == settings_of.prepare
        assert start.timeout == settings_of.timeout


@PROPERTY
@given(scenarios())
def test_decide_is_deterministic(scenario: Scenario) -> None:
    snapshot, config = scenario
    assert decide(snapshot, config) == decide(snapshot, config)


@PROPERTY
@given(scenarios())
def test_a_stopped_project_starts_nothing(scenario: Scenario) -> None:
    snapshot, config = scenario
    decision = decide(snapshot, config)
    if _stopped(snapshot, decision):
        assert _starts(decision) == []


@PROPERTY
@given(scenarios())
def test_every_transition_comes_from_its_rule(scenario: Scenario) -> None:
    snapshot, config = scenario
    decision = decide(snapshot, config)
    tickets = _tickets(snapshot)
    attempts = {(a.session, a.attempt.number): a for a in snapshot.attempts}
    for action in decision.actions:
        match action:
            case StartSession():
                _check_start_moves(action, tickets)
            case ReapplyStep():
                owed = attempts[(action.session, action.attempt.number)].pending_tracker_actions
                assert action.action in owed
            case RecordOutcome():
                _check_recorded_moves(action, attempts)
            case TrackerStep():
                milestone, ticket = tickets[_move(action).ticket]
                assert _move(action).transition is TransitionKey.FINISH
                assert decision.phases[milestone] is MilestonePhase.MERGED
                assert ticket.state is WorkflowState.AWAITING_REVIEW
            case _:
                pass


def _check_start_moves(
    start: StartSession, tickets: dict[TicketKey, tuple[Milestone, Ticket]]
) -> None:
    moves = [a for a in start.tracker_actions if isinstance(a, MoveTicket)]
    if start.situation is Situation.START_TICKET:
        wanted = [TransitionKey.START]
    elif start.situation is Situation.ADDRESS_REVIEW:
        # Only a review session from `changes_to_address` moves the ticket; one run again does not.
        assert start.ticket is not None
        waiting = tickets[start.ticket][1].state is WorkflowState.CHANGES_TO_ADDRESS
        wanted = [TransitionKey.RESUME] if waiting else []
    else:
        wanted = []
    assert [move.transition for move in moves] == wanted
    assert all(move.ticket == start.ticket for move in moves)


def _check_recorded_moves(
    record: RecordOutcome, attempts: dict[tuple[SessionId, int], AttemptRecord]
) -> None:
    attempt = attempts[(record.session, record.attempt.number)]
    assert attempt.state is AttemptState.COLLECTING
    moves = [a for a in record.tracker_actions if isinstance(a, MoveTicket)]
    expected = {
        AttemptState.DELIVERED: [TransitionKey.SUBMIT],
        AttemptState.HANDED_TO_HUMAN: [TransitionKey.BLOCK],
    }.get(record.outcome, [])
    if record.ticket is None:
        expected = []
    assert [move.transition for move in moves] == expected


def _milestone_of(
    action: Action,
    snapshot: Snapshot,
    tickets: dict[TicketKey, tuple[Milestone, Ticket]],
) -> Milestone | None:
    """The milestone an action belongs to; None for the actions of no single milestone."""
    attempts = {(a.session, a.attempt.number): a.milestone for a in snapshot.attempts}
    issues = {m.issue: m.key for m in snapshot.milestones}
    match action:
        case StartSession():
            return action.milestone
        case StopSession() | RecordOutcome() | ReapplyStep() | DropPending():
            return attempts[(action.session, action.attempt.number)]
        case HoldTicket() | ReleaseHold():
            return issues[action.ticket] if action.ticket in issues else tickets[action.ticket][0]
        case TrackerStep():
            return tickets[_move(action).ticket][0]
        case _:
            return None


@PROPERTY
@given(scenarios())
def test_pending_tracker_actions_come_first(scenario: Scenario) -> None:
    snapshot, config = scenario
    decision = decide(snapshot, config)
    tickets = _tickets(snapshot)
    other_seen: set[Milestone] = set()
    other_seen_anywhere = False
    for action in decision.actions:
        milestone = _milestone_of(action, snapshot, tickets)
        if isinstance(action, ReapplyStep | DropPending):
            assert milestone not in other_seen
            assert not other_seen_anywhere
        else:
            other_seen_anywhere = True
            if milestone is not None:
                other_seen.add(milestone)


@PROPERTY
@given(scenarios())
def test_a_pending_transition_is_made_only_from_its_source_state(scenario: Scenario) -> None:
    snapshot, config = scenario
    tickets = _tickets(snapshot)
    sources = {move.name: move.source for move in MOVES}
    for action in decide(snapshot, config).actions:
        if isinstance(action, ReapplyStep) and isinstance(action.action, MoveTicket):
            assert tickets[action.action.ticket][1].state is sources[action.action.transition]


@PROPERTY
@given(scenarios())
def test_the_decision_lists_one_phase_per_milestone(scenario: Scenario) -> None:
    snapshot, config = scenario
    decision = decide(snapshot, config)
    assert set(decision.phases) == {milestone.key for milestone in snapshot.milestones}
    assert len(decision.phases) == len(snapshot.milestones)
    assert all(isinstance(phase, MilestonePhase) for phase in decision.phases.values())


@PROPERTY
@given(scenarios())
def test_a_ticket_is_held_for_refusals_only_by_a_move_made_again_and_refused_enough(
    scenario: Scenario,
) -> None:
    snapshot, config = scenario
    decision = decide(snapshot, config)
    limit = config.move_refusals_before_hold
    refused_enough = {
        action.action.ticket
        for action in decision.actions
        if isinstance(action, ReapplyStep)
        and isinstance(action.action, MoveTicket)
        and action.action.refusals >= limit
    }
    held = [
        action.ticket
        for action in decision.actions
        if isinstance(action, HoldTicket) and action.hold is HoldReason.ACTION_REFUSED
    ]
    assert set(held) <= refused_enough
    assert len(held) == len(set(held))


@PROPERTY
@given(scenarios())
def test_a_pending_comment_is_dropped_only_when_refused_enough_and_made_again_only_when_not(
    scenario: Scenario,
) -> None:
    snapshot, config = scenario
    decision = decide(snapshot, config)
    limit = config.comment_refusals_before_drop
    owed = [
        (attempt.session, attempt.attempt, action)
        for attempt in snapshot.attempts
        for action in attempt.pending_tracker_actions
        if isinstance(action, PostComment)
    ]
    made = [
        (a.session, a.attempt, a.action)
        for a in decision.actions
        if isinstance(a, ReapplyStep) and isinstance(a.action, PostComment)
    ]
    dropped = [
        (a.session, a.attempt, comment)
        for a in decision.actions
        if isinstance(a, DropPending) and a.rule == "tracker.comment_refused"
        for comment in a.dropped
    ]
    # A comment behind a move that is overtaken or of an unknown ticket is not looked at: the
    # direction "every owed comment is dropped or made again" holds for the records that owe
    # comments only.
    comments_only = [
        (attempt.session, attempt.attempt, action)
        for attempt in snapshot.attempts
        if all(isinstance(action, PostComment) for action in attempt.pending_tracker_actions)
        for action in attempt.pending_tracker_actions
    ]
    assert all(entry in owed and entry[2].refusals >= limit for entry in dropped)
    assert all(entry in owed and entry[2].refusals < limit for entry in made)
    assert [e for e in comments_only if e not in made and e not in dropped] == []
