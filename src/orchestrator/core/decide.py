"""One reconcile's decision, from a snapshot and the configuration.

The overlays come first: a paused, degraded or killed project starts nothing. Then each
milestone, in the order of its number, gets the action of its phase.
"""

from dataclasses import replace
from datetime import timedelta

from orchestrator.core.attempts import AttemptRecord, AttemptState, Situation
from orchestrator.core.decision import (
    Action,
    Decision,
    HoldTicket,
    MilestonePhase,
    Notify,
    RecordOutcome,
    Severity,
    StartSession,
)
from orchestrator.core.eligibility import dependency_order, failing_rules
from orchestrator.core.milestone import MilestoneFacts, derive_phase, facts_of
from orchestrator.core.profiles import render
from orchestrator.core.project_config import ProjectConfig
from orchestrator.core.session import actions_after, compute_outcome
from orchestrator.core.snapshot import HoldReason, MilestoneSnapshot, Snapshot, Ticket
from orchestrator.core.tracker_actions import MoveTicket, PostComment
from orchestrator.core.values import Attempt, SessionId, TicketKey
from orchestrator.core.workflow import TransitionKey, WorkflowState

_DELIVERED = frozenset((WorkflowState.AWAITING_REVIEW, WorkflowState.FINISHED))
_COLLECTED = frozenset(
    (
        AttemptState.DELIVERED,
        AttemptState.HANDED_TO_HUMAN,
        AttemptState.AGENT_STOPPED,
        AttemptState.FAILED,
    )
)


def decide(snapshot: Snapshot, config: ProjectConfig) -> Decision:
    snapshot = _without_passed_pause(snapshot)
    failing = failing_rules(snapshot, config)
    stopped = (
        snapshot.pause is not None or snapshot.kill_switch or not snapshot.preconditions.satisfied
    )
    actions: list[Action] = [
        _degraded(snapshot, name, f"precondition failed: {name}", "project.degraded")
        for name in snapshot.preconditions.failures
    ]
    actions += _collect(snapshot, config)
    slots = config.max_concurrent - len(
        {attempt.session for attempt in snapshot.attempts if not attempt.state.is_terminal}
    )
    phases = {}
    for milestone in sorted(snapshot.milestones, key=lambda m: int(m.key.text[1:])):
        facts = facts_of(milestone, failing, snapshot.attempts)
        phase = derive_phase(facts)
        phases[milestone.key] = phase
        order = dependency_order(milestone)
        if order.cycle:
            tickets = ", ".join(str(key) for key in order.cycle)
            actions.append(
                _degraded(
                    snapshot,
                    f"dependency_cycle:{milestone.key}",
                    f"{milestone.key} has a dependency cycle between {tickets}",
                    "milestone.dependency_cycle",
                )
            )
        elif stopped:
            continue
        elif phase is MilestonePhase.IMPLEMENTING:
            ticket = next((key for key in order.tickets if key in facts.startable), None)
            if ticket is not None and slots > 0:
                slots -= 1
                actions += _start(snapshot, config, facts, ticket)
        elif phase is MilestonePhase.AWAITING_HUMAN:
            actions.append(_awaiting_human(snapshot, milestone))
    return Decision(actions=tuple(actions), phases=phases, failing_rules=failing)


def _collect(snapshot: Snapshot, config: ProjectConfig) -> list[Action]:
    actions: list[Action] = []
    for attempt in snapshot.attempts:
        if attempt.state is not AttemptState.COLLECTING or attempt.ticket is None:
            continue
        outcome = compute_outcome(
            situation=attempt.situation,
            ticket=attempt.ticket,
            exit_code=attempt.exit_code,
            output=attempt.output,
        )
        if outcome not in _COLLECTED:
            continue
        actions.append(
            RecordOutcome(
                rule="attempt.collect",
                reason=f"{attempt.id} ended {outcome.value}",
                ticket=attempt.ticket,
                session=attempt.session,
                attempt=attempt.number,
                outcome=outcome,
                tracker_actions=actions_after(attempt.situation, attempt.ticket, outcome),
            )
        )
        if attempt.situation is not Situation.ADDRESS_REVIEW:
            actions += _react(snapshot, config, attempt, outcome)
    return actions


def _react(
    snapshot: Snapshot, config: ProjectConfig, attempt: AttemptRecord, outcome: AttemptState
) -> list[Action]:
    if outcome is AttemptState.DELIVERED:
        return [
            _attempt_notice(
                snapshot, attempt, outcome, Severity.INFO, _delivery_message(snapshot, attempt)
            )
        ]
    if outcome is AttemptState.HANDED_TO_HUMAN:
        assert attempt.output is not None  # only a final message hands a ticket to the human
        message = attempt.output.final_message
        return [_attempt_notice(snapshot, attempt, outcome, Severity.WARNING, message)]
    return _hold_if_spent(snapshot, config, attempt, outcome)


