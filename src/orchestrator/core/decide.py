"""One reconcile's decision, from a snapshot and the configuration.

The overlays come first: a paused, degraded or killed project starts nothing. Then each
milestone, in the order of its number, gets the action of its phase.
"""

from dataclasses import replace
from datetime import datetime, timedelta

from orchestrator.core.attempts import (
    AttemptRecord,
    AttemptState,
    Situation,
    StopCause,
    publish_session,
)
from orchestrator.core.decision import (
    Action,
    Decision,
    DropPending,
    EndPause,
    HoldTicket,
    MilestonePhase,
    Notify,
    PauseProject,
    ReapplyStep,
    RecordOutcome,
    ReleaseHold,
    Severity,
    StartSession,
    StopSession,
    TrackerStep,
)
from orchestrator.core.eligibility import dependency_order, failing_rules
from orchestrator.core.milestone import MilestoneFacts, derive_phase, facts_of
from orchestrator.core.profiles import Value, render
from orchestrator.core.project_config import ProjectConfig
from orchestrator.core.session import (
    actions_after,
    compute_outcome,
    publication_links,
    reached_timeout,
)
from orchestrator.core.snapshot import HoldReason, MilestoneSnapshot, Snapshot, Ticket
from orchestrator.core.tracker_actions import MoveTicket, PostComment, TrackerAction
from orchestrator.core.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.workflow import MOVES, TransitionKey, WorkflowState

_DELIVERED = frozenset((WorkflowState.AWAITING_REVIEW, WorkflowState.FINISHED))
_RESUMED_AFTER = frozenset(
    (AttemptState.AGENT_STOPPED, AttemptState.FAILED, AttemptState.USAGE_LIMITED)
)
_TICKET_SESSIONS = frozenset((Situation.START_TICKET, Situation.RESUME_TICKET))
_REVIEW_ROUNDS = frozenset((Situation.ADDRESS_REVIEW,))
_ROUND_RUN_AGAIN_AFTER = frozenset((AttemptState.AGENT_STOPPED, AttemptState.FAILED))


def decide(snapshot: Snapshot, config: ProjectConfig) -> Decision:
    pause = snapshot.pause
    snapshot = _without_passed_pause(snapshot)
    failing = failing_rules(snapshot, config)
    actions: list[Action] = _reapply(snapshot)
    if pause is not None and snapshot.pause is None:
        assert pause.until is not None  # only a pause with a reset time can pass
        actions.append(
            EndPause(
                rule="project.resume",
                reason=f"the pause until {pause.until.isoformat()} has passed",
            )
        )
    actions += [
        _degraded(snapshot, name, f"precondition failed: {name}", "project.degraded")
        for name in snapshot.preconditions.failures
    ]
    actions += _stop_at_timeout(snapshot, config)
    actions += _collect(snapshot, config)
    actions += _release_holds(snapshot)
    actions += _hold_orphans(snapshot)
    actions += _report_unknown(snapshot)
    stopped = (
        snapshot.pause is not None
        or snapshot.kill_switch
        or not snapshot.preconditions.satisfied
        or any(isinstance(action, PauseProject) for action in actions)
    )
    slots = config.max_concurrent - len(
        {attempt.session for attempt in snapshot.attempts if not attempt.state.is_terminal}
    )
    phases = {}
    for milestone in _in_order(snapshot):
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
            resumable = _resumable(snapshot, config, milestone)
            resumed = next((key for key in order.tickets if key in resumable), None)
            started = next((key for key in order.tickets if key in facts.startable), None)
            if slots > 0 and not facts.active and resumed is not None:
                slots -= 1
                actions.append(_resume(snapshot, config, facts, resumed, resumable[resumed]))
            elif slots > 0 and started is not None:
                slots -= 1
                actions += _start(snapshot, config, facts, started)
        elif phase is MilestonePhase.ADDRESSING_REVIEW:
            if slots > 0 and not facts.active:
                round_ = _review_round(snapshot, config, facts, order.tickets)
                if round_ is not None:
                    slots -= 1
                    actions.append(round_)
        elif phase is MilestonePhase.MERGED:
            actions += _finish(facts)
        elif phase is MilestonePhase.READY_TO_PUBLISH:
            if slots > 0 and not _publishing_held(snapshot, milestone):
                slots -= 1
                actions.append(_publish(snapshot, config, milestone))
        elif phase is MilestonePhase.DONE:
            actions.append(_report(snapshot, milestone))
        elif phase is MilestonePhase.AWAITING_HUMAN:
            actions.append(_awaiting_human(snapshot, facts))
    return Decision(actions=tuple(actions), phases=phases, failing_rules=failing)


