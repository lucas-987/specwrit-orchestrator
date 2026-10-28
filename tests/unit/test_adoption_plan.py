import pytest

from orchestrator.core.model.attempts import AttemptRecord, AttemptState, Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId, TicketKey
from orchestrator.core.ports.engine import Container, ContainerRole, ListedContainer
from orchestrator.execution.adoption_plan import Adoptions, plan_adoption
from support.records import ALPHA, BETA, record

ALPHA_11 = TicketKey("ALPHA-11")
BEFORE_RUNNING = [AttemptState.REQUESTED, AttemptState.PREPARING, AttemptState.STARTING]
PAST_RUNNING = [
    AttemptState.COLLECTING,
    AttemptState.DELIVERED,
    AttemptState.HANDED_TO_HUMAN,
    AttemptState.AGENT_STOPPED,
    AttemptState.FAILED,
    AttemptState.TIMED_OUT,
    AttemptState.USAGE_LIMITED,
    AttemptState.CANCELLED,
]


def listed(
    session: str = "ALPHA-10",
    attempt: int = 1,
    role: ContainerRole = ContainerRole.RUNNER,
    project: ProjectId = ALPHA,
) -> ListedContainer:
    return ListedContainer(
        container=Container(
            session=SessionId(session),
            attempt=Attempt(attempt),
            project=project,
            situation=Situation.START_TICKET,
            role=role,
        ),
        image="agent-runner:2",
    )


def sidecar(session: str = "ALPHA-10", attempt: int = 1) -> ListedContainer:
    return listed(session, attempt, ContainerRole.SIDECAR)


def plan(listing: list[ListedContainer], *attempts: AttemptRecord) -> Adoptions:
    return plan_adoption(ALPHA, listing, attempts)


def test_nothing_listed_and_nothing_stored_plans_nothing() -> None:
    assert plan([]) == Adoptions()


def test_a_runner_of_a_running_attempt_is_adopted() -> None:
    running = record(1, state=AttemptState.RUNNING)

    assert plan([listed()], running) == Adoptions(adopt=(running,))


@pytest.mark.parametrize("state", BEFORE_RUNNING)
def test_a_runner_of_an_attempt_that_was_not_yet_running_is_adopted(state: AttemptState) -> None:
    started = record(1, state=state)

    assert plan([listed()], started) == Adoptions(adopt=(started,))


@pytest.mark.parametrize("state", PAST_RUNNING)
def test_a_runner_of_an_attempt_past_running_is_removed_and_not_adopted(
    state: AttemptState,
) -> None:
    ended = record(1, state=state)

    assert plan([listed()], ended) == Adoptions(remove_runners=(listed().container,))


def test_a_runner_is_matched_to_the_attempt_of_its_label() -> None:
    first = record(1, state=AttemptState.FAILED)
    second = record(2, state=AttemptState.RUNNING)

    assert plan([listed(attempt=2)], first, second) == Adoptions(adopt=(second,))


def test_a_runner_with_no_record_is_rebuilt() -> None:
    assert plan([listed(attempt=3)]) == Adoptions(rebuild=(listed(attempt=3),))


def test_a_runner_whose_attempt_has_no_record_but_whose_session_has_others_is_rebuilt() -> None:
    older = record(1, state=AttemptState.FAILED)

    assert plan([listed(attempt=2)], older) == Adoptions(rebuild=(listed(attempt=2),))


def test_a_running_attempt_with_no_runner_is_gone() -> None:
    running = record(1, state=AttemptState.RUNNING)

    assert plan([], running) == Adoptions(gone=(running,))


@pytest.mark.parametrize("state", BEFORE_RUNNING)
def test_an_attempt_that_was_not_yet_running_and_has_no_runner_is_interrupted(
    state: AttemptState,
) -> None:
    started = record(1, state=state)

    assert plan([], started) == Adoptions(interrupt=(started,))


@pytest.mark.parametrize("state", PAST_RUNNING)
def test_an_attempt_past_running_with_no_runner_is_left_alone(state: AttemptState) -> None:
    assert plan([], record(1, state=state)) == Adoptions()


def test_the_sidecar_of_an_adopted_attempt_is_kept() -> None:
    running = record(1, state=AttemptState.RUNNING)

    assert plan([listed(), sidecar()], running) == Adoptions(adopt=(running,))


def test_the_sidecar_of_a_rebuilt_attempt_is_kept() -> None:
    found = plan([listed(), sidecar()])

    assert found.stop_sidecars == ()


@pytest.mark.parametrize("state", [AttemptState.COLLECTING, AttemptState.FAILED])
def test_a_sidecar_of_an_attempt_past_running_is_stopped(state: AttemptState) -> None:
    ended = record(1, state=state)

    assert plan([sidecar()], ended) == Adoptions(stop_sidecars=(sidecar().container,))


def test_a_sidecar_with_no_record_and_no_runner_is_stopped() -> None:
    assert plan([sidecar()]) == Adoptions(stop_sidecars=(sidecar().container,))


def test_the_sidecar_of_an_interrupted_attempt_is_stopped() -> None:
    starting = record(1, state=AttemptState.STARTING)

    assert plan([sidecar()], starting) == Adoptions(
        interrupt=(starting,), stop_sidecars=(sidecar().container,)
    )


def test_the_sidecar_of_a_running_attempt_whose_runner_is_gone_is_stopped() -> None:
    running = record(1, state=AttemptState.RUNNING)

    assert plan([sidecar()], running) == Adoptions(
        gone=(running,), stop_sidecars=(sidecar().container,)
    )


def test_a_sidecar_of_an_older_attempt_is_stopped_beside_the_runner_of_the_running_one() -> None:
    old = record(1, state=AttemptState.FAILED)
    running = record(2, state=AttemptState.RUNNING)

    assert plan([listed(attempt=2), sidecar(attempt=1), sidecar(attempt=2)], old, running) == (
        Adoptions(adopt=(running,), stop_sidecars=(sidecar(attempt=1).container,))
    )


def test_a_container_of_another_project_and_its_role_are_ignored() -> None:
    foreign = listed("BETA-1", project=BETA)
    maintenance = listed("ALPHA-12", role=ContainerRole.MAINTENANCE)

    assert plan([foreign, maintenance]) == Adoptions()


def test_every_case_at_once_keeps_the_order_of_the_listing_and_of_the_store() -> None:
    adopted = record(1, state=AttemptState.RUNNING)
    removed = record(1, session=SessionId("ALPHA-11"), ticket=ALPHA_11, state=AttemptState.FAILED)
    gone = record(1, session=SessionId("ALPHA-12"), ticket=TicketKey("ALPHA-12"))
    interrupted = record(
        1,
        session=SessionId("ALPHA-13"),
        ticket=TicketKey("ALPHA-13"),
        state=AttemptState.PREPARING,
    )
    listing = [
        listed("ALPHA-11"),
        listed("ALPHA-10"),
        listed("ALPHA-14", attempt=2),
        sidecar("ALPHA-13"),
    ]

    assert plan(listing, adopted, removed, gone, interrupted) == Adoptions(
        adopt=(adopted,),
        rebuild=(listed("ALPHA-14", attempt=2),),
        interrupt=(interrupted,),
        gone=(gone,),
        remove_runners=(listed("ALPHA-11").container,),
        stop_sidecars=(sidecar("ALPHA-13").container,),
    )
