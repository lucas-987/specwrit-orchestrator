"""The sessions to start: a ticket, its resumption, a review session, the publication."""

from orchestrator.core.model.attempts import (
    AttemptState,
    Situation,
    TicketAttempt,
    TicketSituation,
    publish_session,
)
from orchestrator.core.model.decision import Action, Notify, Severity, StartSession
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import MilestoneSnapshot, Snapshot, Ticket
from orchestrator.core.model.tracker_actions import (
    CommentKind,
    MoveTicket,
    PostComment,
    TrackerAction,
)
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.rules.history import (
    attempt_count,
    created_entry,
    is_held,
    latest_attempt,
    released_after,
    resumptions,
    ticket_session,
)
from orchestrator.core.rules.milestone import MilestoneFacts
from orchestrator.core.session.profiles import Value, render

TICKET_SESSION_INTERRUPTIONS = frozenset(
    (AttemptState.AGENT_STOPPED, AttemptState.FAILED, AttemptState.USAGE_LIMITED)
)
REVIEW_SESSION_INTERRUPTIONS = frozenset((AttemptState.AGENT_STOPPED, AttemptState.FAILED))
_HELD_AT_ONCE = frozenset((AttemptState.TIMED_OUT, AttemptState.CANCELLED))
_TICKET_SESSIONS = frozenset((Situation.START_TICKET, Situation.RESUME_TICKET))
_REVIEW_SESSIONS = frozenset((Situation.ADDRESS_REVIEW,))


def resumable(
    snapshot: Snapshot, config: ProjectConfig, milestone: MilestoneSnapshot
) -> dict[TicketKey, AttemptState]:
    """The interrupted tickets that may run again, with the state their last attempt ended in."""
    return {
        ticket.key: last.state
        for ticket, last in _interrupted(
            snapshot, milestone, _TICKET_SESSIONS, TICKET_SESSION_INTERRUPTIONS, skip_held=True
        )
        if _may_run_again(snapshot, config, ticket, last)
    }


def start(
    snapshot: Snapshot, config: ProjectConfig, facts: MilestoneFacts, ticket: TicketKey
) -> list[Action]:
    milestone = facts.milestone.key
    actions: list[Action] = [
        _session(
            snapshot,
            config,
            milestone,
            ticket,
            Situation.START_TICKET,
            rule="ticket.start",
            reason=f"{ticket} is the first eligible ticket of {milestone}",
            tracker_actions=(
                MoveTicket(ticket=ticket, transition=TransitionKey.START),
                PostComment(issue=ticket, kind=CommentKind.PICKED_UP, text="Picked up"),
            ),
        )
    ]
    if not any(attempt.milestone == milestone for attempt in snapshot.attempts):
        actions.append(
            Notify(
                rule="milestone.started",
                reason=f"first session of {milestone}",
                event="milestone.started",
                severity=Severity.INFO,
                subject=f"{snapshot.project}:{milestone}",
                one_time=True,
            )
        )
    return actions


def resume(
    snapshot: Snapshot,
    config: ProjectConfig,
    facts: MilestoneFacts,
    ticket: TicketKey,
    after: AttemptState,
) -> StartSession:
    attempt = attempt_count(snapshot, ticket_session(ticket))
    return _session(
        snapshot,
        config,
        facts.milestone.key,
        ticket,
        Situation.RESUME_TICKET,
        rule="ticket.resume",
        reason=f"{ticket} can be resumed: attempt {attempt} ended and the backoff passed",
        tracker_actions=(PostComment(issue=ticket, kind=CommentKind.RESUMED, text="Resumed"),),
        counts_against_budget=after is not AttemptState.USAGE_LIMITED,
    )


def pick_review_session_to_start(
    snapshot: Snapshot,
    config: ProjectConfig,
    facts: MilestoneFacts,
    order: tuple[TicketKey, ...],
) -> StartSession | None:
    interrupted = {
        ticket.key: (ticket, last)
        for ticket, last in _interrupted(
            snapshot,
            facts.milestone,
            _REVIEW_SESSIONS,
            REVIEW_SESSION_INTERRUPTIONS,
            skip_held=False,
        )
    }
    # The first interrupted review session in order blocks every other one, held, in its
    # backoff or with its budget spent; it alone can be run again. A ticket left out of the
    # order has no place in it, and blocks nothing.
    head = next((key for key in order if key in interrupted), None)
    if head is None:
        return _next_review_session(snapshot, config, facts, order)
    ticket, last = interrupted[head]
    if is_held(snapshot, head, ticket.state_entered_at):
        return None
    if not _may_run_again(snapshot, config, ticket, last):
        return None
    return _address_again(snapshot, config, facts, head, last.attempt)


def publish(
    snapshot: Snapshot, config: ProjectConfig, milestone: MilestoneSnapshot
) -> StartSession:
    return _start_session(
        snapshot,
        config,
        session=publish_session(snapshot.project, milestone.key),
        milestone=milestone.key,
        ticket=None,
        situation=Situation.PUBLISH_MILESTONE,
        rule="milestone.publish",
        reason=f"every ticket of {milestone.key} is delivered and no pull request is open",
        tracker_actions=(),
    )


