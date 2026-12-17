"""The sessions that ended: their outcome is recorded, then the orchestrator reacts to it."""

from orchestrator.core.model.attempt_outcome import Delivered, Outcome
from orchestrator.core.model.attempts import (
    AttemptRecord,
    AttemptState,
    PublishingAttempt,
    Situation,
    StopCause,
    TicketAttempt,
)
from orchestrator.core.model.decision import Action, HoldTicket, Notify, RecordOutcome, Severity
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import HoldReason, MilestoneSnapshot, Snapshot
from orchestrator.core.model.tracker_actions import CommentKind, PostComment, TrackerAction
from orchestrator.core.rules.reactions import hold_if_spent, react
from orchestrator.core.rules.starts import REVIEW_SESSION_INTERRUPTIONS
from orchestrator.core.session.outcome import actions_after, compute_outcome, publication_links


def collect(snapshot: Snapshot, config: ProjectConfig) -> list[Action]:
    actions: list[Action] = []
    for attempt in snapshot.attempts:
        if attempt.state is AttemptState.COLLECTING:
            actions += _collect_attempt(snapshot, config, attempt)
    return actions


def _collect_attempt(
    snapshot: Snapshot, config: ProjectConfig, attempt: AttemptRecord
) -> list[Action]:
    match attempt:
        case PublishingAttempt():
            return _collect_publication(snapshot, attempt) if snapshot.code_host_known else []
        case TicketAttempt():
            return _collect_ticket_attempt(snapshot, config, attempt)


def _collect_ticket_attempt(
    snapshot: Snapshot, config: ProjectConfig, attempt: TicketAttempt
) -> list[Action]:
    outcome = compute_outcome(
        situation=attempt.situation,
        ticket=attempt.ticket,
        exit_code=attempt.exit_code,
        output=attempt.output,
        cancelled=attempt.stop_cause is StopCause.OPERATOR,
        timed_out=attempt.stop_cause is StopCause.TIMEOUT,
    )
    record = RecordOutcome(
        rule="attempt.collect",
        reason=f"{attempt.id} ended {outcome.state.value}",
        ticket=attempt.ticket,
        session=attempt.session,
        attempt=attempt.attempt,
        outcome=outcome.state,
        tracker_actions=actions_after(attempt.situation, attempt.ticket, outcome.state),
    )
    return [record, *_after_outcome(snapshot, config, attempt, outcome)]


def _after_outcome(
    snapshot: Snapshot, config: ProjectConfig, attempt: TicketAttempt, outcome: Outcome
) -> list[Action]:
    if attempt.situation is not Situation.ADDRESS_REVIEW:
        return react(snapshot, config, attempt, outcome)
    if outcome.state in REVIEW_SESSION_INTERRUPTIONS:
        return hold_if_spent(snapshot, config, attempt, outcome.state)
    return []


def _collect_publication(snapshot: Snapshot, attempt: PublishingAttempt) -> list[Action]:
    milestone = next((m for m in snapshot.milestones if m.key == attempt.milestone), None)
    outcome = compute_outcome(
        situation=attempt.situation,
        ticket=None,
        exit_code=attempt.exit_code,
        output=attempt.output,
        pull_requests=() if milestone is None else milestone.pull_requests,
        cancelled=attempt.stop_cause is StopCause.OPERATOR,
        timed_out=attempt.stop_cause is StopCause.TIMEOUT,
    )
    if milestone is None:
        return [_publication_record(attempt, outcome.state, ())]
    if not isinstance(outcome, Delivered):
        return [
            _publication_record(attempt, outcome.state, ()),
            *_hold_publication(snapshot, attempt, milestone, outcome.state),
        ]
    links = publication_links(milestone.key, outcome.pull_requests)
    return [
        _publication_record(
            attempt,
            outcome.state,
            (PostComment(issue=milestone.issue, kind=CommentKind.PULL_REQUEST_LINKS, text=links),),
        ),
        Notify(
            rule="milestone.published",
            reason=f"{attempt.id} ended {outcome.state.value}",
            event="milestone.published",
            severity=Severity.INFO,
            subject=f"{snapshot.project}:{milestone.key}",
            one_time=True,
            message=links,
        ),
    ]


def _publication_record(
    attempt: PublishingAttempt, outcome: AttemptState, tracker_actions: tuple[TrackerAction, ...]
) -> RecordOutcome:
    return RecordOutcome(
        rule="attempt.collect",
        reason=f"{attempt.id} ended {outcome.value}",
        ticket=None,
        session=attempt.session,
        attempt=attempt.attempt,
        outcome=outcome,
        tracker_actions=tracker_actions,
    )


def _hold_publication(
    snapshot: Snapshot,
    attempt: PublishingAttempt,
    milestone: MilestoneSnapshot,
    outcome: AttemptState,
) -> list[Action]:
    return [
        HoldTicket(
            rule="ticket.hold",
            reason=f"{attempt.id} ended {outcome.value}: publishing is not retried",
            ticket=milestone.issue,
            hold=HoldReason.PUBLISH_FAILED,
            state_entered_at=attempt.requested_at,
        ),
        Notify(
            rule="ticket.held",
            reason=HoldReason.PUBLISH_FAILED.value,
            event="ticket.held",
            severity=Severity.WARNING,
            subject=f"{snapshot.project}:{milestone.issue}",
            one_time=False,
            message=(
                f"{milestone.issue} is held: publishing {milestone.key} ended "
                f"{outcome.value}, not retried"
            ),
        ),
    ]
