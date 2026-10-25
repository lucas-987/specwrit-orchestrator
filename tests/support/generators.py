"""Hypothesis strategies of snapshots and project configurations for the property tests.

A strategy draws one seed and builds the whole scenario from a generator seeded with it:
hundreds of small draws per scenario would make the property tests slow.

A scenario is a snapshot and a configuration. The snapshot holds one to three milestones of
up to twelve tickets, with dependencies drawn among all the tickets (cycles and links across
milestones included), every workflow state (an unknown status included), pull requests per
repository, attempts in every state with and without pending tracker actions, holds, a pause,
the kill switch and failing preconditions.

Every milestone starts with at most one active session: the orchestrator never creates a
second one, so a snapshot with two is not a state the rules have to repair. A human may still
leave several tickets of a milestone `being_worked`.
"""

from dataclasses import replace
from datetime import timedelta
from random import Random
from typing import NamedTuple

from hypothesis import strategies as st

from orchestrator.core.model.attempts import AttemptState, Situation, StopCause
from orchestrator.core.model.project_config import ProjectConfig, SituationConfig
from orchestrator.core.model.snapshot import HoldReason, PullRequestState, Snapshot
from orchestrator.core.model.tracker_actions import (
    CommentKind,
    MoveTicket,
    PostComment,
    TrackerAction,
)
from orchestrator.core.model.values import TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from support.configs import a_project_config
from support.snapshots import ENTERED, NOW, SnapshotBuilder, given

MAX_TICKETS = 12

_EARLIER = ENTERED - timedelta(days=1)
_ENTRIES = (ENTERED, ENTERED, _EARLIER, NOW - timedelta(minutes=5))
_ABSENT_TICKET = "ALPHA-999"
_ALL_STATES = tuple(WorkflowState)
_DELIVERED_STATES = (WorkflowState.AWAITING_REVIEW, WorkflowState.FINISHED)
_TERMINAL_STATES = tuple(state for state in AttemptState if state.is_terminal)
_TICKET_SESSION_INTERRUPTIONS = (
    AttemptState.AGENT_STOPPED,
    AttemptState.FAILED,
    AttemptState.USAGE_LIMITED,
)
_TICKET_SITUATIONS = (
    Situation.START_TICKET,
    Situation.RESUME_TICKET,
    Situation.ADDRESS_REVIEW,
)
_PENDING_TRANSITIONS = (
    TransitionKey.START,
    TransitionKey.RESUME,
    TransitionKey.SUBMIT,
    TransitionKey.BLOCK,
)
_COMMENTS = (
    (CommentKind.PICKED_UP, "Picked up"),
    (CommentKind.RESUMED, "Resumed"),
    (CommentKind.ADDRESSING_REVIEW, "Addressing review"),
)
_PLACEHOLDERS = ("{project}", "{milestone}", "{milestone_lower}", "{session}", "{attempt}")
_LITERALS = ("--model", "opus", "-p", "run", "x y")


class Scenario(NamedTuple):
    snapshot: Snapshot
    config: ProjectConfig


def _chance(rng: Random, one_in: int) -> bool:
    return rng.randrange(one_in) == 0


def _argv_template(rng: Random, situation: Situation) -> tuple[str, ...]:
    pool = [*_LITERALS, *_PLACEHOLDERS, "run-{project}-{milestone_lower}"]
    if situation is not Situation.PUBLISH_MILESTONE:
        pool += ["{ticket}", "--for={ticket}"]
    return tuple(rng.choice(pool) for _ in range(rng.randint(0, 5)))


def _config(rng: Random) -> ProjectConfig:
    situations = {
        situation: SituationConfig(
            profile=rng.choice(("work", "review")),
            argv=_argv_template(rng, situation),
            prepare=rng.choice(((), ("sync",), ("sync", "lint"))),
            timeout=rng.choice((timedelta(minutes=30), timedelta(hours=3))),
        )
        for situation in Situation
    }
    return a_project_config(
        max_concurrent=rng.randint(1, 3),
        auto_resume=rng.randint(0, 3),
        retry_backoff=rng.choice((timedelta(0), timedelta(minutes=10), timedelta(hours=1))),
        default_pause=rng.choice((timedelta(minutes=30), timedelta(hours=2))),
        repositories=rng.choice((("alpha",), ("alpha", "beta"))),
        situations=situations,
    )


def _in_state(builder: SnapshotBuilder, state: WorkflowState) -> SnapshotBuilder:
    if state is WorkflowState.UNKNOWN:
        return builder.in_status("Parked")
    return {
        WorkflowState.NOT_READY: builder.not_ready,
        WorkflowState.READY_TO_PICK: builder.ready,
        WorkflowState.BEING_WORKED: builder.being_worked,
        WorkflowState.NEEDS_HUMAN: builder.needs_human,
        WorkflowState.AWAITING_REVIEW: builder.awaiting_review,
        WorkflowState.CHANGES_TO_ADDRESS: builder.changes_to_address,
        WorkflowState.FINISHED: builder.finished,
    }[state]()


