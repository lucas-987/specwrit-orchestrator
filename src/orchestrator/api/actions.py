"""What the operator can ask of the daemon through the API; the daemon applies it."""

from typing import Protocol

from orchestrator.api.reconciles import ReconcileRequest


class ActionRefused(Exception):
    """The daemon does not apply the action: `status` and `code` are those of the answer."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Actions(Protocol):
    """Each action is applied by the daemon's loop between two reconciles and returns once it
    is; it raises `ActionRefused` when the daemon refuses it."""

    async def pause(self, project: str, reason: str | None) -> None: ...

    async def resume(self, project: str) -> None: ...

    async def stop(self, attempt: str) -> None: ...

    async def release(self, ticket: str) -> None: ...

    async def set_kill_switch(self, enabled: bool) -> None: ...

    def kill_switch(self) -> bool: ...

    def request_reconcile(self, project: str, dry_run: bool) -> ReconcileRequest:
        """Queues a reconcile of `project` and returns at once; the request already waiting for
        the same kind is returned instead. Raises `ActionRefused` for an unknown or disabled
        project."""
        ...

    def reconcile_request(self, request_id: str) -> ReconcileRequest:
        """Raises `ActionRefused` when the request is not known."""
        ...
