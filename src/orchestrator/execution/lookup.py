"""Finding an attempt in the store."""

from orchestrator.core.model.attempts import AttemptRecord
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.store import NoSuchAttempt, Store


def stored_attempt(
    store: Store, project: ProjectId, session: SessionId, attempt: Attempt
) -> AttemptRecord:
    for stored in store.attempts(project):
        if (stored.session, stored.attempt) == (session, attempt):
            return stored
    raise NoSuchAttempt(session, attempt)
