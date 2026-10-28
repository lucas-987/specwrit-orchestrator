"""An attempt that changes state: saved, written to its history and logged together."""

import logging

from orchestrator.core.model.attempts import AttemptRecord, AttemptState
from orchestrator.core.model.values import ProjectId
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import Store

logger = logging.getLogger(__name__)


def save_and_log_transition(
    store: Store,
    clock: Clock,
    project: ProjectId,
    attempt: AttemptRecord,
    reason: str,
    previous: AttemptState | None,
    *,
    rebuilt: bool = False,
) -> AttemptRecord:
    """Saves `attempt`, appends its new state to its history and logs `session.transition`;
    `previous` is None for the first state. A `rebuilt` record is new and keeps the number of
    the container it was rebuilt from."""
    if rebuilt:
        store.save_rebuilt_attempt(project, attempt)
    else:
        store.save_attempt(project, attempt)
    store.record_transition(attempt.session, attempt.attempt, attempt.state, clock.now(), reason)
    logger.info(
        "session.transition",
        extra={
            "event": "session.transition",
            "project": str(project),
            "session": str(attempt.session),
            "attempt": str(attempt.attempt),
            "from": None if previous is None else previous.value,
            "to": attempt.state.value,
            "reason": reason,
        },
    )
    return attempt