def _reapply(snapshot: Snapshot) -> list[Action]:
    """The actions still pending in the records, before anything else of their milestone."""
    actions: list[Action] = []
    for milestone in _in_order(snapshot):
        states = {ticket.key: ticket.state for ticket in milestone.tickets}
        for attempt in snapshot.attempts:
            if attempt.milestone == milestone.key:
                actions += _reapply_attempt(attempt, states)
    return actions


def _reapply_attempt(
    attempt: AttemptRecord, states: dict[TicketKey, WorkflowState]
) -> list[Action]:
    actions: list[Action] = []
    for index, pending in enumerate(attempt.pending_actions):
        if isinstance(pending, PostComment):
            actions.append(_reapplied(attempt, pending, f"a comment on {pending.issue}"))
            continue
        state = states.get(pending.ticket, WorkflowState.UNKNOWN)
        if state is WorkflowState.UNKNOWN:
            break
        move = next(move for move in MOVES if move.name is pending.transition)
        name = f'the transition "{pending.transition.value}" of {pending.ticket}'
        if state is move.source:
            actions.append(_reapplied(attempt, pending, name))
        elif state is move.target:
            actions.append(
                _dropped(
                    attempt,
                    "tracker.action_made",
                    f"{name} is already made: the ticket is {state.value}",
                    (pending,),
                )
            )
        else:
            actions.append(
                _dropped(
                    attempt,
                    "tracker.action_superseded",
                    f"{name} is overtaken: the ticket is {state.value}, not {move.source.value}",
                    attempt.pending_actions[index:],
                )
            )
            break
    return actions


def _reapplied(attempt: AttemptRecord, pending: TrackerAction, what: str) -> ReapplyStep:
    return ReapplyStep(
        rule="tracker.reapply",
        reason=f"{attempt.id} still owes {what}",
        action=pending,
        session=attempt.session,
        attempt=attempt.number,
    )


def _dropped(
    attempt: AttemptRecord, rule: str, reason: str, dropped: tuple[TrackerAction, ...]
) -> DropPending:
    return DropPending(
        rule=rule,
        reason=reason,
        session=attempt.session,
        attempt=attempt.number,
        dropped=dropped,
    )


def _stop_at_timeout(snapshot: Snapshot, config: ProjectConfig) -> list[Action]:
    actions: list[Action] = []
    for attempt in snapshot.attempts:
        if (
            attempt.state is not AttemptState.RUNNING
            or attempt.stop is not None
            or attempt.started_at is None
        ):
            continue
        timeout = config.situations[attempt.situation].timeout
        if reached_timeout(attempt.started_at, timeout, snapshot.now):
            actions.append(
                StopSession(
                    rule="session.stop",
                    reason=f"{attempt.id} reached its timeout of {_hms(timeout)}",
                    session=attempt.session,
                    attempt=attempt.number,
                    cause=StopCause.TIMEOUT,
                )
            )
    return actions


def _release_holds(snapshot: Snapshot) -> list[Action]:
    entered = {
        ticket.key: ticket.state_entered_at
        for milestone in snapshot.milestones
        for ticket in milestone.tickets
    }
    return [
        ReleaseHold(
            rule="ticket.release",
            reason=f"{hold.ticket} left the state entry it was held in ({hold.reason.value})",
            ticket=hold.ticket,
            hold=hold.reason,
        )
        for hold in snapshot.holds
        if hold.ticket in entered and entered[hold.ticket] != hold.held_state_entered_at
    ]


def _hold_orphans(snapshot: Snapshot) -> list[Action]:
    held = {hold.ticket: hold.held_state_entered_at for hold in snapshot.holds}
    live = snapshot.containers | {a.session for a in snapshot.attempts if not a.state.is_terminal}
    actions: list[Action] = []
    for milestone in _in_order(snapshot):
        for ticket in milestone.tickets:
            session = SessionId(str(ticket.key))
            entered = ticket.state_entered_at
            ours = any(
                attempt.session == session and _created_entry(attempt, entered)
                for attempt in snapshot.attempts
            )
            if (
                ticket.state is WorkflowState.BEING_WORKED
                and held.get(ticket.key) != entered
                and session not in live
                and not ours
            ):
                actions += _orphan(snapshot, ticket)
    return actions


