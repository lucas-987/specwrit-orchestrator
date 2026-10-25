"""How a session attempt ended, from what the orchestrator knows of it."""

from collections.abc import Sequence
from datetime import datetime, timedelta

from orchestrator.core.model.attempt_outcome import (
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
from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.output import ParsedOutput
from orchestrator.core.model.snapshot import (
    PullRequest,
    PullRequestState,
)
from orchestrator.core.model.tracker_actions import (
    CommentKind,
    MoveTicket,
    PostComment,
    TrackerAction,
)
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.session.outcome_line import (
    Blocked,
    DoneForTicket,
    DoneWithPullRequests,
    parse_outcome_line,
)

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
        return (submit, PostComment(issue=ticket, kind=CommentKind.REVIEW_REPLIES, text=ADDRESSED))
    return (submit,)


def publication_links(milestone: Milestone, pull_requests: Sequence[LinkedPullRequest]) -> str:
    """The fixed text and the links of the milestone's pull requests, by repository name."""
    lines = [f"Pull requests of {milestone}:"]
    for pull_request in sorted(pull_requests, key=lambda p: p.repository):
        lines.append(f"- {pull_request.repository}: {pull_request.url}")
    return "\n".join(lines)