def publishing_held(snapshot: Snapshot, milestone: MilestoneSnapshot) -> bool:
    return milestone.issue in snapshot.holds


def _next_review_session(
    snapshot: Snapshot,
    config: ProjectConfig,
    facts: MilestoneFacts,
    order: tuple[TicketKey, ...],
) -> StartSession | None:
    waiting = {t.key for t in facts.known_tickets if t.state is WorkflowState.CHANGES_TO_ADDRESS}
    first = next((key for key in order if key in waiting), None)
    return None if first is None else _address_next(snapshot, config, facts, first)


def _interrupted(
    snapshot: Snapshot,
    milestone: MilestoneSnapshot,
    situations: frozenset[Situation],
    states: frozenset[AttemptState],
    *,
    skip_held: bool,
) -> list[tuple[Ticket, TicketAttempt]]:
    interrupted: list[tuple[Ticket, TicketAttempt]] = []
    for ticket in milestone.tickets:
        last = latest_attempt(snapshot, ticket.key)
        if (
            ticket.state is WorkflowState.BEING_WORKED
            and not (skip_held and is_held(snapshot, ticket.key, ticket.state_entered_at))
            and last is not None
            and (last.state in states or _released_hold(snapshot, last))
            and last.situation in situations
            and created_entry(last, ticket.state_entered_at)
        ):
            interrupted.append((ticket, last))
    return interrupted


def _released_hold(snapshot: Snapshot, last: TicketAttempt) -> bool:
    """An attempt that ended `timed_out` or `cancelled` holds its ticket; the release lifts it."""
    return last.state in _HELD_AT_ONCE and released_after(snapshot, last)


def _may_run_again(
    snapshot: Snapshot, config: ProjectConfig, ticket: Ticket, last: TicketAttempt
) -> bool:
    return (
        last.ended_at is not None
        and last.ended_at + config.retry_backoff <= snapshot.now
        and (
            last.state is AttemptState.USAGE_LIMITED
            or resumptions(snapshot, ticket.key, ticket.state_entered_at) < config.auto_resume
        )
    )


def _address_next(
    snapshot: Snapshot, config: ProjectConfig, facts: MilestoneFacts, ticket: TicketKey
) -> StartSession:
    milestone = facts.milestone.key
    return _session(
        snapshot,
        config,
        milestone,
        ticket,
        Situation.ADDRESS_REVIEW,
        rule="review.address_next",
        reason=f"{ticket} has changes to address and comes first in {milestone}",
        tracker_actions=(
            MoveTicket(ticket=ticket, transition=TransitionKey.RESUME),
            PostComment(issue=ticket, kind=CommentKind.ADDRESSING_REVIEW, text="Addressing review"),
        ),
    )


def _address_again(
    snapshot: Snapshot,
    config: ProjectConfig,
    facts: MilestoneFacts,
    ticket: TicketKey,
    ended: Attempt,
) -> StartSession:
    return _session(
        snapshot,
        config,
        facts.milestone.key,
        ticket,
        Situation.ADDRESS_REVIEW,
        rule="review.address_again",
        reason=f"{ticket} can address its review again: attempt {ended.number} ended and the "
        "backoff passed",
        tracker_actions=(),
    )


def _session(
    snapshot: Snapshot,
    config: ProjectConfig,
    milestone: Milestone,
    ticket: TicketKey,
    situation: TicketSituation,
    *,
    rule: str,
    reason: str,
    tracker_actions: tuple[TrackerAction, ...],
    counts_against_budget: bool = True,
) -> StartSession:
    return _start_session(
        snapshot,
        config,
        session=ticket_session(ticket),
        milestone=milestone,
        ticket=ticket,
        situation=situation,
        rule=rule,
        reason=reason,
        tracker_actions=tracker_actions,
        counts_against_budget=counts_against_budget,
    )


def _start_session(
    snapshot: Snapshot,
    config: ProjectConfig,
    *,
    session: SessionId,
    milestone: Milestone,
    ticket: TicketKey | None,
    situation: Situation,
    rule: str,
    reason: str,
    tracker_actions: tuple[TrackerAction, ...],
    counts_against_budget: bool = True,
) -> StartSession:
    attempt = Attempt(1 + attempt_count(snapshot, session))
    settings = config.situations[situation]
    values: dict[str, Value] = {
        "project": snapshot.project,
        "milestone": milestone,
        "session": session,
        "attempt": attempt,
    }
    if ticket is not None:
        values["ticket"] = ticket
    argv = render(settings.argv, values)
    return StartSession(
        rule=rule,
        reason=reason,
        situation=situation,
        ticket=ticket,
        milestone=milestone,
        session=session,
        attempt=attempt,
        profile=settings.profile,
        argv=tuple(argv),
        prepare=settings.prepare,
        timeout=settings.timeout,
        tracker_actions=tracker_actions,
        counts_against_budget=counts_against_budget,
    )