def _orphan(snapshot: Snapshot, ticket: Ticket) -> list[Action]:
    return [
        HoldTicket(
            rule="ticket.orphan",
            reason=(
                f"{ticket.key} is being worked and the orchestrator has no session of it "
                "in its current state entry"
            ),
            ticket=ticket.key,
            hold=HoldReason.ORPHAN,
            state_entered_at=ticket.state_entered_at,
        ),
        Notify(
            rule="ticket.orphan",
            reason=HoldReason.ORPHAN.value,
            event="ticket.held",
            severity=Severity.WARNING,
            subject=f"{snapshot.project}:{ticket.key}",
            one_time=False,
            message=f"{ticket.key} is held: it is being worked by nobody the orchestrator knows",
        ),
    ]


def _report_unknown(snapshot: Snapshot) -> list[Action]:
    return [
        Notify(
            rule="ticket.unknown_status",
            reason=(
                f'{ticket.key} is in the status "{ticket.status}", which the mapping does not list'
            ),
            event="ticket.unknown_status",
            severity=Severity.WARNING,
            subject=f"{snapshot.project}:{ticket.key}:{ticket.status}",
            one_time=True,
        )
        for milestone in _in_order(snapshot)
        for ticket in milestone.tickets
        if ticket.state is WorkflowState.UNKNOWN
    ]


def _in_order(snapshot: Snapshot) -> list[MilestoneSnapshot]:
    return sorted(snapshot.milestones, key=lambda m: int(m.key.text[1:]))


def _collect(snapshot: Snapshot, config: ProjectConfig) -> list[Action]:
    actions: list[Action] = []
    for attempt in snapshot.attempts:
        if attempt.state is not AttemptState.COLLECTING:
            continue
        if attempt.ticket is None:
            actions += _collect_publication(snapshot, attempt)
            continue
        outcome = compute_outcome(
            situation=attempt.situation,
            ticket=attempt.ticket,
            exit_code=attempt.exit_code,
            output=attempt.output,
            cancelled=attempt.stop is StopCause.OPERATOR,
            timed_out=attempt.stop is StopCause.TIMEOUT,
        )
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
        elif outcome in _ROUND_RUN_AGAIN_AFTER:
            actions += _hold_if_spent(snapshot, config, attempt, outcome)
    return actions


def _collect_publication(snapshot: Snapshot, attempt: AttemptRecord) -> list[Action]:
    milestone = next((m for m in snapshot.milestones if m.key == attempt.milestone), None)
    outcome = compute_outcome(
        situation=attempt.situation,
        ticket=None,
        exit_code=attempt.exit_code,
        output=attempt.output,
        pull_requests=() if milestone is None else milestone.pull_requests,
        cancelled=attempt.stop is StopCause.OPERATOR,
        timed_out=attempt.stop is StopCause.TIMEOUT,
    )
    if milestone is None:
        return [_publication_record(attempt, outcome, ())]
    if outcome is not AttemptState.DELIVERED:
        return [
            _publication_record(attempt, outcome, ()),
            *_hold_publication(snapshot, attempt, milestone, outcome),
        ]
    links = publication_links(milestone)
    return [
        _publication_record(attempt, outcome, (PostComment(issue=milestone.issue, text=links),)),
        Notify(
            rule="milestone.published",
            reason=f"{attempt.id} ended {outcome.value}",
            event="milestone.published",
            severity=Severity.INFO,
            subject=f"{snapshot.project}:{milestone.key}",
            one_time=True,
            message=links,
        ),
    ]


def _publication_record(
    attempt: AttemptRecord, outcome: AttemptState, tracker_actions: tuple[TrackerAction, ...]
) -> RecordOutcome:
    return RecordOutcome(
        rule="attempt.collect",
        reason=f"{attempt.id} ended {outcome.value}",
        ticket=None,
        session=attempt.session,
        attempt=attempt.number,
        outcome=outcome,
        tracker_actions=tracker_actions,
    )


