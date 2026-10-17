from datetime import UTC, datetime

import pytest

from orchestrator.core.attempts import (
    AttemptRecord,
    AttemptState,
    InconsistentAttempt,
    Situation,
)
from orchestrator.core.values import Attempt, Milestone, SessionId, TicketKey

TICKET = TicketKey("ALPHA-10")
TICKET_SITUATIONS = [
    Situation.START_TICKET,
    Situation.RESUME_TICKET,
    Situation.ADDRESS_REVIEW,
]


def a_record(situation: Situation, ticket: TicketKey | None) -> AttemptRecord:
    return AttemptRecord(
        session=SessionId("alpha-m1-publish" if ticket is None else str(ticket)),
        attempt=Attempt(1),
        ticket=ticket,
        milestone=Milestone("M1"),
        situation=situation,
        state=AttemptState.REQUESTED,
        requested_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


@pytest.mark.parametrize("situation", TICKET_SITUATIONS)
def test_a_ticket_session_has_its_ticket(situation: Situation) -> None:
    assert a_record(situation, TICKET).ticket == TICKET


@pytest.mark.parametrize("situation", TICKET_SITUATIONS)
def test_a_ticket_session_without_a_ticket_is_refused(situation: Situation) -> None:
    same_session_and_attempt = a_record(Situation.PUBLISH_MILESTONE, None)

    with pytest.raises(InconsistentAttempt) as refused:
        a_record(situation, None)

    assert (refused.value.attempt, refused.value.situation, refused.value.ticket) == (
        same_session_and_attempt.id,
        situation,
        None,
    )


def test_a_publishing_session_has_no_ticket() -> None:
    assert a_record(Situation.PUBLISH_MILESTONE, None).ticket is None


def test_a_publishing_session_with_a_ticket_is_refused() -> None:
    same_session_and_attempt = a_record(Situation.START_TICKET, TICKET)

    with pytest.raises(InconsistentAttempt) as refused:
        a_record(Situation.PUBLISH_MILESTONE, TICKET)

    assert (refused.value.attempt, refused.value.situation, refused.value.ticket) == (
        same_session_and_attempt.id,
        Situation.PUBLISH_MILESTONE,
        TICKET,
    )