def _hold_if_spent(
    snapshot: Snapshot, config: ProjectConfig, attempt: AttemptRecord, outcome: AttemptState
) -> list[Action]:
    ticket = _ticket_of(snapshot, attempt)
    if ticket is None or ticket.state is not WorkflowState.BEING_WORKED:
        return []
    entered = ticket.state_entered_at
    if entered not in (attempt.moved_state_entered_at, attempt.request_state_entered_at):
        return []
    spent = sum(
        1
        for other in snapshot.attempts
        if other.session == attempt.session
        and other.request_state_entered_at == entered
        and other.counts_against_budget
    )
    if spent < config.auto_resume:
        return []
    return [
        HoldTicket(
            rule="ticket.hold",
            reason=(
                f"retry budget exhausted: {spent} of {config.auto_resume} "
                "automatic resumptions used"
            ),
            ticket=ticket.key,
            hold=HoldReason.BUDGET_EXHAUSTED,
            state_entered_at=entered,
        ),
        Notify(
            rule="ticket.held",
            reason=HoldReason.BUDGET_EXHAUSTED.value,
            event="ticket.held",
            severity=Severity.WARNING,
            subject=f"{snapshot.project}:{ticket.key}",
            one_time=False,
            message=(
                f"{ticket.key} is held: retry budget exhausted after "
                f"{attempt.id} ended {outcome.value}"
            ),
        ),
    ]


def _ticket_of(snapshot: Snapshot, attempt: AttemptRecord) -> Ticket | None:
    return next(
        (
            ticket
            for milestone in snapshot.milestones
            for ticket in milestone.tickets
            if ticket.key == attempt.ticket
        ),
        None,
    )


def _attempt_notice(
    snapshot: Snapshot,
    attempt: AttemptRecord,
    outcome: AttemptState,
    severity: Severity,
    message: str | None,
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


def _delivery_message(snapshot: Snapshot, attempt: AttemptRecord) -> str:
    assert attempt.output is not None  # only a final message delivers a ticket
    details: list[str] = []
    if attempt.started_at is not None:
        wall_time = (snapshot.now - attempt.started_at).total_seconds()
        details.append(f"wall time {timedelta(seconds=int(wall_time))}")
    usage = attempt.output.usage
    counts = [n for n in (usage.input_tokens, usage.output_tokens) if n is not None]
    if counts:
        details.append(f"{sum(counts)} tokens")
    suffix = f" ({', '.join(details)})" if details else ""
    return f"{attempt.ticket} is in review{suffix}"


def _without_passed_pause(snapshot: Snapshot) -> Snapshot:
    pause = snapshot.pause
    if pause is not None and pause.until is not None and pause.until <= snapshot.now:
        return replace(snapshot, pause=None)
    return snapshot


def _degraded(snapshot: Snapshot, name: str, reason: str, rule: str) -> Notify:
    return Notify(
        rule=rule,
        reason=reason,
        event="project.degraded",
        severity=Severity.CRITICAL,
        subject=f"{snapshot.project}:{name}",
        one_time=False,
    )


def _awaiting_human(snapshot: Snapshot, milestone: MilestoneSnapshot) -> Notify:
    waiting = ", ".join(
        f"{ticket.key} {ticket.state.value}"
        for ticket in milestone.tickets
        if ticket.state not in _DELIVERED
    )
    return Notify(
        rule="milestone.awaiting_human",
        reason=f"{milestone.key} waits for the human: {waiting}",
        event="milestone.awaiting_human",
        severity=Severity.INFO,
        subject=f"{snapshot.project}:{milestone.key}",
        one_time=True,
    )


def _start(
    snapshot: Snapshot, config: ProjectConfig, facts: MilestoneFacts, ticket: TicketKey
) -> list[Action]:
    milestone = facts.milestone.key
    session = SessionId(str(ticket))
    attempt = Attempt(1 + sum(1 for a in snapshot.attempts if a.session == session))
    situation = config.situations[Situation.START_TICKET]
    argv = render(
        situation.argv,
        {
            "ticket": ticket,
            "project": snapshot.project,
            "milestone": milestone,
            "session": session,
            "attempt": attempt,
        },
    )
    actions: list[Action] = [
        StartSession(
            rule="ticket.start",
            reason=f"{ticket} is the first eligible ticket of {milestone}",
            situation=Situation.START_TICKET,
            ticket=ticket,
            milestone=milestone,
            session=session,
            attempt=attempt,
            profile=situation.profile,
            argv=tuple(argv),
            prepare=situation.prepare,
            timeout=situation.timeout,
            tracker_actions=(
                MoveTicket(ticket=ticket, transition=TransitionKey.START),
                PostComment(issue=ticket, text="Picked up"),
            ),
        )
    ]
    if not any(a.milestone == milestone for a in snapshot.attempts):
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
