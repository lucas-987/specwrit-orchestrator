"""One reconcile's decision, from a snapshot and the configuration.

The overlays come first: a paused, degraded or killed project starts nothing. Then each
milestone, in the order of its number, gets the action of its phase; while the code host is
unknown, a milestone is neither published nor finished.
"""

from dataclasses import dataclass, replace
from datetime import datetime

from orchestrator.core.model.decision import (
    Action,
    Decision,
    EndPause,
    MilestonePhase,
    Notify,
    PauseProject,
    Severity,
    StartSession,
    TrackerStep,
)
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import MilestoneSnapshot, Snapshot
from orchestrator.core.model.tracker_actions import MoveTicket
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import DELIVERED_STATES, TransitionKey, WorkflowState
from orchestrator.core.rules.collection import collect
from orchestrator.core.rules.eligibility import dependency_order, failing_rules
from orchestrator.core.rules.history import in_order, live_sessions
from orchestrator.core.rules.milestone import MilestoneFacts, derive_phase, facts_of
from orchestrator.core.rules.reactions import stop_at_timeout
from orchestrator.core.rules.reapply import reapply
from orchestrator.core.rules.refusals import hold_refused_moves, tell_dropped_comments
from orchestrator.core.rules.starts import (
    pick_review_session_to_start,
    publish,
    publishing_held,
    resumable,
    resume,
    start,
)
from orchestrator.core.rules.watch import hold_orphans, release_holds, report_unknown


@dataclass(frozen=True, kw_only=True)
class _MilestoneContext:
    """What the phase of one milestone reads to decide its action."""

    snapshot: Snapshot
    config: ProjectConfig
    facts: MilestoneFacts
    order: tuple[TicketKey, ...]
    has_slot: bool


def decide(snapshot: Snapshot, config: ProjectConfig) -> Decision:
    snapshot, ended_pause = _without_passed_pause(snapshot)
    failing = failing_rules(snapshot, config)
    reapplied = reapply(snapshot, config)
    actions: list[Action] = [
        *reapplied,
        *_end_pause(ended_pause),
        *_report_failed_preconditions(snapshot),
        *stop_at_timeout(snapshot, config),
        *collect(snapshot, config),
        *release_holds(snapshot),
        *hold_refused_moves(snapshot, config, reapplied),
        *tell_dropped_comments(snapshot, reapplied),
        *hold_orphans(snapshot),
        *report_unknown(snapshot),
    ]
    stopped = _starts_nothing(snapshot, actions)
    slots = config.max_concurrent - len(live_sessions(snapshot))
    phases: dict[Milestone, MilestonePhase] = {}
    for milestone in in_order(snapshot):
        facts = facts_of(milestone, failing, snapshot.attempts)
        phase = derive_phase(facts)
        phases[milestone.key] = phase
        order = dependency_order(milestone)
        step: list[Action]
        if order.cycle:
            step = [_report_cycle(snapshot, milestone, order.cycle)]
        elif stopped:
            step = []
        else:
            context = _MilestoneContext(
                snapshot=snapshot,
                config=config,
                facts=facts,
                order=order.tickets,
                has_slot=slots > 0,
            )
            step = _act_on_phase(context, phase)
        actions += step
        # Starting a session is the only thing that takes a slot.
        slots -= sum(isinstance(action, StartSession) for action in step)
    return Decision(actions=tuple(actions), phases=phases, failing_rules=failing)


def _without_passed_pause(snapshot: Snapshot) -> tuple[Snapshot, datetime | None]:
    """The snapshot without its pause once the reset time has passed, and that reset time."""
    pause = snapshot.pause
    if pause is None or pause.until is None or pause.until > snapshot.now:
        return snapshot, None
    return replace(snapshot, pause=None), pause.until


def _end_pause(passed_until: datetime | None) -> list[Action]:
    if passed_until is None:
        return []
    return [
        EndPause(
            rule="project.resume",
            reason=f"the pause until {passed_until.isoformat()} has passed",
        )
    ]


