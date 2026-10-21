from datetime import UTC, datetime

import pytest

from orchestrator.core.model.attempts import (
    AttemptState,
    PublishingAttempt,
    Situation,
    TicketAttempt,
    TicketSituation,
)
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey

TICKET = TicketKey("ALPHA-10")
TICKET_SITUATIONS: list[TicketSituation] = [
    Situation.START_TICKET,
    Situation.RESUME_TICKET,
    Situation.ADDRESS_REVIEW,
]
REQUESTED_AT = datetime(2026, 1, 1, tzinfo=UTC)


def a_ticket_record(situation: TicketSituation) -> TicketAttempt:
    return TicketAttempt(
        session=SessionId(str(TICKET)),
        attempt=Attempt(1),
        ticket=TICKET,
        milestone=Milestone("M1"),
        situation=situation,
        state=AttemptState.REQUESTED,
        requested_at=REQUESTED_AT,
        profile="work",
        image="agent-runner",
        argv=("claude", "-p"),
    )


def a_publishing_record() -> PublishingAttempt:
    return PublishingAttempt(
        session=SessionId("alpha-m1-publish"),
        attempt=Attempt(1),
        milestone=Milestone("M1"),
        state=AttemptState.REQUESTED,
        requested_at=REQUESTED_AT,
        profile="work",
        image="agent-runner",
        argv=("claude", "-p"),
    )


@pytest.mark.parametrize("situation", TICKET_SITUATIONS)
def test_a_ticket_session_has_its_ticket_and_its_situation(situation: TicketSituation) -> None:
    record = a_ticket_record(situation)

    assert (record.ticket, record.situation) == (TICKET, situation)


def test_a_publishing_session_is_in_the_publish_situation_and_has_no_ticket() -> None:
    record = a_publishing_record()

    assert record.situation is Situation.PUBLISH_MILESTONE
    assert not hasattr(record, "ticket")
