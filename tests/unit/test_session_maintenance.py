from dataclasses import dataclass
from pathlib import Path

import pytest

from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt
from orchestrator.core.ports.engine import (
    Container,
    ContainerRole,
    ContainerSpec,
    EngineUnavailable,
    MaintenanceRun,
)
from orchestrator.core.session.preparation import MaintenanceStep
from orchestrator.redaction import Redactor
from orchestrator.sessions.files import SessionFiles
from orchestrator.sessions.maintenance import MaintenanceRunner
from support.fakes import FakeEngine
from support.records import ALPHA, SESSION

STEP = MaintenanceStep("save-partial-state", "save-partial-state.log")
LOG = Path("sessions") / "ALPHA-10-a1" / "save-partial-state.log"
SPEC = ContainerSpec(
    container=Container(
        session=SESSION,
        attempt=Attempt(1),
        project=ALPHA,
        situation=Situation.START_TICKET,
        role=ContainerRole.MAINTENANCE,
    ),
    image="save-partial-state",
    argv=("save",),
)


def runner_over(
    engine: FakeEngine, state_dir: Path, secrets: frozenset[str] = frozenset()
) -> MaintenanceRunner:
    return MaintenanceRunner(engine, SessionFiles(state_dir, Redactor(secrets, ())))


@pytest.mark.parametrize("code", [0, 1], ids=["success", "failure"])
async def test_the_exit_code_is_answered_and_the_output_is_kept_in_the_step_log(
    tmp_path: Path, code: int
) -> None:
    engine = FakeEngine(maintenance_exit_codes=[code], maintenance_output="saved 2 files\n")

    answered = await runner_over(engine, tmp_path).run(SESSION, Attempt(1), STEP, SPEC)

    assert answered == code
    assert (tmp_path / LOG).read_text() == "saved 2 files\n"
    assert engine.maintenance == [SPEC]


async def test_a_step_that_printed_nothing_leaves_an_empty_log(tmp_path: Path) -> None:
    await runner_over(FakeEngine(), tmp_path).run(SESSION, Attempt(1), STEP, SPEC)

    assert (tmp_path / LOG).read_bytes() == b""


async def test_a_secret_in_the_output_of_a_step_is_written_redacted(tmp_path: Path) -> None:
    engine = FakeEngine(maintenance_output="token s3cret\n")

    await runner_over(engine, tmp_path, frozenset({"s3cret"})).run(SESSION, Attempt(1), STEP, SPEC)

    assert (tmp_path / LOG).read_text() == "token [redacted]\n"


@dataclass
class UnreachableEngine(FakeEngine):
    async def run_maintenance(self, spec: ContainerSpec) -> MaintenanceRun:
        raise EngineUnavailable("the engine went away")


async def test_an_engine_that_does_not_answer_is_reported_and_no_log_is_written(
    tmp_path: Path,
) -> None:
    with pytest.raises(EngineUnavailable, match="the engine went away"):
        await runner_over(UnreachableEngine(), tmp_path).run(SESSION, Attempt(1), STEP, SPEC)

    assert not (tmp_path / LOG).exists()
