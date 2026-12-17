"""The reconcile requests of the operator: kept in memory, bounded, read by their id."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Literal

from orchestrator.core.ports.store import DecisionEntry


class RequestStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True)
class RequestFailure:
    error: Literal["peer_unavailable", "reconcile_abandoned"]
    message: str


@dataclass
class ReconcileRequest:
    id: str
    project: str
    dry_run: bool
    status: RequestStatus = RequestStatus.QUEUED
    decision: DecisionEntry | None = None
    failure: RequestFailure | None = None


def _new_id() -> str:
    return str(uuid.uuid4())


def request_view(request: ReconcileRequest, redact: Callable[[str], str]) -> dict[str, Any]:
    """The request as `GET /v1/reconciles/{id}` answers it; `redact` cleans a failure message."""
    view: dict[str, Any] = {
        "id": request.id,
        "project": request.project,
        "dry_run": request.dry_run,
        "status": request.status.value,
    }
    if request.decision is not None:
        decision = request.decision.decision
        view["decision"] = {
            "id": request.decision.id,
            "dry_run": request.decision.dry_run,
            "milestones": [
                {"milestone": str(milestone), "phase": phase.value}
                for milestone, phase in decision.phases.items()
            ],
            "actions": [
                {"rule": action.rule, "reason": action.reason} for action in decision.actions
            ],
        }
    if request.failure is not None:
        view["error"] = {
            "error": request.failure.error,
            "message": redact(request.failure.message),
            "details": {},
        }
    return view


class RequestStore:
    """When the store holds more than `limit` requests, the oldest finished ones are dropped
    until it holds `limit`. A request that has not finished is never dropped, so the store can
    hold more than `limit` of them."""

    def __init__(self, limit: int, new_id: Callable[[], str] = _new_id) -> None:
        self._limit = limit
        self._new_id = new_id
        self._requests: dict[str, ReconcileRequest] = {}

    def submit(self, project: str, dry_run: bool) -> ReconcileRequest:
        """The request waiting for the same kind of reconcile of `project` if there is one,
        else a new queued request."""
        for waiting in self.queued():
            if waiting.project == project and waiting.dry_run == dry_run:
                return waiting
        request = ReconcileRequest(self._new_id(), project, dry_run)
        self._requests[request.id] = request
        self._drop_finished()
        return request

    def get(self, request_id: str) -> ReconcileRequest | None:
        return self._requests.get(request_id)

    def queued(self) -> list[ReconcileRequest]:
        """The requests not started yet, the oldest first."""
        return [r for r in self._requests.values() if r.status is RequestStatus.QUEUED]

    def start(self, request: ReconcileRequest) -> None:
        request.status = RequestStatus.RUNNING

    def succeed(self, request: ReconcileRequest, decision: DecisionEntry) -> None:
        request.status = RequestStatus.SUCCEEDED
        request.decision = decision

    def fail(self, request: ReconcileRequest, failure: RequestFailure) -> None:
        request.status = RequestStatus.FAILED
        request.failure = failure

    def _drop_finished(self) -> None:
        finished = [
            r.id
            for r in self._requests.values()
            if r.status in (RequestStatus.SUCCEEDED, RequestStatus.FAILED)
        ]
        for request_id in finished[: max(0, len(self._requests) - self._limit)]:
            del self._requests[request_id]
