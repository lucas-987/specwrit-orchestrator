"""Guards on the generator of the property tests: one that never reaches a row of the phase
table, or a kind of start, proves nothing about it."""

from hypothesis import HealthCheck, given, settings

from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.decision import MilestonePhase, StartSession
from orchestrator.core.model.workflow import WorkflowState
from orchestrator.core.rules.decide import decide
from support.generators import MAX_TICKETS, Scenario, scenarios

EXAMPLES = 500


def _explored() -> list[Scenario]:
    seen: list[Scenario] = []

    @settings(
        max_examples=EXAMPLES,
        derandomize=True,
        deadline=None,
        database=None,
        suppress_health_check=list(HealthCheck),
    )
    @given(scenarios())
    def collect(scenario: Scenario) -> None:
        seen.append(scenario)

    collect()
    return seen


def test_the_examples_reach_every_phase_of_the_table() -> None:
    reached = {
        phase
        for snapshot, config in _explored()
        for phase in decide(snapshot, config).phases.values()
    }

    assert reached == set(MilestonePhase)


def test_the_examples_start_every_kind_of_session() -> None:
    started = {
        action.situation
        for snapshot, config in _explored()
        for action in decide(snapshot, config).actions
        if isinstance(action, StartSession)
    }

    assert started == set(Situation)


def test_the_examples_span_the_sizes_and_states_of_a_snapshot() -> None:
    snapshots = [snapshot for snapshot, _ in _explored()]
    sizes = [len(milestone.tickets) for snapshot in snapshots for milestone in snapshot.milestones]
    states = {
        ticket.state
        for snapshot in snapshots
        for milestone in snapshot.milestones
        for ticket in milestone.tickets
    }

    assert {len(snapshot.milestones) for snapshot in snapshots} == {1, 2, 3}
    assert (min(sizes), max(sizes)) == (0, MAX_TICKETS)
    assert states == set(WorkflowState)