def _hold_publication(
    snapshot: Snapshot, attempt: AttemptRecord, milestone: MilestoneSnapshot, outcome: AttemptState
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
    if outcome is AttemptState.USAGE_LIMITED:
        return _pause_for_usage_limit(snapshot, config, attempt)
    if outcome is AttemptState.TIMED_OUT:
        return _react_to_timeout(snapshot, attempt)
    if outcome is AttemptState.CANCELLED:
        cause = f"{attempt.id} was cancelled by the operator"
        return _hold_of_attempt(snapshot, attempt, HoldReason.CANCELLED, cause, cause)
    return _hold_if_spent(snapshot, config, attempt, outcome)


def _pause_for_usage_limit(
    snapshot: Snapshot, config: ProjectConfig, attempt: AttemptRecord
) -> list[Action]:
    if snapshot.pause is not None:
        return []
    assert attempt.output is not None and attempt.output.usage_limit is not None
    until = attempt.output.usage_limit.reset_at or snapshot.now + config.default_pause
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


def _react_to_timeout(snapshot: Snapshot, attempt: AttemptRecord) -> list[Action]:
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
    return [alert, *_hold_of_attempt(snapshot, attempt, HoldReason.TIMED_OUT, cause, cause)]


def _hold_if_spent(
    snapshot: Snapshot, config: ProjectConfig, attempt: AttemptRecord, outcome: AttemptState
) -> list[Action]:
    ticket = _ticket_of(snapshot, attempt)
    if ticket is None:
        return []
    spent = _resumptions(snapshot, attempt.session, ticket.state_entered_at)
    if spent < config.auto_resume:
        return []
    return _hold_of_attempt(
        snapshot,
        attempt,
        HoldReason.BUDGET_EXHAUSTED,
        f"retry budget exhausted: {spent} of {config.auto_resume} automatic resumptions used",
        f"retry budget exhausted after {attempt.id} ended {outcome.value}",
    )


def _hold_of_attempt(
    snapshot: Snapshot, attempt: AttemptRecord, hold: HoldReason, reason: str, message: str
) -> list[Action]:
    ticket = _ticket_of(snapshot, attempt)
    if ticket is None or ticket.state is not WorkflowState.BEING_WORKED:
        return []
    entered = ticket.state_entered_at
    if not _created_entry(attempt, entered):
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


def _created_entry(attempt: AttemptRecord, entered: datetime) -> bool:
    return entered in (attempt.moved_state_entered_at, attempt.request_state_entered_at)


def _resumptions(snapshot: Snapshot, session: SessionId, entered: datetime) -> int:
    return sum(
        1
        for attempt in snapshot.attempts
        if attempt.session == session
        and attempt.request_state_entered_at == entered
        and attempt.counts_against_budget
    )


def _resumable(
    snapshot: Snapshot, config: ProjectConfig, milestone: MilestoneSnapshot
) -> dict[TicketKey, AttemptState]:
    return {
        ticket.key: last.state
        for ticket, last in _interrupted(
            snapshot, milestone, _TICKET_SESSIONS, _RESUMED_AFTER, skip_held=True
        )
        if _may_run_again(snapshot, config, ticket, last)
    }


def _interrupted(
    snapshot: Snapshot,
    milestone: MilestoneSnapshot,
    situations: frozenset[Situation],
    states: frozenset[AttemptState],
    *,
    skip_held: bool,
) -> list[tuple[Ticket, AttemptRecord]]:
    held = {hold.ticket: hold.held_state_entered_at for hold in snapshot.holds}
    interrupted: list[tuple[Ticket, AttemptRecord]] = []
    for ticket in milestone.tickets:
        last = _latest_attempt(snapshot, ticket.key)
        if (
            ticket.state is WorkflowState.BEING_WORKED
            and not (skip_held and held.get(ticket.key) == ticket.state_entered_at)
            and last is not None
            and last.state in states
            and last.situation in situations
            and _created_entry(last, ticket.state_entered_at)
        ):
            interrupted.append((ticket, last))
    return interrupted


def _may_run_again(
    snapshot: Snapshot, config: ProjectConfig, ticket: Ticket, last: AttemptRecord
) -> bool:
    return (
        last.ended_at is not None
        and last.ended_at + config.retry_backoff <= snapshot.now
        and (
            last.state is AttemptState.USAGE_LIMITED
            or _resumptions(snapshot, last.session, ticket.state_entered_at) < config.auto_resume
        )
    )


def _latest_attempt(snapshot: Snapshot, ticket: TicketKey) -> AttemptRecord | None:
    history = [a for a in snapshot.attempts if a.session == SessionId(str(ticket))]
    return max(history, key=lambda a: a.number.number, default=None)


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
        details.append(f"wall time {_hms(snapshot.now - attempt.started_at)}")
    usage = attempt.output.usage
    counts = [n for n in (usage.input_tokens, usage.output_tokens) if n is not None]
    if counts:
        details.append(f"{sum(counts)} tokens")
    suffix = f" ({', '.join(details)})" if details else ""
    return f"{attempt.ticket} is in review{suffix}"


def _hms(duration: timedelta) -> str:
    minutes, seconds = divmod(int(duration.total_seconds()), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}"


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


def _publishing_held(snapshot: Snapshot, milestone: MilestoneSnapshot) -> bool:
    return any(hold.ticket == milestone.issue for hold in snapshot.holds)


def _publish(
    snapshot: Snapshot, config: ProjectConfig, milestone: MilestoneSnapshot
) -> StartSession:
    return _session(
        snapshot,
        config,
        milestone.key,
        None,
        Situation.PUBLISH_MILESTONE,
        rule="milestone.publish",
        reason=f"every ticket of {milestone.key} is delivered and no pull request is open",
        tracker_actions=(),
    )


def _finish(facts: MilestoneFacts) -> list[Action]:
    return [
        TrackerStep(
            rule="milestone.finish",
            reason=f"{ticket.key} is awaiting review and every pull request of "
            f"{facts.milestone.key} is merged",
            action=MoveTicket(ticket=ticket.key, transition=TransitionKey.FINISH),
        )
        for ticket in facts.tickets
        if ticket.state is WorkflowState.AWAITING_REVIEW
    ]


def _report(snapshot: Snapshot, milestone: MilestoneSnapshot) -> Notify:
    return Notify(
        rule="milestone.report",
        reason=f"every ticket of {milestone.key} is finished",
        event="milestone.done",
        severity=Severity.INFO,
        subject=f"{snapshot.project}:{milestone.key}",
        one_time=True,
    )


def _awaiting_human(snapshot: Snapshot, facts: MilestoneFacts) -> Notify:
    milestone = facts.milestone
    waiting = ", ".join(
        f"{ticket.key} {ticket.state.value}"
        for ticket in facts.tickets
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


def _resume(
    snapshot: Snapshot,
    config: ProjectConfig,
    facts: MilestoneFacts,
    ticket: TicketKey,
    after: AttemptState,
) -> StartSession:
    session = SessionId(str(ticket))
    attempt = sum(1 for a in snapshot.attempts if a.session == session)
    return _session(
        snapshot,
        config,
        facts.milestone.key,
        ticket,
        Situation.RESUME_TICKET,
        rule="ticket.resume",
        reason=f"{ticket} can be resumed: attempt {attempt} ended and the backoff passed",
        tracker_actions=(PostComment(issue=ticket, text="Resumed"),),
        counts_against_budget=after is not AttemptState.USAGE_LIMITED,
    )


def _review_round(
    snapshot: Snapshot,
    config: ProjectConfig,
    facts: MilestoneFacts,
    order: tuple[TicketKey, ...],
) -> StartSession | None:
    interrupted = {
        ticket.key: (ticket, last)
        for ticket, last in _interrupted(
            snapshot, facts.milestone, _REVIEW_ROUNDS, _ROUND_RUN_AGAIN_AFTER, skip_held=False
        )
    }
    if interrupted:
        # The first interrupted round in order blocks every other round, held, in its
        # backoff or with its budget spent; it alone can be run again.
        head = next(key for key in order if key in interrupted)
        ticket, last = interrupted[head]
        held = any(
            hold.ticket == head and hold.held_state_entered_at == ticket.state_entered_at
            for hold in snapshot.holds
        )
        if held or not _may_run_again(snapshot, config, ticket, last):
            return None
        return _address_again(snapshot, config, facts, head, last.number)
    waiting = {t.key for t in facts.tickets if t.state is WorkflowState.CHANGES_TO_ADDRESS}
    first = next((key for key in order if key in waiting), None)
    return None if first is None else _address_next(snapshot, config, facts, first)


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
            PostComment(issue=ticket, text="Addressing review"),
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
    ticket: TicketKey | None,
    situation: Situation,
    *,
    rule: str,
    reason: str,
    tracker_actions: tuple[TrackerAction, ...],
    counts_against_budget: bool = True,
) -> StartSession:
    session = (
        publish_session(snapshot.project, milestone) if ticket is None else SessionId(str(ticket))
    )
    attempt = Attempt(1 + sum(1 for a in snapshot.attempts if a.session == session))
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
