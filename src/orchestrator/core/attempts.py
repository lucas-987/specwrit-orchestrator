"""The record of one session attempt, as the store holds it."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from orchestrator.core.output import ParsedOutput
from orchestrator.core.tracker_actions import TrackerAction
from orchestrator.core.values import Attempt, Milestone, ProjectId, SessionId, TicketKey


class Situation(StrEnum):
    START_TICKET = "start_ticket"
    RESUME_TICKET = "resume_ticket"
    ADDRESS_REVIEW = "address_review"
    PUBLISH_MILESTONE = "publish_milestone"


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
        return self not in _ACTIVE


_ACTIVE = frozenset(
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


class InconsistentAttempt(ValueError):
    """The ticket of an attempt does not fit its situation: only a publishing session has none."""

    def __init__(self, attempt: str, situation: Situation, ticket: TicketKey | None) -> None:
        requirement = "has no ticket" if ticket is not None else "needs a ticket"
        super().__init__(f"{attempt}: a {situation.value} session {requirement}")
        self.attempt = attempt
        self.situation = situation
        self.ticket = ticket


@dataclass(frozen=True, kw_only=True)
class AttemptRecord:
    """One row of the `attempt` table.

    `ticket` is None for a publishing session. `output` is what the parsers made of the
    session's output; the record's final message is `output.final_message`. `stop_cause` is set
    once the session was asked to stop, and is what the outcome reads at collection.
    """

    session: SessionId
    attempt: Attempt
    ticket: TicketKey | None
    milestone: Milestone
    situation: Situation
    state: AttemptState
    requested_at: datetime
    outcome_reason: str | None = None
    request_state_entered_at: datetime | None = None
    moved_state_entered_at: datetime | None = None
    pending_tracker_actions: tuple[TrackerAction, ...] = ()
    counts_against_budget: bool = True
    started_at: datetime | None = None
    ended_at: datetime | None = None
    exit_code: int | None = None
    output: ParsedOutput | None = None
    stop_cause: StopCause | None = None

    def __post_init__(self) -> None:
        publishing = self.situation is Situation.PUBLISH_MILESTONE
        if publishing != (self.ticket is None):
            raise InconsistentAttempt(self.id, self.situation, self.ticket)

    @property
    def id(self) -> str:
        return f"{self.session}-a{self.attempt}"
