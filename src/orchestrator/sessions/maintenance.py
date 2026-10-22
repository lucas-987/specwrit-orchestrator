"""Running a maintenance step while an attempt is preparing, and keeping its output."""

from orchestrator.core.model.values import Attempt, SessionId
from orchestrator.core.ports.engine import ContainerEngine, ContainerSpec
from orchestrator.core.session.preparation import MaintenanceStep
from orchestrator.sessions.files import SessionFiles


class MaintenanceRunner:
    """Runs the step's container to its end, writes its output to the step's log under the
    attempt's directory, and answers its exit code."""

    def __init__(self, engine: ContainerEngine, files: SessionFiles) -> None:
        self._engine = engine
        self._files = files

    async def run(
        self, session: SessionId, attempt: Attempt, step: MaintenanceStep, spec: ContainerSpec
    ) -> int:
        run = await self._engine.run_maintenance(spec)
        self._files.write_maintenance_log(session, attempt, step.output_file, run.output)
        return run.code
