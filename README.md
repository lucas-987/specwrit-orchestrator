# specwrit-orchestrator

Runs an agent delivery pipeline unattended: a human writes tickets and reviews pull
requests; agents implement the tickets in disposable containers; the orchestrator decides
what runs, when, and whether it worked.

## Repository

Part of **specwrit-orchestrator**. Specification, milestones and design decisions:
[specwrit-orchestrator-spec](https://github.com/lucas-987/specwrit-orchestrator-spec).

| | |
|---|---|
| Role | The orchestrator daemon, its CLI, its service unit and its install script. |
| Stack | Python 3.12+ package and asyncio daemon |
| Related repositories | none |

Run `pip install -e ".[dev]"` before the verify command (`ruff check . && mypy --strict . && pytest`).
