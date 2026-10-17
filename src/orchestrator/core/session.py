"""How a session attempt ended, from what the orchestrator knows of it."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from orchestrator.core.attempt_outcome import (
    AgentStopped,
    Cancelled,
    Delivered,
    Failed,
    HandedToHuman,
    LinkedPullRequest,
    Outcome,
    TimedOut,
    UsageLimited,
)
from orchestrator.core.attempts import AttemptState, Situation
from orchestrator.core.decision import StartSession
from orchestrator.core.outcome_line import (
    Blocked,
    DoneForTicket,
    DoneWithPullRequests,
    parse_outcome_line,
)
from orchestrator.core.output import ParsedOutput
from orchestrator.core.snapshot import (
    Preconditions,
    PullRequest,
    PullRequestState,
)
from orchestrator.core.tracker_actions import MoveTicket, PostComment, TrackerAction
from orchestrator.core.values import Milestone, TicketKey
from orchestrator.core.workflow import TransitionKey, WorkflowState

ADDRESSED = "Changes addressed — see the pull request replies"


def compute_outcome(
    *,
    situation: Situation,
    ticket: TicketKey | None,
    exit_code: int | None,
    output: ParsedOutput | None,
    pull_requests: Sequence[PullRequest] = (),
    cancelled: bool = False,
    timed_out: bool = False,
    start_failed: bool = False,
) -> Outcome:
    """The outcome of a finished attempt; the first matching rule wins.

    `ticket` is the session's own ticket, None for a publishing session. `pull_requests`
    are the milestone's, one per required repository. `start_failed` covers a preparation
    or start failure; no exit code means the same.
    """
    if cancelled:
        return Cancelled()
    if timed_out:
        return TimedOut()
    if output is not None and output.usage_limit is not None:
        return UsageLimited(output.usage_limit)
    if start_failed or exit_code != 0:
        return Failed()
    if output is None or output.final_message is None:
        return AgentStopped()

    message = output.final_message
    line = parse_outcome_line(message)
    if situation is Situation.PUBLISH_MILESTONE:
        linked = _linked_if_all_open(pull_requests)
        if isinstance(line, DoneWithPullRequests) and linked:
            return Delivered(output, linked)
    elif isinstance(line, DoneForTicket) and line.key == ticket:
        return Delivered(output)
    elif isinstance(line, Blocked):
        return HandedToHuman(message)
    return AgentStopped()


def reached_timeout(started_at: datetime, timeout: timedelta, now: datetime) -> bool:
    return started_at + timeout <= now


def _linked_if_all_open(pull_requests: Sequence[PullRequest]) -> tuple[LinkedPullRequest, ...]:
    """The pull requests with their links, or none unless every one is open and has a link."""
    linked = tuple(
        LinkedPullRequest(pull_request.repository, pull_request.url)
        for pull_request in pull_requests
        if pull_request.state is PullRequestState.OPEN and pull_request.url is not None
    )
    return linked if len(linked) == len(pull_requests) else ()


def actions_after(
    situation: Situation, ticket: TicketKey, outcome: AttemptState
) -> tuple[TrackerAction, ...]:
    """The tracker actions a ticket session's outcome owes, in the order they are made."""
    if outcome is AttemptState.HANDED_TO_HUMAN:
        return (MoveTicket(ticket=ticket, transition=TransitionKey.BLOCK),)
    if outcome is not AttemptState.DELIVERED:
        return ()
    submit = MoveTicket(ticket=ticket, transition=TransitionKey.SUBMIT)
    if situation is Situation.ADDRESS_REVIEW:
        return (submit, PostComment(issue=ticket, text=ADDRESSED))
    return (submit,)


def publication_links(milestone: Milestone, pull_requests: Sequence[LinkedPullRequest]) -> str:
    """The fixed text and the links of the milestone's pull requests, by repository name."""
    lines = [f"Pull requests of {milestone}:"]
    for pull_request in sorted(pull_requests, key=lambda p: p.repository):
        lines.append(f"- {pull_request.repository}: {pull_request.url}")
    return "\n".join(lines)


