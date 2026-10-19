"""What the orchestrator does about a session: stop it at its timeout, react to how it ended."""

from datetime import timedelta

from orchestrator.core.model.attempt_outcome import (
    AgentStopped,
    Cancelled,
    Delivered,
    Failed,
    HandedToHuman,
    Outcome,
    TimedOut,
    UsageLimited,
)
from orchestrator.core.model.attempts import AttemptState, StopCause, TicketAttempt
from orchestrator.core.model.decision import (
    Action,
    HoldTicket,
    Notify,
    PauseProject,
    Severity,
    StopSession,
)
from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import HoldReason, Snapshot
from orchestrator.core.model.workflow import WorkflowState
from orchestrator.core.rules.history import created_entry, resumptions, ticket_of
from orchestrator.core.session.outcome import reached_timeout


def stop_at_timeout(snapshot: Snapshot, config: ProjectConfig) -> list[Action]:
    actions: list[Action] = []
    for attempt in snapshot.attempts:
        if (
            attempt.state is not AttemptState.RUNNING
            or attempt.stop_cause is not None
            or attempt.started_at is None
        ):
            continue
        timeout = config.situations[attempt.situation].timeout
        if reached_timeout(attempt.started_at, timeout, snapshot.now):
            actions.append(
                StopSession(
                    rule="session.stop",
                    reason=f"{attempt.id} reached its timeout of {hms(timeout)}",
                    session=attempt.session,
                    attempt=attempt.attempt,
                    cause=StopCause.TIMEOUT,
                )
            )
    return actions


def react(
    snapshot: Snapshot, config: ProjectConfig, attempt: TicketAttempt, outcome: Outcome
) -> list[Action]:
    """The notice, pause or hold that follows the outcome of a ticket session."""
    match outcome:
        case Delivered(output=output):
            message = _delivery_message(snapshot, attempt, output)
            return [_attempt_notice(snapshot, attempt, outcome.state, Severity.INFO, message)]
        case HandedToHuman(message=message):
            return [_attempt_notice(snapshot, attempt, outcome.state, Severity.WARNING, message)]
        case UsageLimited(notice=notice):
            return _pause_for_usage_limit(snapshot, config, attempt, notice)
        case TimedOut():
            return _react_to_timeout(snapshot, attempt)
        case Cancelled():
            cause = f"{attempt.id} was cancelled by the operator"
            return hold_of_attempt(snapshot, attempt, HoldReason.CANCELLED, cause, cause)
        case AgentStopped() | Failed():
            return hold_if_spent(snapshot, config, attempt, outcome.state)


def hold_if_spent(
    snapshot: Snapshot, config: ProjectConfig, attempt: TicketAttempt, outcome: AttemptState
) -> list[Action]:
    ticket = ticket_of(snapshot, attempt)
    if ticket is None:
        return []
    spent = resumptions(snapshot, attempt.session, ticket.state_entered_at)
    if spent < config.auto_resume:
        return []
    return hold_of_attempt(
        snapshot,
        attempt,
        HoldReason.BUDGET_EXHAUSTED,
        f"retry budget exhausted: {spent} of {config.auto_resume} automatic resumptions used",
        f"retry budget exhausted after {attempt.id} ended {outcome.value}",
    )


def hold_of_attempt(
    snapshot: Snapshot, attempt: TicketAttempt, hold: HoldReason, reason: str, message: str
) -> list[Action]:
    ticket = ticket_of(snapshot, attempt)
    if ticket is None or ticket.state is not WorkflowState.BEING_WORKED:
        return []
    entered = ticket.state_entered_at
    if not created_entry(attempt, entered):
        return []
    return [
        HoldTicket(
            rule="ticket.hold",
            reason=reason,
            ticket=ticket.key,
            hold=hold,
            state_entered_at=entered,
        ),
        Notify(
            rule="ticket.held",
            reason=hold.value,
            event="ticket.held",
            severity=Severity.WARNING,
            subject=f"{snapshot.project}:{ticket.key}",
            one_time=False,
            message=f"{ticket.key} is held: {message}",
        ),
    ]


def _pause_for_usage_limit(
    snapshot: Snapshot, config: ProjectConfig, attempt: TicketAttempt, notice: UsageLimitNotice
) -> list[Action]:
    if snapshot.pause is not None:
        return []
    until = notice.reset_at or snapshot.now + config.default_pause
    reason = f"{attempt.id} ended {AttemptState.USAGE_LIMITED.value}"
    return [
        PauseProject(
            rule="project.pause", reason=f"{reason}: paused until {until.isoformat()}", until=until
        ),
        Notify(
            rule="project.paused",
            reason=reason,
            event="project.paused",
            severity=Severity.WARNING,
            subject=f"{snapshot.project}:usage_limit",
            one_time=False,
            message=f"{snapshot.project} is paused until {until.isoformat()}: usage limit reached",
        ),
    ]


def _react_to_timeout(snapshot: Snapshot, attempt: TicketAttempt) -> list[Action]:
    cause = f"{attempt.id} was stopped at its timeout"
    alert = Notify(
        rule="session.timed_out",
        reason=f"{attempt.id} ended {AttemptState.TIMED_OUT.value}",
        event="session.timed_out",
        severity=Severity.CRITICAL,
        subject=f"{snapshot.project}:{attempt.id}",
        one_time=True,
        message=cause,
    )
    return [alert, *hold_of_attempt(snapshot, attempt, HoldReason.TIMED_OUT, cause, cause)]


def _attempt_notice(
    snapshot: Snapshot,
    attempt: TicketAttempt,
    outcome: AttemptState,
    severity: Severity,
    message: str,
) -> Notify:
    return Notify(
        rule=f"ticket.{outcome.value}",
        reason=f"{attempt.id} ended {outcome.value}",
        event=f"ticket.{outcome.value}",
        severity=severity,
        subject=f"{snapshot.project}:{attempt.id}",
        one_time=True,
        message=message,
    )


def _delivery_message(snapshot: Snapshot, attempt: TicketAttempt, output: ParsedOutput) -> str:
    details: list[str] = []
    if attempt.started_at is not None:
        details.append(f"wall time {hms(snapshot.now - attempt.started_at)}")
    usage = output.usage
    counts = [n for n in (usage.input_tokens, usage.output_tokens) if n is not None]
    if counts:
        details.append(f"{sum(counts)} tokens")
    suffix = f" ({', '.join(details)})" if details else ""
    return f"{attempt.ticket} is in review{suffix}"


def hms(duration: timedelta) -> str:
    minutes, seconds = divmod(int(duration.total_seconds()), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}"
