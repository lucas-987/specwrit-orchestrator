"""The fields every log line about an attempt carries."""

from orchestrator.core.model.attempts import AttemptRecord
from orchestrator.core.model.values import ProjectId


def attempt_fields(event: str, project: ProjectId, attempt: AttemptRecord) -> dict[str, str]:
    return {
        "event": event,
        "project": str(project),
        "session": str(attempt.session),
        "attempt": str(attempt.attempt),
    }
