"""Snapshots of a ticket that went through several attempts, in the words of the retry budget."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from orchestrator.core.model.attempts import AttemptState, Situation
from support.snapshots import ENTERED, REQUESTED_AGO, SnapshotBuilder, given

BEFORE_START = ENTERED - timedelta(days=1)


@dataclass(frozen=True)
class Past:
    """An attempt of ALPHA-10; `state` None means it has just exited with code 1."""

    situation: Situation
    requested_entered: datetime
    state: AttemptState | None = AttemptState.AGENT_STOPPED
    counts: bool = True
    ended_ago: timedelta = timedelta(0)
    requested_ago: timedelta = REQUESTED_AGO


FIRST = Past(Situation.START_TICKET, BEFORE_START)
RESUMED = Past(Situation.RESUME_TICKET, ENTERED)
RESUMED_IN_AN_EARLIER_ENTRY = Past(Situation.RESUME_TICKET, BEFORE_START)
JUST_FAILED = Past(Situation.RESUME_TICKET, ENTERED, state=None)


def worked(*attempts: Past) -> SnapshotBuilder:
    """ALPHA-10 entered `being_worked` at ENTERED and went through `attempts`, oldest first."""
    builder = given().milestone("M3").ticket("ALPHA-10").being_worked()
    for past in attempts:
        builder = (
            builder.attempt_of("ALPHA-10")
            .in_situation(past.situation)
            .requested_in_state_entered_at(past.requested_entered)
            .requested_ago(past.requested_ago)
        )
        if past.situation is Situation.START_TICKET or (
            past.situation is Situation.ADDRESS_REVIEW and past.requested_entered != ENTERED
        ):
            builder = builder.moved_to_state_entered_at(ENTERED)
        if not past.counts:
            builder = builder.not_counting_against_the_budget()
        if past.state is None:
            builder = builder.ran_for(timedelta(hours=1)).collecting().exit_code(1)
        else:
            builder = builder.ended(past.state).ended_ago(past.ended_ago)
    return builder


def session_of_alpha_10(situation: Situation = Situation.START_TICKET) -> SnapshotBuilder:
    """ALPHA-10 is being worked and its latest attempt, of `situation`, created that state entry."""
    builder = (
        given()
        .milestone("M3")
        .ticket("ALPHA-10")
        .being_worked()
        .attempt_of("ALPHA-10")
        .in_situation(situation)
    )
    if situation is Situation.START_TICKET:
        return builder.requested_in_state_entered_at(BEFORE_START).moved_to_state_entered_at(
            ENTERED
        )
    return builder.requested_in_state_entered_at(ENTERED)
