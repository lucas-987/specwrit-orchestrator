"""The decision of a reconcile, as the command prints it."""

from orchestrator.core.model.decision import Decision
from orchestrator.core.model.values import ProjectId


def decision_report(decision_id: str, project: ProjectId, dry_run: bool, decision: Decision) -> str:
    suffix = " (dry run)" if dry_run else ""
    lines = [f"decision {decision_id} for {project}{suffix}"]
    lines += [
        f"milestone {milestone}: {phase.value}" for milestone, phase in decision.phases.items()
    ]
    lines += [f"action {action.rule}: {action.reason}" for action in decision.actions]
    if not decision.actions:
        lines.append("no action")
    return "\n".join(lines) + "\n"