@dataclass(frozen=True, kw_only=True)
class Moved:
    """The move was made: the entry time of the state it created."""

    entered_at: datetime


@dataclass(frozen=True)
class Posted:
    """The comment was posted."""


@dataclass(frozen=True)
class Refused:
    """The tracker refused the call."""


@dataclass(frozen=True, kw_only=True)
class ResultLost:
    """The call gave no answer; the ticket was read again: its state and its current entry."""

    state: WorkflowState
    entered_at: datetime


type ActionResult = Moved | Posted | Refused | ResultLost


@dataclass(frozen=True)
class MaintenanceStep:
    name: str
    output_file: str


@dataclass(frozen=True, kw_only=True)
class Preparation:
    """Where a `preparing` attempt stands: `next` is what to run while it is still preparing.

    `output_files` names the file of each step run so far, the failed one included.
    """

    state: AttemptState
    reason: str
    next: TrackerAction | MaintenanceStep | None = None
    moved_state_entered_at: datetime | None = None
    output_files: tuple[str, ...] = ()


def maintenance_steps(start: StartSession) -> tuple[MaintenanceStep, ...]:
    return tuple(MaintenanceStep(name, f"{name}.log") for name in start.prepare)


def prepare(
    start: StartSession,
    preconditions: Preconditions,
    action_results: Sequence[ActionResult],
    exit_codes: Sequence[int],
) -> Preparation:
    """The state of the attempt after the results so far: the tracker actions run first, then
    the maintenance steps in order, each only when everything before it succeeded.

    A refused move, or a lost one on a ticket not being worked, fails the attempt; a refused or
    lost comment does not. `exit_codes` are those of the steps run, in order. Results beyond
    the plan, and codes after the first failing step, are ignored.
    """
    if not preconditions.satisfied:
        failed = ", ".join(preconditions.failures)
        return _failed(f"precondition failed: {failed}")
    entered_at: datetime | None = None
    for index, result in enumerate(action_results[: len(start.tracker_actions)]):
        action = start.tracker_actions[index]
        if isinstance(action, MoveTicket):
            entered_at = _entry_of_move(result)
            if entered_at is None:
                return _failed(f"the transition {action.transition} of {action.ticket} was refused")
    if len(action_results) < len(start.tracker_actions):
        return Preparation(
            state=AttemptState.PREPARING,
            reason="preparing",
            next=start.tracker_actions[len(action_results)],
            moved_state_entered_at=entered_at,
        )
    steps = maintenance_steps(start)
    ran: list[str] = []
    for index, code in enumerate(exit_codes[: len(steps)]):
        step = steps[index]
        ran.append(step.output_file)
        if code != 0:
            return _failed(
                f"the maintenance step {step.name} exited with code {code}",
                entered_at,
                tuple(ran),
            )
    if len(exit_codes) < len(steps):
        return Preparation(
            state=AttemptState.PREPARING,
            reason="preparing",
            next=steps[len(exit_codes)],
            moved_state_entered_at=entered_at,
            output_files=tuple(ran),
        )
    return Preparation(
        state=AttemptState.STARTING,
        reason="preparation succeeded",
        moved_state_entered_at=entered_at,
        output_files=tuple(ran),
    )


def _entry_of_move(result: ActionResult) -> datetime | None:
    if isinstance(result, Moved):
        return result.entered_at
    if isinstance(result, ResultLost) and result.state is WorkflowState.BEING_WORKED:
        return result.entered_at
    return None


def _failed(
    cause: str, entered_at: datetime | None = None, output_files: tuple[str, ...] = ()
) -> Preparation:
    return Preparation(
        state=AttemptState.FAILED,
        reason=f"preparation failed: {cause}",
        moved_state_entered_at=entered_at,
        output_files=output_files,
    )