# What a milestone draws its ticket states from: a mix, one state, or only delivered ones, so
# that the rows needing uniform tickets (planned, done, merged) are reached.
_STATE_POOLS: tuple[tuple[WorkflowState, ...], ...] = (
    _ALL_STATES,
    _ALL_STATES,
    (WorkflowState.READY_TO_PICK, WorkflowState.NOT_READY),
    _DELIVERED_STATES,
    (WorkflowState.FINISHED,),
    (WorkflowState.NOT_READY,),
    (WorkflowState.READY_TO_PICK,),
    (WorkflowState.AWAITING_REVIEW,),
    (WorkflowState.CHANGES_TO_ADDRESS, WorkflowState.AWAITING_REVIEW),
    (WorkflowState.BEING_WORKED,),
    (WorkflowState.BEING_WORKED, WorkflowState.READY_TO_PICK, WorkflowState.NOT_READY),
    (WorkflowState.BEING_WORKED, WorkflowState.AWAITING_REVIEW),
    (WorkflowState.NEEDS_HUMAN,),
)


def _pull_request_states(rng: Random, calm: bool) -> tuple[PullRequestState, PullRequestState]:
    """One state per repository slot: all alike (twice as likely) or mixed; a calm scenario
    has either none yet or all open: a milestone being implemented, or in review."""
    if calm:
        both = rng.choice((PullRequestState.NONE, PullRequestState.OPEN))
        return (both, both)
    states = tuple(PullRequestState)
    uniform = rng.choice(states)
    mixed = (rng.choice(states), rng.choice(states))
    return rng.choice(((uniform, uniform), (uniform, uniform), mixed))


def _owed(rng: Random, keys: tuple[str, ...], calm: bool) -> tuple[TrackerAction, ...]:
    issues = (*keys, _ABSENT_TICKET)
    actions: list[TrackerAction] = []
    for _ in range(0 if calm and not _chance(rng, 4) else rng.randint(0, 3)):
        issue = TicketKey(rng.choice(issues))
        if rng.randrange(2) == 0:
            actions.append(
                MoveTicket(
                    ticket=issue,
                    transition=rng.choice(_PENDING_TRANSITIONS),
                    refusals=rng.choice((0, 0, 1, 2, 3, 4)),
                )
            )
        else:
            kind, text = rng.choice(_COMMENTS)
            actions.append(
                PostComment(
                    issue=issue,
                    kind=kind,
                    text=text,
                    refusals=rng.choice((0, 0, 1, 2, 3, 4)),
                    last_refusal=rng.choice((None, 403, 404)),
                )
            )
    return tuple(actions)


def _describe_attempt(
    rng: Random,
    builder: SnapshotBuilder,
    state: AttemptState,
    ticket: str | None,
    keys: tuple[str, ...],
    calm: bool,
) -> SnapshotBuilder:
    if state is AttemptState.RUNNING:
        builder = builder.running_for(
            rng.choice((timedelta(minutes=1), timedelta(hours=1), timedelta(hours=4)))
        )
    elif state is AttemptState.COLLECTING:
        builder = builder.collecting()
        if _chance(rng, 2):
            builder = builder.ran_for(timedelta(hours=1))
    elif state.is_terminal:
        builder = builder.ended(state).ended_ago(
            rng.choice((timedelta(0), timedelta(minutes=5), timedelta(hours=2)))
        )
    exit_code = rng.choice((None, 0, 0, 1))
    if exit_code is not None:
        builder = builder.exit_code(exit_code)
    pool = ["BLOCKED: need a decision", "STOPPED: no way", "nonsense", None]
    pool += [f"DONE: {ticket} In Review"] if ticket else ["DONE: 2 pull requests"]
    message = rng.choice(pool)
    if message is not None:
        builder = builder.final_message(message)
    if _chance(rng, 5):
        builder = builder.usage_limit(
            rng.choice((None, NOW - timedelta(minutes=1), NOW + timedelta(hours=1)))
        )
    stop = rng.choice((None, None, None, *StopCause))
    if stop is not None:
        builder = builder.stopped_by(stop)
    builder = builder.owing(*_owed(rng, keys, calm))
    if _chance(rng, 4):
        builder = builder.not_counting_against_the_budget()
    return builder


def _with_dependencies(
    rng: Random, builder: SnapshotBuilder, keys: tuple[str, ...]
) -> SnapshotBuilder:
    """Most scenarios have none or only backward ones: random links among dozens of tickets
    nearly always close a cycle, which would degrade every milestone and hide the rest."""
    mode = rng.choice(("none", "backward", "backward", "any"))
    if mode == "none":
        return builder
    for index, key in enumerate(keys):
        candidates = keys[:index] if mode == "backward" else keys
        if candidates:
            blockers = set(rng.choices(candidates, k=rng.randint(0, 2)))
            builder = builder.ticket(key).depends_on(*sorted(blockers)) if blockers else builder
    return builder


