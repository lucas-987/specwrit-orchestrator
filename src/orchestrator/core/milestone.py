"""The phase of a milestone: the first row of the phase table that matches.

A row is a phase and the test that selects it. The rows above `implementing` belong to the
review and publication of the milestone and are added at the top of `_ROWS`.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from orchestrator.core.attempts import AttemptRecord, PublishingAttempt, Situation, TicketAttempt
from orchestrator.core.decision import MilestonePhase
from orchestrator.core.eligibility import EligibilityRule
from orchestrator.core.snapshot import MilestoneSnapshot, PullRequestState, Ticket
from orchestrator.core.values import SessionId, TicketKey
from orchestrator.core.workflow import WorkflowState

_DELIVERED = frozenset((WorkflowState.AWAITING_REVIEW, WorkflowState.FINISHED))

_PROJECT_WIDE_RULES = frozenset((EligibilityRule.PROJECT_RUNNING, EligibilityRule.CAPACITY))


@dataclass(frozen=True, kw_only=True)
class MilestoneFacts:
    """What the phase table reads: the milestone, the tickets that could start but for the
    project-wide rules, and the attempts of the milestone that are not ended."""

    milestone: MilestoneSnapshot
    startable: tuple[TicketKey, ...]
    active: tuple[AttemptRecord, ...]
    reviewing: frozenset[TicketKey]

    @property
    def known_tickets(self) -> tuple[Ticket, ...]:
        """The tickets the rules see: one in an unknown status is left out of every condition."""
        return tuple(
            ticket for ticket in self.milestone.tickets if ticket.state is not WorkflowState.UNKNOWN
        )


def facts_of(
    milestone: MilestoneSnapshot,
    failing: Mapping[TicketKey, tuple[EligibilityRule, ...]],
    attempts: Sequence[AttemptRecord],
) -> MilestoneFacts:
    latest = {
        attempt.session: attempt for attempt in sorted(attempts, key=lambda a: a.attempt.number)
    }
    return MilestoneFacts(
        milestone=milestone,
        startable=tuple(
            ticket.key
            for ticket in milestone.tickets
            if not set(failing[ticket.key]) - _PROJECT_WIDE_RULES
        ),
        active=tuple(
            attempt
            for attempt in attempts
            if attempt.milestone == milestone.key and not attempt.state.is_terminal
        ),
        reviewing=frozenset(
            ticket.key
            for ticket in milestone.tickets
            if SessionId(str(ticket.key)) in latest
            and latest[SessionId(str(ticket.key))].situation is Situation.ADDRESS_REVIEW
        ),
    )


def _is_done(facts: MilestoneFacts) -> bool:
    return bool(facts.known_tickets) and all(
        ticket.state is WorkflowState.FINISHED for ticket in facts.known_tickets
    )


def _is_merged(facts: MilestoneFacts) -> bool:
    pull_requests = facts.milestone.pull_requests
    return (
        bool(pull_requests)
        and all(pull_request.state is PullRequestState.MERGED for pull_request in pull_requests)
        and any(ticket.state is not WorkflowState.FINISHED for ticket in facts.known_tickets)
    )


def _is_addressing_review(facts: MilestoneFacts) -> bool:
    return _is_in_review(facts) and (
        any(ticket.state is WorkflowState.CHANGES_TO_ADDRESS for ticket in facts.known_tickets)
        or any(attempt.situation is Situation.ADDRESS_REVIEW for attempt in facts.active)
        or any(
            ticket.state is WorkflowState.BEING_WORKED and ticket.key in facts.reviewing
            for ticket in facts.known_tickets
        )
    )


def _is_in_review(facts: MilestoneFacts) -> bool:
    states = {pull_request.state for pull_request in facts.milestone.pull_requests}
    return PullRequestState.OPEN in states and PullRequestState.NONE not in states


def _is_publishing(facts: MilestoneFacts) -> bool:
    return any(isinstance(attempt, PublishingAttempt) for attempt in facts.active)


# An active ticket session keeps the milestone `implementing`: at most one session is active
# per milestone.
def _is_ready_to_publish(facts: MilestoneFacts) -> bool:
    return (
        bool(facts.known_tickets)
        and all(ticket.state in _DELIVERED for ticket in facts.known_tickets)
        and all(
            pull_request.state is not PullRequestState.OPEN
            for pull_request in facts.milestone.pull_requests
        )
        and not facts.active
    )


def _is_implementing(facts: MilestoneFacts) -> bool:
    return (
        any(ticket.state is WorkflowState.BEING_WORKED for ticket in facts.known_tickets)
        or any(isinstance(attempt, TicketAttempt) for attempt in facts.active)
        or bool(facts.startable)
    )


def _is_planned(facts: MilestoneFacts) -> bool:
    return all(ticket.state is WorkflowState.NOT_READY for ticket in facts.known_tickets)


# The catch-all row: whatever no row above selects waits for the human.
def _awaiting_human(facts: MilestoneFacts) -> bool:
    return True


# `planned` comes before `awaiting_human`: a milestone of `not_ready` tickets alone also
# matches the condition of `awaiting_human`, and the table means it to be `planned`.
_ROWS: tuple[tuple[MilestonePhase, Callable[[MilestoneFacts], bool]], ...] = (
    (MilestonePhase.DONE, _is_done),
    (MilestonePhase.MERGED, _is_merged),
    (MilestonePhase.ADDRESSING_REVIEW, _is_addressing_review),
    (MilestonePhase.IN_REVIEW, _is_in_review),
    (MilestonePhase.PUBLISHING, _is_publishing),
    (MilestonePhase.READY_TO_PUBLISH, _is_ready_to_publish),
    (MilestonePhase.IMPLEMENTING, _is_implementing),
    (MilestonePhase.PLANNED, _is_planned),
    (MilestonePhase.AWAITING_HUMAN, _awaiting_human),
)


def derive_phase(facts: MilestoneFacts) -> MilestonePhase:
    return next(phase for phase, matches in _ROWS if matches(facts))