def _starts_nothing(snapshot: Snapshot, actions: list[Action]) -> bool:
    return (
        snapshot.pause is not None
        or snapshot.kill_switch
        or not snapshot.preconditions.satisfied
        or snapshot.degraded is not None
        or any(isinstance(action, PauseProject) for action in actions)
    )


def _act_on_phase(context: _MilestoneContext, phase: MilestonePhase) -> list[Action]:
    match phase:
        case MilestonePhase.IMPLEMENTING:
            return _implement(context)
        case MilestonePhase.ADDRESSING_REVIEW:
            return _address_review(context)
        case MilestonePhase.MERGED:
            return _finish(context.facts) if context.snapshot.code_host_known else []
        case MilestonePhase.READY_TO_PUBLISH:
            return _publish(context) if context.snapshot.code_host_known else []
        case MilestonePhase.DONE:
            return [_report_done(context.snapshot, context.facts.milestone)]
        case MilestonePhase.AWAITING_HUMAN:
            return [_awaiting_human(context.snapshot, context.facts)]
        case MilestonePhase.IN_REVIEW | MilestonePhase.PUBLISHING | MilestonePhase.PLANNED:
            return []


def _implement(context: _MilestoneContext) -> list[Action]:
    if not context.has_slot:
        return []
    facts = context.facts
    resumable_tickets = resumable(context.snapshot, context.config, facts.milestone)
    to_resume = next((key for key in context.order if key in resumable_tickets), None)
    if not facts.active and to_resume is not None:
        return [
            resume(context.snapshot, context.config, facts, to_resume, resumable_tickets[to_resume])
        ]
    to_start = next((key for key in context.order if key in facts.startable), None)
    if to_start is not None:
        return start(context.snapshot, context.config, facts, to_start)
    return []


def _address_review(context: _MilestoneContext) -> list[Action]:
    if not context.has_slot or context.facts.active:
        return []
    session = pick_review_session_to_start(
        context.snapshot, context.config, context.facts, context.order
    )
    return [] if session is None else [session]


def _publish(context: _MilestoneContext) -> list[Action]:
    milestone = context.facts.milestone
    if not context.has_slot or publishing_held(context.snapshot, milestone):
        return []
    return [publish(context.snapshot, context.config, milestone)]


def _finish(facts: MilestoneFacts) -> list[Action]:
    return [
        TrackerStep(
            rule="milestone.finish",
            reason=f"{ticket.key} is awaiting review and every pull request of "
            f"{facts.milestone.key} is merged",
            action=MoveTicket(ticket=ticket.key, transition=TransitionKey.FINISH),
        )
        for ticket in facts.known_tickets
        if ticket.state is WorkflowState.AWAITING_REVIEW
    ]


def _report_done(snapshot: Snapshot, milestone: MilestoneSnapshot) -> Notify:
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
        for ticket in facts.known_tickets
        if ticket.state not in DELIVERED_STATES
    )
    return Notify(
        rule="milestone.awaiting_human",
        reason=f"{milestone.key} waits for the human: {waiting}",
        event="milestone.awaiting_human",
        severity=Severity.INFO,
        subject=f"{snapshot.project}:{milestone.key}",
        one_time=True,
    )


def _report_failed_preconditions(snapshot: Snapshot) -> list[Action]:
    return [
        _degraded(snapshot, name, f"precondition failed: {name}", "project.degraded")
        for name in snapshot.preconditions.failures
    ]


def _report_cycle(
    snapshot: Snapshot, milestone: MilestoneSnapshot, cycle: tuple[TicketKey, ...]
) -> Notify:
    tickets = ", ".join(str(key) for key in cycle)
    return _degraded(
        snapshot,
        f"dependency_cycle:{milestone.key}",
        f"{milestone.key} has a dependency cycle between {tickets}",
        "milestone.dependency_cycle",
    )


def _degraded(snapshot: Snapshot, name: str, reason: str, rule: str) -> Notify:
    return Notify(
        rule=rule,
        reason=reason,
        event="project.degraded",
        severity=Severity.CRITICAL,
        subject=f"{snapshot.project}:{name}",
        one_time=False,
    )
