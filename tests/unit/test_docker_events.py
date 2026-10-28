import json
import logging

import pytest

from orchestrator.adapters.engine_docker.errors import UnrecognisedOutput
from orchestrator.adapters.engine_docker.events import read_exit
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import RunnerExit

LABELS = {
    "specwrit-orchestrator.session": "ALPHA-10",
    "specwrit-orchestrator.attempt": "2",
    "specwrit-orchestrator.project": "alpha",
    "specwrit-orchestrator.situation": "resume_ticket",
    "specwrit-orchestrator.role": "runner",
}
EXIT = RunnerExit(session=SessionId("ALPHA-10"), attempt=Attempt(2), project=ProjectId("alpha"))


def event(labels: dict[str, str], name: str = "runner-ALPHA-10") -> str:
    attributes = {"exitCode": "3", "image": "agent-runner", "name": name, **labels}
    return json.dumps(
        {"Type": "container", "Action": "die", "Actor": {"ID": "abc", "Attributes": attributes}}
    )


def test_a_die_event_names_the_session_attempt_and_project_of_the_runner() -> None:
    assert read_exit(event(LABELS)) == EXIT


@pytest.mark.parametrize(
    ("label", "value", "reason"),
    [
        ("specwrit-orchestrator.session", None, "label specwrit-orchestrator.session is missing"),
        ("specwrit-orchestrator.attempt", None, "label specwrit-orchestrator.attempt is missing"),
        ("specwrit-orchestrator.project", None, "label specwrit-orchestrator.project is missing"),
        ("specwrit-orchestrator.attempt", "two", "label specwrit-orchestrator.attempt is 'two'"),
        ("specwrit-orchestrator.attempt", "0", "label specwrit-orchestrator.attempt is '0'"),
        ("specwrit-orchestrator.session", "a b", "label specwrit-orchestrator.session is 'a b'"),
        ("specwrit-orchestrator.project", "", "label specwrit-orchestrator.project is ''"),
    ],
    ids=[
        "session missing",
        "attempt missing",
        "project missing",
        "attempt not a number",
        "attempt zero",
        "session malformed",
        "project empty",
    ],
)
def test_an_event_with_a_missing_or_malformed_label_is_left_out_and_logged(
    label: str, value: str | None, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    labels = {k: v for k, v in LABELS.items() if k != label}
    if value is not None:
        labels[label] = value

    with caplog.at_level(logging.WARNING):
        found = read_exit(event(labels))

    assert found is None
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.WARNING, f"exit of container runner-ALPHA-10 left out: {reason}")
    ]


def test_an_event_without_a_container_name_is_logged_with_an_empty_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    attributes = {"specwrit-orchestrator.session": "ALPHA-10"}
    text = json.dumps({"Actor": {"Attributes": attributes}})

    with caplog.at_level(logging.WARNING):
        assert read_exit(text) is None

    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (
            logging.WARNING,
            "exit of container  left out: label specwrit-orchestrator.attempt is missing",
        )
    ]


@pytest.mark.parametrize(
    "text",
    ["not json", "[1, 2]", "{}", '{"Actor": 3}', '{"Actor": {"Attributes": {"a": 1}}}'],
    ids=["not json", "not an object", "no actor", "actor not an object", "attribute not text"],
)
def test_a_line_that_is_not_an_event_is_refused(text: str) -> None:
    with pytest.raises(UnrecognisedOutput) as caught:
        read_exit(text)

    assert str(caught.value) == f"docker events answered a line that is not an event: {text!r}"
