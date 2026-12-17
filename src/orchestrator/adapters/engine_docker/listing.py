"""The containers of `docker ps --format '{{json .}}'`, read back from their labels."""

import json
import logging
from collections.abc import Callable, Mapping

from pydantic import Field, ValidationError

from orchestrator.adapters.engine_docker import labels
from orchestrator.adapters.engine_docker.errors import UnrecognisedOutput
from orchestrator.adapters.validation import Wire, parse
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import Container, ContainerRole, ListedContainer

logger = logging.getLogger(__name__)


def read_containers(output: str) -> list[Container]:
    return [listed.container for listed in read_listing(output)]


def read_listing(output: str) -> list[ListedContainer]:
    """A container without the session label is not ours and is skipped silently; one of ours
    whose labels cannot be read is skipped and logged, so one bad container hides no other."""
    containers: list[ListedContainer] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        row = _row(line)
        container_labels = _labels(row.labels)
        if labels.SESSION not in container_labels:
            continue
        try:
            containers.append(
                ListedContainer(container=_container(container_labels), image=row.image)
            )
        except UnreadableLabel as error:
            logger.warning("container %s left out: %s", row.names, error)
    return containers


class UnreadableLabel(Exception):
    pass


def read_label[T](found: Mapping[str, str], key: str, parse: Callable[[str], T]) -> T:
    if key not in found:
        raise UnreadableLabel(f"label {key} is missing")
    try:
        return parse(found[key])
    except ValueError:
        raise UnreadableLabel(f"label {key} is {found[key]!r}") from None


class _Row(Wire):
    # A row without them is not one of ours.
    names: str = Field("", alias="Names")
    image: str = Field("", alias="Image")
    labels: str = Field("", alias="Labels")


def _row(line: str) -> _Row:
    try:
        return parse(_Row, json.loads(line))
    except (json.JSONDecodeError, ValidationError):
        raise UnrecognisedOutput(line) from None


def _labels(text: str) -> dict[str, str]:
    # `docker ps` joins the labels with commas and does not escape them: a value holding a
    # comma is cut. The values read here are identifiers and numbers, which hold none.
    pairs = (entry.partition("=") for entry in text.split(",") if entry)
    return {key: value for key, _, value in pairs}


def _container(found: Mapping[str, str]) -> Container:
    return Container(
        session=read_label(found, labels.SESSION, SessionId),
        attempt=read_label(found, labels.ATTEMPT, lambda text: Attempt(int(text))),
        project=read_label(found, labels.PROJECT, ProjectId),
        situation=read_label(found, labels.SITUATION, Situation),
        role=read_label(found, labels.ROLE, ContainerRole),
    )
