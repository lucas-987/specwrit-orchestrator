"""The session steps `reconcile-once` builds from the configuration, run over fakes."""

from datetime import timedelta
from pathlib import Path

from orchestrator.config import load
from orchestrator.core.model.attempts import AttemptState, StopCause
from orchestrator.core.model.decision import StopSession
from orchestrator.core.model.values import Attempt, TicketKey
from orchestrator.core.ports.engine import ContainerRole
from orchestrator.execution.sessions import SessionSteps
from orchestrator.reconcile.command import session_steps
from support.fakes import FakeEngine, FakeStore, FakeTracker, Stopped
from support.reconcile_once import ALPHA, a_shell, config_file, fake_peers
from support.sessions import SESSION, a_start

GRACE = timedelta(seconds=90)

BOXED = """
[sessions]
stop_grace = "90s"

[runner.sidecar]
image = "docker:dind"

[runner.sidecar.readiness]
image = "agent-runner"
argv = ["docker", "info"]

[projects.alpha.runner.profiles.boxed]
image = "agent-runner"
sidecar = true
"""


def steps_of(
    tmp_path: Path, minimal_toml: str, engine: FakeEngine, extra: str = BOXED
) -> tuple[SessionSteps, FakeStore]:
    tracker = FakeTracker()
    tracker.add_issue(TicketKey("ALPHA-10"), "In Progress", tracker.now)
    store = FakeStore()
    config = load(config_file(tmp_path, minimal_toml, extra))
    shell = a_shell(fake_peers(tracker, engine))
    return session_steps(config, "alpha", shell, fake_peers(tracker, engine), store), store


async def test_a_started_session_is_followed_and_collected_with_its_output_kept_on_disk(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = FakeEngine(output=["first line", "second line"], exit_code=3)
    steps, store = steps_of(tmp_path, minimal_toml, engine)

    await steps.start(ALPHA, a_start(profile="work"))
    await steps.wait_until_collected()

    [attempt] = store.attempts(ALPHA)
    assert (attempt.state, attempt.exit_code) == (AttemptState.COLLECTING, 3)
    session_dir = tmp_path / "state" / "sessions" / "ALPHA-10-a1"
    assert (session_dir / "output.log").read_text(encoding="utf-8") == "first line\nsecond line\n"


async def test_a_collected_session_is_no_longer_followed(tmp_path: Path, minimal_toml: str) -> None:
    steps, _ = steps_of(tmp_path, minimal_toml, FakeEngine())

    await steps.start(ALPHA, a_start(profile="work"))
    await steps.wait_until_collected()

    assert steps._following == set()


async def test_the_sidecar_of_a_collected_session_is_stopped_after_the_configured_grace(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = FakeEngine()
    steps, _ = steps_of(tmp_path, minimal_toml, engine)

    await steps.start(ALPHA, a_start(profile="boxed"))
    await steps.wait_until_collected()

    assert engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]


async def test_the_sidecar_that_is_never_ready_is_stopped_after_the_configured_grace(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = FakeEngine(maintenance_exit_codes=[1] * 100)
    steps, store = steps_of(tmp_path, minimal_toml, engine)

    await steps.start(ALPHA, a_start(profile="boxed"))

    [attempt] = store.attempts(ALPHA)
    assert (attempt.state, attempt.outcome_reason) == (AttemptState.FAILED, "sidecar not ready")
    assert [spec.container.role for spec in engine.started] == [ContainerRole.SIDECAR]
    assert engine.stopped == [Stopped(SESSION, ContainerRole.SIDECAR, GRACE)]


async def test_a_runner_is_stopped_after_the_configured_grace(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = FakeEngine()
    steps, _ = steps_of(tmp_path, minimal_toml, engine)

    await steps.start(ALPHA, a_start(profile="work"))
    await steps.stop(
        ALPHA,
        StopSession(
            rule="session.timeout",
            reason="late",
            session=SESSION,
            attempt=Attempt(1),
            cause=StopCause.TIMEOUT,
        ),
    )
    await steps.wait_until_collected()

    assert engine.stopped == [Stopped(SESSION, ContainerRole.RUNNER, GRACE)]


async def test_a_session_does_not_start_while_a_container_the_project_requires_is_not_running(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = FakeEngine()
    steps, store = steps_of(
        tmp_path, minimal_toml, engine, '[preconditions]\ncontainers = ["registry"]\n'
    )

    await steps.start(ALPHA, a_start(profile="work"))

    [attempt] = store.attempts(ALPHA)
    assert (attempt.state, engine.started) == (AttemptState.FAILED, [])


async def test_a_maintenance_step_runs_in_its_own_container_and_keeps_its_output_on_disk(
    tmp_path: Path, minimal_toml: str
) -> None:
    engine = FakeEngine(maintenance_output="workspace reset")
    steps, _ = steps_of(
        tmp_path,
        minimal_toml,
        engine,
        '[projects.alpha.runner.maintenance.reset]\nimage = "tools"\nargv = ["reset"]\n',
    )

    await steps.start(ALPHA, a_start(profile="work", prepare=("reset",)))

    assert [(spec.image, spec.argv) for spec in engine.maintenance] == [("tools", ("reset",))]
    logs = sorted((tmp_path / "state" / "sessions" / "ALPHA-10-a1").iterdir())
    assert {log.name: log.read_text(encoding="utf-8") for log in logs} == {
        "reset.log": "workspace reset"
    }
