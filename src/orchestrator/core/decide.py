"""One reconcile's decision, from a snapshot and the configuration.

The overlays come first: a paused, degraded or killed project starts nothing. Then each
milestone, in the order of its number, gets the action of its phase.
"""

from dataclasses import dataclass, replace
from datetime import datetime

from orchestrator.core.collection import collect
from orchestrator.core.decision import (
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
from orchestrator.core.eligibility import dependency_order, failing_rules
from orchestrator.core.history import in_order, live_sessions
from orchestrator.core.milestone import MilestoneFacts, derive_phase, facts_of
from orchestrator.core.project_config import ProjectConfig
from orchestrator.core.reactions import stop_at_timeout
from orchestrator.core.reapply import reapply
from orchestrator.core.snapshot import MilestoneSnapshot, Snapshot
from orchestrator.core.starts import (
    publish,
    publishing_held,
    resumable,
    resume,
    review_round,
    start,
)
from orchestrator.core.tracker_actions import MoveTicket
from orchestrator.core.values import Milestone, TicketKey
from orchestrator.core.watch import hold_orphans, release_holds, report_unknown
from orchestrator.core.workflow import TransitionKey, WorkflowState

_DELIVERED = frozenset((WorkflowState.AWAITING_REVIEW, WorkflowState.FINISHED))


@dataclass(frozen=True, kw_only=True)
class _Turn:
    """What the phase of one milestone reads to decide its action."""

    snapshot: Snapshot
    config: ProjectConfig
    facts: MilestoneFacts
    order: tuple[TicketKey, ...]
    has_slot: bool


def decide(snapshot: Snapshot, config: ProjectConfig) -> Decision:
    snapshot, ended_pause = _without_passed_pause(snapshot)
    failing = failing_rules(snapshot, config)
    actions: list[Action] = [
        *reapply(snapshot),
        *_end_pause(ended_pause),
        *_report_failed_preconditions(snapshot),
        *stop_at_timeout(snapshot, config),
        *collect(snapshot, config),
        *release_holds(snapshot),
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
            turn = _Turn(
                snapshot=snapshot,
                config=config,
                facts=facts,
                order=order.tickets,
                has_slot=slots > 0,
            )
            step = _act_on_phase(turn, phase)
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
        or any(isinstance(action, PauseProject) for action in actions)
    )


def _act_on_phase(turn: _Turn, phase: MilestonePhase) -> list[Action]:
    match phase:
        case MilestonePhase.IMPLEMENTING:
            return _implement(turn)
        case MilestonePhase.ADDRESSING_REVIEW:
            return _address_review(turn)
        case MilestonePhase.MERGED:
            return _finish(turn.facts)
        case MilestonePhase.READY_TO_PUBLISH:
            return _publish(turn)
        case MilestonePhase.DONE:
            return [_report_done(turn.snapshot, turn.facts.milestone)]
        case MilestonePhase.AWAITING_HUMAN:
            return [_awaiting_human(turn.snapshot, turn.facts)]
        case MilestonePhase.IN_REVIEW | MilestonePhase.PUBLISHING | MilestonePhase.PLANNED:
            return []


def _implement(turn: _Turn) -> list[Action]:
    if not turn.has_slot:
        return []
    facts = turn.facts
    interrupted = resumable(turn.snapshot, turn.config, facts.milestone)
    resumed = next((key for key in turn.order if key in interrupted), None)
    if not facts.active and resumed is not None:
        return [resume(turn.snapshot, turn.config, facts, resumed, interrupted[resumed])]
    started = next((key for key in turn.order if key in facts.startable), None)
    if started is not None:
        return start(turn.snapshot, turn.config, facts, started)
    return []


def _address_review(turn: _Turn) -> list[Action]:
    if not turn.has_slot or turn.facts.active:
        return []
    round_ = review_round(turn.snapshot, turn.config, turn.facts, turn.order)
    return [] if round_ is None else [round_]


def _publish(turn: _Turn) -> list[Action]:
    milestone = turn.facts.milestone
    if not turn.has_slot or publishing_held(turn.snapshot, milestone):
        return []
    return [publish(turn.snapshot, turn.config, milestone)]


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
