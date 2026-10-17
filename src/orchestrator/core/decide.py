"""One reconcile's decision, from a snapshot and the configuration.

The overlays come first: a paused, degraded or killed project starts nothing. Then each
milestone, in the order of its number, gets the action of its phase.
"""

from dataclasses import replace

from orchestrator.core.collection import collect
from orchestrator.core.decision import (
    Action,
    Decision,
    EndPause,
    MilestonePhase,
    Notify,
    PauseProject,
    Severity,
    TrackerStep,
)
from orchestrator.core.eligibility import dependency_order, failing_rules
from orchestrator.core.history import in_order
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
from orchestrator.core.watch import hold_orphans, release_holds, report_unknown
from orchestrator.core.workflow import TransitionKey, WorkflowState

_DELIVERED = frozenset((WorkflowState.AWAITING_REVIEW, WorkflowState.FINISHED))


def decide(snapshot: Snapshot, config: ProjectConfig) -> Decision:
    pause = snapshot.pause
    snapshot = _without_passed_pause(snapshot)
    failing = failing_rules(snapshot, config)
    actions: list[Action] = reapply(snapshot)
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
    actions += stop_at_timeout(snapshot, config)
    actions += collect(snapshot, config)
    actions += release_holds(snapshot)
    actions += hold_orphans(snapshot)
    actions += report_unknown(snapshot)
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
    for milestone in in_order(snapshot):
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
            interrupted = resumable(snapshot, config, milestone)
            resumed = next((key for key in order.tickets if key in interrupted), None)
            started = next((key for key in order.tickets if key in facts.startable), None)
            if slots > 0 and not facts.active and resumed is not None:
                slots -= 1
                actions.append(resume(snapshot, config, facts, resumed, interrupted[resumed]))
            elif slots > 0 and started is not None:
                slots -= 1
                actions += start(snapshot, config, facts, started)
        elif phase is MilestonePhase.ADDRESSING_REVIEW:
            if slots > 0 and not facts.active:
                round_ = review_round(snapshot, config, facts, order.tickets)
                if round_ is not None:
                    slots -= 1
                    actions.append(round_)
        elif phase is MilestonePhase.MERGED:
            actions += _finish(facts)
        elif phase is MilestonePhase.READY_TO_PUBLISH:
            if slots > 0 and not publishing_held(snapshot, milestone):
                slots -= 1
                actions.append(publish(snapshot, config, milestone))
        elif phase is MilestonePhase.DONE:
            actions.append(_report(snapshot, milestone))
        elif phase is MilestonePhase.AWAITING_HUMAN:
            actions.append(_awaiting_human(snapshot, facts))
    return Decision(actions=tuple(actions), phases=phases, failing_rules=failing)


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
