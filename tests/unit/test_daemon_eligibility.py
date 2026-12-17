from datetime import UTC, datetime, timedelta

from orchestrator.core.model.decision import Decision, EligibilityRule
from orchestrator.core.model.values import ProjectId, TicketKey
from orchestrator.daemon.eligibility import EligibleSince

T0 = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
ALPHA = ProjectId("alpha")
BETA = ProjectId("beta")
ALPHA_10 = TicketKey("ALPHA-10")
ALPHA_11 = TicketKey("ALPHA-11")
BETA_1 = TicketKey("BETA-1")
BLOCKED = (EligibilityRule.CAPACITY,)


def decision(verdicts: dict[TicketKey, tuple[EligibilityRule, ...]] | None = None) -> Decision:
    return Decision(actions=(), phases={}, failing_rules=verdicts or {})


def test_nothing_is_known_before_the_first_reconcile() -> None:
    assert EligibleSince().of(ALPHA) == {}


def test_a_ticket_is_eligible_since_the_first_reconcile_that_found_it_so() -> None:
    seen = EligibleSince()
    seen.update(ALPHA, decision({ALPHA_10: ()}), T0)
    seen.update(ALPHA, decision({ALPHA_10: ()}), T0 + timedelta(minutes=3))

    assert seen.of(ALPHA) == {ALPHA_10: T0}


def test_a_ticket_that_fails_a_rule_is_not_eligible() -> None:
    seen = EligibleSince()

    seen.update(ALPHA, decision({ALPHA_10: BLOCKED, ALPHA_11: ()}), T0)

    assert seen.of(ALPHA) == {ALPHA_11: T0}


def test_a_ticket_that_stops_being_eligible_starts_again_when_it_is_again() -> None:
    seen = EligibleSince()
    seen.update(ALPHA, decision({ALPHA_10: ()}), T0)
    seen.update(ALPHA, decision({ALPHA_10: BLOCKED}), T0 + timedelta(minutes=3))

    seen.update(ALPHA, decision({ALPHA_10: ()}), T0 + timedelta(minutes=6))

    assert seen.of(ALPHA) == {ALPHA_10: T0 + timedelta(minutes=6)}


def test_a_ticket_the_decision_no_longer_mentions_is_forgotten() -> None:
    seen = EligibleSince()
    seen.update(ALPHA, decision({ALPHA_10: ()}), T0)

    seen.update(ALPHA, decision(), T0 + timedelta(minutes=3))

    assert seen.of(ALPHA) == {}


def test_each_project_keeps_its_own_tickets() -> None:
    seen = EligibleSince()
    seen.update(ALPHA, decision({ALPHA_10: ()}), T0)

    seen.update(BETA, decision({BETA_1: ()}), T0 + timedelta(minutes=1))

    assert (seen.of(ALPHA), seen.of(BETA)) == (
        {ALPHA_10: T0},
        {BETA_1: T0 + timedelta(minutes=1)},
    )


def test_what_was_read_does_not_change_with_the_next_update() -> None:
    seen = EligibleSince()
    seen.update(ALPHA, decision({ALPHA_10: ()}), T0)
    before = seen.of(ALPHA)

    seen.update(ALPHA, decision({ALPHA_10: (), ALPHA_11: ()}), T0 + timedelta(minutes=3))

    assert before == {ALPHA_10: T0}
