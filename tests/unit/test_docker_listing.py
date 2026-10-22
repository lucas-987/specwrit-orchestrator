import json
import logging

import pytest

from orchestrator.adapters.engine_docker.errors import UnrecognisedOutput
from orchestrator.adapters.engine_docker.listing import read_containers
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import Container, ContainerRole

OWN = {
    "specwrit-orchestrator.session": "ALPHA-10",
    "specwrit-orchestrator.attempt": "2",
    "specwrit-orchestrator.project": "alpha",
    "specwrit-orchestrator.situation": "resume_ticket",
    "specwrit-orchestrator.role": "runner",
}
OWN_CONTAINER = Container(
    session=SessionId("ALPHA-10"),
    attempt=Attempt(2),
    project=ProjectId("alpha"),
    situation=Situation.RESUME_TICKET,
    role=ContainerRole.RUNNER,
)


def line(labels: dict[str, str], name: str = "runner-ALPHA-10") -> str:
    row = {"Names": name, "Labels": ",".join(f"{k}={v}" for k, v in labels.items())}
    return json.dumps(row)


def test_a_labelled_container_is_read_back_into_a_container() -> None:
    assert read_containers(line(OWN) + "\n") == [OWN_CONTAINER]


def test_every_line_is_read_and_blank_lines_are_ignored() -> None:
    second = {
        **OWN,
        "specwrit-orchestrator.session": "ALPHA-11",
        "specwrit-orchestrator.role": "sidecar",
        "specwrit-orchestrator.situation": "start_ticket",
        "specwrit-orchestrator.attempt": "1",
    }

    containers = read_containers(f"{line(OWN)}\n\n{line(second, 'sidecar-ALPHA-11')}\n")

    assert [(c.session, c.attempt, c.situation, c.role) for c in containers] == [
        (SessionId("ALPHA-10"), Attempt(2), Situation.RESUME_TICKET, ContainerRole.RUNNER),
        (SessionId("ALPHA-11"), Attempt(1), Situation.START_TICKET, ContainerRole.SIDECAR),
    ]


def test_no_output_lists_no_container() -> None:
    assert read_containers("") == []


def test_a_container_without_the_session_label_is_not_ours_and_is_left_out_silently(
    caplog: pytest.LogCaptureFixture,
) -> None:
    foreign = {"com.example.team": "billing"}

    with caplog.at_level(logging.WARNING):
        assert read_containers(line(foreign, "billing-db") + "\n" + line({}, "bare")) == []

    assert caplog.records == []


@pytest.mark.parametrize(
    ("label", "value", "reason"),
    [
        ("specwrit-orchestrator.attempt", None, "label specwrit-orchestrator.attempt is missing"),
        ("specwrit-orchestrator.project", None, "label specwrit-orchestrator.project is missing"),
        (
            "specwrit-orchestrator.situation",
            None,
            "label specwrit-orchestrator.situation is missing",
        ),
        ("specwrit-orchestrator.role", None, "label specwrit-orchestrator.role is missing"),
        ("specwrit-orchestrator.attempt", "two", "label specwrit-orchestrator.attempt is 'two'"),
        ("specwrit-orchestrator.attempt", "0", "label specwrit-orchestrator.attempt is '0'"),
        ("specwrit-orchestrator.role", "janitor", "label specwrit-orchestrator.role is 'janitor'"),
        (
            "specwrit-orchestrator.situation",
            "dance",
            "label specwrit-orchestrator.situation is 'dance'",
        ),
        ("specwrit-orchestrator.session", "a b", "label specwrit-orchestrator.session is 'a b'"),
        ("specwrit-orchestrator.project", "", "label specwrit-orchestrator.project is ''"),
    ],
    ids=[
        "attempt missing",
        "project missing",
        "situation missing",
        "role missing",
        "attempt not a number",
        "attempt zero",
        "unknown role",
        "unknown situation",
        "session malformed",
        "project empty",
    ],
)
def test_a_container_with_a_missing_or_malformed_label_is_left_out_and_logged(
    label: str, value: str | None, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    labels = {k: v for k, v in OWN.items() if k != label}
    if value is not None:
        labels[label] = value

    with caplog.at_level(logging.WARNING):
        containers = read_containers(line(labels, "runner-ALPHA-10") + "\n" + line(OWN))

    assert containers == [OWN_CONTAINER]
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.WARNING, f"container runner-ALPHA-10 left out: {reason}")
    ]


@pytest.mark.parametrize("text", ["not json", "[1, 2]"], ids=["not json", "not an object"])
def test_an_output_line_that_is_not_a_json_object_is_refused(text: str) -> None:
    with pytest.raises(UnrecognisedOutput) as caught:
        read_containers(text + "\n")

    assert str(caught.value) == f"docker ps answered a line that is not a container: {text!r}"
