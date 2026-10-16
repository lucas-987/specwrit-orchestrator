"""How a session attempt ended, from what the orchestrator knows of it."""

from collections.abc import Sequence
from datetime import datetime, timedelta

from orchestrator.core.attempts import AttemptState, Situation
from orchestrator.core.outcome_line import (
    Blocked,
    DoneForTicket,
    DoneWithPullRequests,
    parse_outcome_line,
)
from orchestrator.core.output import ParsedOutput
from orchestrator.core.snapshot import MilestoneSnapshot, PullRequest, PullRequestState
from orchestrator.core.tracker_actions import MoveTicket, PostComment, TrackerAction
from orchestrator.core.values import TicketKey
from orchestrator.core.workflow import TransitionKey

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
) -> AttemptState:
    """The outcome of a finished attempt; the first matching rule wins.

    `ticket` is the session's own ticket, None for a publishing session. `pull_requests`
    are the milestone's, one per required repository. `start_failed` covers a preparation
    or start failure; no exit code means the same.
    """
    if cancelled:
        return AttemptState.CANCELLED
    if timed_out:
        return AttemptState.TIMED_OUT
    if output is not None and output.usage_limit is not None:
        return AttemptState.USAGE_LIMITED
    if start_failed or exit_code != 0:
        return AttemptState.FAILED
    if output is None or output.final_message is None:
        return AttemptState.AGENT_STOPPED

    line = parse_outcome_line(output.final_message)
    if situation is Situation.PUBLISH_MILESTONE:
        if isinstance(line, DoneWithPullRequests) and _all_open(pull_requests):
            return AttemptState.DELIVERED
    elif isinstance(line, DoneForTicket) and line.key == ticket:
        return AttemptState.DELIVERED
    elif isinstance(line, Blocked):
        return AttemptState.HANDED_TO_HUMAN
    return AttemptState.AGENT_STOPPED


def reached_timeout(started_at: datetime, timeout: timedelta, now: datetime) -> bool:
    return started_at + timeout <= now


def _all_open(pull_requests: Sequence[PullRequest]) -> bool:
    return bool(pull_requests) and all(
        pull_request.state is PullRequestState.OPEN for pull_request in pull_requests
    )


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


def publication_links(milestone: MilestoneSnapshot) -> str:
    """The fixed text and the links of the milestone's pull requests, by repository name."""
    lines = [f"Pull requests of {milestone.key}:"]
    for pull_request in sorted(milestone.pull_requests, key=lambda p: p.repository):
        assert pull_request.url is not None  # a published milestone has every pull request open
        lines.append(f"- {pull_request.repository}: {pull_request.url}")
    return "\n".join(lines)
