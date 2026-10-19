from datetime import timedelta

import pytest

from orchestrator.core.model.attempts import AttemptState, StopCause
from orchestrator.core.model.decision import HoldTicket, Notify, RecordOutcome, Severity
from orchestrator.core.model.snapshot import HoldReason
from orchestrator.core.model.values import Attempt, SessionId, TicketKey
from orchestrator.core.rules.decide import decide
from support.configs import a_project_config
from support.histories import session_of_alpha_10
from support.snapshots import ENTERED, SnapshotBuilder

ALPHA_10 = TicketKey("ALPHA-10")


def cancelled() -> SnapshotBuilder:
    return (
        session_of_alpha_10()
        .ran_for(timedelta(hours=1))
        .collecting()
        .stopped_by(StopCause.OPERATOR)
    )


def cancelled_record() -> RecordOutcome:
    return RecordOutcome(
        rule="attempt.collect",
        reason="ALPHA-10-a1 ended cancelled",
        ticket=ALPHA_10,
        session=SessionId("ALPHA-10"),
        attempt=Attempt(1),
        outcome=AttemptState.CANCELLED,
        tracker_actions=(),
    )


def test_a_cancelled_session_holds_its_ticket_and_notifies_without_a_tracker_action() -> None:
    decision = decide(cancelled().build(), a_project_config())

    assert decision.actions == (
        cancelled_record(),
        HoldTicket(
            rule="ticket.hold",
            reason="ALPHA-10-a1 was cancelled by the operator",
            ticket=ALPHA_10,
            hold=HoldReason.CANCELLED,
            state_entered_at=ENTERED,
        ),
        Notify(
            rule="ticket.held",
            reason="cancelled",
            event="ticket.held",
            severity=Severity.WARNING,
            subject="alpha:ALPHA-10",
            one_time=False,
            message="ALPHA-10 is held: ALPHA-10-a1 was cancelled by the operator",
        ),
    )


def test_a_cancelled_ticket_is_not_resumed_once_held() -> None:
    held = (
        session_of_alpha_10()
        .ended(AttemptState.CANCELLED)
        .ended_ago(a_project_config().retry_backoff * 2)
        .ticket("ALPHA-10")
        .held(HoldReason.CANCELLED, ENTERED)
    )

    assert decide(held.build(), a_project_config()).actions == ()


@pytest.mark.parametrize(
    "exit_code",
    [0, 1, 137],
)
def test_the_operator_stop_wins_over_the_exit_code(exit_code: int) -> None:
    builder = cancelled().exit_code(exit_code)

    record, *_ = decide(builder.build(), a_project_config()).actions
    assert record == cancelled_record()
