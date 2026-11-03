"""The record of one session attempt, as the store holds it."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal

from orchestrator.core.model.output import ParsedOutput
from orchestrator.core.model.tracker_actions import TrackerAction
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey


class Situation(StrEnum):
    START_TICKET = "start_ticket"
    RESUME_TICKET = "resume_ticket"
    ADDRESS_REVIEW = "address_review"
    PUBLISH_MILESTONE = "publish_milestone"


TicketSituation = Literal[Situation.START_TICKET, Situation.RESUME_TICKET, Situation.ADDRESS_REVIEW]

TRANSITION_CONFIRMATION_PENDING = "transition_confirmation_pending"
TRANSITION_ACCEPTED_PENDING = "transition_accepted_pending"


class AttemptState(StrEnum):
    REQUESTED = "requested"
    PREPARING = "preparing"
    STARTING = "starting"
    RUNNING = "running"
    COLLECTING = "collecting"
    DELIVERED = "delivered"
    HANDED_TO_HUMAN = "handed_to_human"
    AGENT_STOPPED = "agent_stopped"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    USAGE_LIMITED = "usage_limited"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self not in _ACTIVE_STATES


_ACTIVE_STATES = frozenset(
    (
        AttemptState.REQUESTED,
        AttemptState.PREPARING,
        AttemptState.STARTING,
        AttemptState.RUNNING,
        AttemptState.COLLECTING,
    )
)


class StopCause(StrEnum):
    """Why a running session was stopped: the orchestrator at its timeout, or the operator."""

    TIMEOUT = "timeout"
    OPERATOR = "operator"


def publish_session(project: ProjectId, milestone: Milestone) -> SessionId:
    return SessionId(f"{project}-{milestone.lower}-publish")


@dataclass(frozen=True, kw_only=True)
class _AttemptRecord:
    """What every attempt record holds, whatever the session is for.

    `profile`, `image` and `argv` are what the session was started with. `container_id` and
    `sidecar_id` are set once the engine started them. `output` is what the parsers made of the
    session's output; the record's final message is `output.final_message`. `stop_cause` is set
    once the session was asked to stop, and is what the outcome reads at collection.
    """

    session: SessionId
    attempt: Attempt
    milestone: Milestone
    state: AttemptState
    requested_at: datetime
    profile: str
    image: str
    argv: tuple[str, ...]
    outcome_reason: str | None = None
    request_state_entered_at: datetime | None = None
    moved_state_entered_at: datetime | None = None
    pending_tracker_actions: tuple[TrackerAction, ...] = ()
    counts_against_budget: bool = True
    started_at: datetime | None = None
    ended_at: datetime | None = None
    exit_code: int | None = None
    container_id: str | None = None
    sidecar_id: str | None = None
    output: ParsedOutput | None = None
    stop_cause: StopCause | None = None

    @property
    def id(self) -> str:
        return f"{self.session}-a{self.attempt}"


@dataclass(frozen=True, kw_only=True)
class TicketAttempt(_AttemptRecord):
    """One row of the `attempt` table for a session that works on a ticket."""

    ticket: TicketKey
    situation: TicketSituation


@dataclass(frozen=True, kw_only=True)
class PublishingAttempt(_AttemptRecord):
    """One row of the `attempt` table for the publishing session of a milestone, which has no
    ticket."""

    @property
    def situation(self) -> Literal[Situation.PUBLISH_MILESTONE]:
        return Situation.PUBLISH_MILESTONE


# Matched on its class, so that a kind of session added later is handled where a match on
# the record is exhaustive, and nowhere by a guess from its fields.
AttemptRecord = TicketAttempt | PublishingAttempt
