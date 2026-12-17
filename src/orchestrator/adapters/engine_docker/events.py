"""The runner exits of `docker events --format '{{json .}}'`, read back from the labels."""

import json
import logging

from pydantic import ValidationError

from orchestrator.adapters.engine_docker import labels
from orchestrator.adapters.engine_docker.errors import UnrecognisedOutput
from orchestrator.adapters.engine_docker.listing import UnreadableLabel, read_label
from orchestrator.adapters.validation import Wire, parse
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import RunnerExit

logger = logging.getLogger(__name__)


class _Actor(Wire):
    Attributes: dict[str, str]


class _Event(Wire):
    Actor: _Actor


def read_exit(line: str) -> RunnerExit | None:
    """The exit an event line reports; None, logged, when the labels of the runner cannot be
    read, so one bad container hides no other."""
    attributes = _event(line).Actor.Attributes
    try:
        return RunnerExit(
            session=read_label(attributes, labels.SESSION, SessionId),
            attempt=read_label(attributes, labels.ATTEMPT, lambda text: Attempt(int(text))),
            project=read_label(attributes, labels.PROJECT, ProjectId),
        )
    except UnreadableLabel as error:
        logger.warning("exit of container %s left out: %s", attributes.get("name", ""), error)
        return None


def _event(line: str) -> _Event:
    try:
        return parse(_Event, json.loads(line))
    except (json.JSONDecodeError, ValidationError):
        raise UnrecognisedOutput(line, command="docker events", expected="an event") from None
