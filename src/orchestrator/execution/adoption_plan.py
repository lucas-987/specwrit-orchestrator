"""What to do with each container and each unfinished attempt of a project found at start."""

from collections.abc import Sequence
from dataclasses import dataclass

from orchestrator.core.model.attempts import AttemptRecord, AttemptState
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import Container, ContainerRole, ListedContainer

_NOT_YET_RUNNING = frozenset(
    (AttemptState.REQUESTED, AttemptState.PREPARING, AttemptState.STARTING)
)

type _Key = tuple[SessionId, Attempt]


@dataclass(frozen=True, kw_only=True)
class Adoptions:
    """`adopt`: attempts whose runner is there, to follow (one not yet `running` is moved to it
    first). `rebuild`: runners to give a record. `interrupt`: attempts that never reached their
    runner. `gone`: running attempts whose runner was removed. `remove_runners`: runners of
    attempts past `running`. `stop_sidecars`: sidecars of attempts that will not be running."""

    adopt: tuple[AttemptRecord, ...] = ()
    rebuild: tuple[ListedContainer, ...] = ()
    interrupt: tuple[AttemptRecord, ...] = ()
    gone: tuple[AttemptRecord, ...] = ()
    remove_runners: tuple[Container, ...] = ()
    stop_sidecars: tuple[Container, ...] = ()


def plan_adoption(
    project: ProjectId, listing: Sequence[ListedContainer], attempts: Sequence[AttemptRecord]
) -> Adoptions:
    """A container is matched to its attempt by its session and attempt labels, the way the
    engine names it by its session and role. `listing` and `attempts` keep their order."""
    ours = [listed for listed in listing if listed.container.project == project]
    runners = _by_attempt(ours, ContainerRole.RUNNER)
    sidecars = _by_attempt(ours, ContainerRole.SIDECAR)
    stored = {(attempt.session, attempt.attempt): attempt for attempt in attempts}

    adopt: list[AttemptRecord] = []
    rebuild: list[ListedContainer] = []
    remove_runners: list[Container] = []
    for key, runner in runners.items():
        record = stored.get(key)
        if record is None:
            rebuild.append(runner)
        elif record.state is AttemptState.RUNNING or record.state in _NOT_YET_RUNNING:
            adopt.append(record)
        else:
            remove_runners.append(runner.container)

    interrupt = [
        record
        for key, record in stored.items()
        if key not in runners and record.state in _NOT_YET_RUNNING
    ]
    gone = [
        record
        for key, record in stored.items()
        if key not in runners and record.state is AttemptState.RUNNING
    ]
    followed = {(record.session, record.attempt) for record in adopt} | {
        (r.container.session, r.container.attempt) for r in rebuild
    }
    return Adoptions(
        adopt=tuple(adopt),
        rebuild=tuple(rebuild),
        interrupt=tuple(interrupt),
        gone=tuple(gone),
        remove_runners=tuple(remove_runners),
        stop_sidecars=tuple(
            sidecar.container for key, sidecar in sidecars.items() if key not in followed
        ),
    )


def _by_attempt(
    listing: Sequence[ListedContainer], role: ContainerRole
) -> dict[_Key, ListedContainer]:
    return {
        (listed.container.session, listed.container.attempt): listed
        for listed in listing
        if listed.container.role is role
    }