def _with_attempts(
    rng: Random,
    builder: SnapshotBuilder,
    tickets_of: dict[str, list[str]],
    keys: tuple[str, ...],
    calm: bool,
    states: dict[str, WorkflowState],
) -> SnapshotBuilder:
    for milestone, owned in tickets_of.items():
        active_left = not calm or _chance(rng, 3)
        sessions: list[str | None] = [key for key in owned if _chance(rng, 2)]
        sessions += [None] * rng.randint(0, 1)
        for key in sessions:
            count = rng.randint(1, 3)
            for position in range(count):
                last = position == count - 1
                state = rng.choice((*AttemptState,) if last and active_left else _TERMINAL_STATES)
                if last and calm and states.get(key or "") is WorkflowState.BEING_WORKED:
                    # A session that ended without delivering: the ticket can be resumed.
                    state = rng.choice((*_TICKET_SESSION_INTERRUPTIONS, state))
                if not state.is_terminal:
                    active_left = False
                if key is None:
                    builder = builder.milestone(milestone).publish_attempt()
                else:
                    builder = builder.attempt_of(key).in_situation(rng.choice(_TICKET_SITUATIONS))
                    # Left alone, the attempt was requested in the ticket's current state
                    # entry, the case of a resumption.
                    if _chance(rng, 3):
                        builder = builder.requested_in_state_entered_at(rng.choice(_ENTRIES))
                    if _chance(rng, 2):
                        builder = builder.moved_to_state_entered_at(rng.choice(_ENTRIES))
                builder = _describe_attempt(rng, builder, state, key, keys, calm)
    return builder


def _with_project_overlays(rng: Random, builder: SnapshotBuilder) -> SnapshotBuilder:
    kind = rng.choice(("none", "none", "manual", "past", "future"))
    if kind == "manual":
        builder = builder.paused()
    elif kind == "past":
        builder = builder.paused_until(NOW - timedelta(minutes=1))
    elif kind == "future":
        builder = builder.paused_until(NOW + timedelta(hours=1))
    if _chance(rng, 6):
        builder = builder.kill_switch()
    for name in ("git", "tracker"):
        if _chance(rng, 6):
            builder = builder.failing_precondition(name)
    return builder


def _with_early_states(rng: Random, snapshot: Snapshot) -> Snapshot:
    """Some requested attempts are `preparing` or `starting`, which the builder cannot say."""
    attempts = tuple(
        replace(attempt, state=rng.choice((AttemptState.PREPARING, AttemptState.STARTING)))
        if attempt.state is AttemptState.REQUESTED and _chance(rng, 2)
        else attempt
        for attempt in snapshot.attempts
    )
    return replace(snapshot, attempts=attempts)


def _scenario(rng: Random) -> Scenario:
    config = _config(rng)
    calm = _chance(rng, 2)
    builder = given(repositories=config.repositories)
    tickets_of: dict[str, list[str]] = {}
    counter = 0
    states: dict[str, WorkflowState] = {}
    for number in rng.sample(range(1, 5), k=rng.randint(1, 3)):
        milestone = f"M{number}"
        builder = builder.milestone(milestone)
        pool = rng.choice(_STATE_POOLS)
        tickets_of[milestone] = []
        for _ in range(rng.randint(0, MAX_TICKETS)):
            counter += 1
            key = f"ALPHA-{counter}"
            tickets_of[milestone].append(key)
            states[key] = rng.choice(pool)
            builder = _in_state(builder.ticket(key), states[key])
            builder = builder.entered(rng.choice(_ENTRIES))
        for repository, state in zip(
            config.repositories, _pull_request_states(rng, calm), strict=False
        ):
            builder = builder.pull_request(repository, state)
        if _chance(rng, 8):
            builder = builder.milestone_held(rng.choice(tuple(HoldReason)))
    keys = tuple(key for owned in tickets_of.values() for key in owned)
    builder = _with_dependencies(rng, builder, keys)
    builder = _with_attempts(rng, builder, tickets_of, keys, calm, states)
    for key in keys:
        if _chance(rng, 25 if calm else 7):
            builder = builder.ticket(key).held(
                rng.choice(tuple(HoldReason)), rng.choice((None, None, _EARLIER))
            )
        if _chance(rng, 12):
            builder = builder.container(key)
    if not calm:
        builder = _with_project_overlays(rng, builder)
    return Scenario(_with_early_states(rng, builder.build()), config)


def scenarios() -> st.SearchStrategy[Scenario]:
    return st.integers(0, 2**63).map(lambda seed: _scenario(Random(seed)))
