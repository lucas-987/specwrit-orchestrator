"""The running configuration and its reload from the file.

The file is the trust boundary: the running configuration changes only through `reload`, which
validates the whole candidate (against the tracker too), diffs it with the running one and
audits the result. A refused candidate leaves the running configuration untouched. An accepted
one replaces it, except that every key needing a restart keeps its running value and is
reported as pending until the next start.
"""

import dataclasses
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from orchestrator.config.diff import Change, Mode, diff
from orchestrator.config.effective import plain
from orchestrator.config.errors import ConfigError, Problem
from orchestrator.config.loader import load
from orchestrator.config.model import Config
from orchestrator.config.tracker_check import read_workflows, validate_against_workflows
from orchestrator.core.ports.tracker import Tracker

logger = logging.getLogger(__name__)

RELOAD = "RELOAD"


@dataclass(frozen=True)
class AuditRecord:
    """One row of the audit trail; `body` is plain data holding no secret value."""

    method: str
    result: str
    body: Mapping[str, Any]


class AuditLog(Protocol):
    def record(self, entry: AuditRecord) -> None: ...


@dataclass(frozen=True)
class Accepted:
    changes: tuple[Change, ...]
    pending: tuple[str, ...]


@dataclass(frozen=True)
class Refused:
    problems: tuple[Problem, ...]


type Outcome = Accepted | Refused


class RunningConfig:
    __slots__ = ("_config", "_pending")

    def __init__(self, config: Config) -> None:
        self._config = config
        self._pending: tuple[str, ...] = ()

    @property
    def config(self) -> Config:
        return self._config

    @property
    def pending(self) -> tuple[str, ...]:
        """The keys whose file value differs from the running one and waits for a restart."""
        return self._pending

    async def reload(
        self, path: str | os.PathLike[str], tracker: Tracker, audit: AuditLog
    ) -> Outcome:
        try:
            candidate = load(path)
        except ConfigError as error:
            return self._refuse(error.problems, audit)
        problems = validate_against_workflows(candidate, await read_workflows(candidate, tracker))
        if problems:
            return self._refuse(tuple(problems), audit)
        changes = diff(self._config, candidate)
        pending = tuple(change.key for change in changes if change.mode is Mode.RESTART)
        self._config = _hold(candidate, self._config, pending)
        self._pending = pending
        _announce(changes, pending, audit)
        return Accepted(changes, pending)

    def _refuse(self, problems: tuple[Problem, ...], audit: AuditLog) -> Refused:
        listed = [
            {"path": problem.path, "kind": str(problem.kind), "message": problem.message}
            for problem in problems
        ]
        audit.record(AuditRecord(RELOAD, "refused", {"problems": listed}))
        logger.error("config.refused", extra={"event": "config.refused", "problems": listed})
        return Refused(problems)


def _hold(candidate: Config, running: Config, keys: tuple[str, ...]) -> Config:
    held = candidate
    for key in keys:
        section, name = key.split(".")
        value = getattr(getattr(running, section), name)
        kept = dataclasses.replace(getattr(held, section), **{name: value})
        held = dataclasses.replace(held, **{section: kept})
    return held


def _announce(changes: tuple[Change, ...], pending: tuple[str, ...], audit: AuditLog) -> None:
    listed = [
        {"key": c.key, "old": plain(c.old), "new": plain(c.new), "mode": c.mode.value}
        for c in changes
    ]
    audit.record(AuditRecord(RELOAD, "accepted", {"changes": listed, "pending": list(pending)}))
    logger.info("config.reloaded", extra={"event": "config.reloaded", "changes": listed})
    if pending:
        logger.warning(
            "config.pending_restart",
            extra={
                "event": "config.pending_restart",
                "keys": list(pending),
                "changes": [change for change in listed if change["key"] in pending],
            },
        )
