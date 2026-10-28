import json
import logging
from dataclasses import replace

import pytest

from orchestrator.adapters.engine_docker.errors import UnrecognisedOutput
from orchestrator.adapters.engine_docker.listing import read_containers, read_listing
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import Container, ContainerRole, ListedContainer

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


def line(labels: dict[str, str], name: str = "runner-ALPHA-10", image: str | None = None) -> str:
    row = {"Names": name, "Labels": ",".join(f"{k}={v}" for k, v in labels.items())}
    if image is not None:
        row["Image"] = image
    return json.dumps(row)


def test_a_labelled_container_is_read_back_into_a_container() -> None:
    assert read_containers(line(OWN) + "\n") == [OWN_CONTAINER]


def test_the_listing_hands_the_image_of_each_container_with_its_labels() -> None:
    second = {**OWN, "specwrit-orchestrator.role": "sidecar"}

    listing = read_listing(
        line(OWN, image="agent-runner:2") + "\n" + line(second, "sidecar-ALPHA-10", "docker:dind")
    )

    assert listing == [
        ListedContainer(container=OWN_CONTAINER, image="agent-runner:2"),
        ListedContainer(
            container=replace(OWN_CONTAINER, role=ContainerRole.SIDECAR), image="docker:dind"
        ),
    ]


def test_a_row_with_no_image_column_is_listed_with_an_empty_image() -> None:
    assert read_listing(line(OWN)) == [ListedContainer(container=OWN_CONTAINER, image="")]


def test_a_container_of_ours_with_unreadable_labels_is_left_out_of_the_listing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken = {**OWN, "specwrit-orchestrator.attempt": "x"}

    with caplog.at_level(logging.WARNING):
        listing = read_listing(line(broken, "runner-ALPHA-10") + "\n" + line(OWN))

    assert listing == [ListedContainer(container=OWN_CONTAINER, image="")]
    assert [r.getMessage() for r in caplog.records] == [
        "container runner-ALPHA-10 left out: label specwrit-orchestrator.attempt is 'x'"
    ]


def test_every_line_is_read_and_blank_lines_are_ignored() -> None:
    second = {
        **OWN,
        "specwrit-orchestrator.session": "ALPHA-11",
        "specwrit-orchestrator.attempt": "1",
    }

    containers = read_containers(f"{line(OWN)}\n\n{line(second, 'runner-ALPHA-11')}\n")

    assert containers == [
        OWN_CONTAINER,
        replace(OWN_CONTAINER, session=SessionId("ALPHA-11"), attempt=Attempt(1)),
    ]


@pytest.mark.parametrize("situation", list(Situation))
@pytest.mark.parametrize("role", list(ContainerRole))
def test_every_situation_and_role_is_read_back(situation: Situation, role: ContainerRole) -> None:
    labels = {
        **OWN,
        "specwrit-orchestrator.situation": situation.value,
        "specwrit-orchestrator.role": role.value,
    }

    assert read_containers(line(labels)) == [replace(OWN_CONTAINER, situation=situation, role=role)]


def test_no_output_lists_no_container() -> None:
    assert read_containers("") == []


def test_a_container_without_the_session_label_is_not_ours_and_is_left_out_silently(
    caplog: pytest.LogCaptureFixture,
) -> None:
    foreign = {"com.example.team": "billing"}

    with caplog.at_level(logging.WARNING):
        assert read_containers(line(foreign, "billing-db") + "\n" + line({}, "bare")) == []

    assert caplog.records == []


def test_a_container_that_is_not_ours_does_not_hide_the_ones_after_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    foreign = line({"com.example.team": "billing"}, "billing-db")

    with caplog.at_level(logging.WARNING):
        containers = read_containers(f"{foreign}\n{line(OWN)}\n{foreign}\n")

    assert containers == [OWN_CONTAINER]
    assert caplog.records == []


def test_a_row_with_no_labels_column_is_not_ours_and_is_left_out_silently(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        assert read_containers(json.dumps({"Names": "x"}) + "\n") == []

    assert caplog.records == []


def test_a_row_of_ours_with_no_name_is_left_out_with_an_empty_name(
    caplog: pytest.LogCaptureFixture,
) -> None:
    row = json.dumps({"Labels": "specwrit-orchestrator.session=ALPHA-10"})

    with caplog.at_level(logging.WARNING):
        assert read_containers(row + "\n") == []

    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (
            logging.WARNING,
            "container  left out: label specwrit-orchestrator.attempt is missing",
        )
    ]


def test_a_label_value_holding_an_equal_sign_is_kept_whole(
    caplog: pytest.LogCaptureFixture,
) -> None:
    labels = {**OWN, "specwrit-orchestrator.project": "a=b"}

    with caplog.at_level(logging.WARNING):
        assert read_containers(line(labels, "runner-ALPHA-10")) == []

    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (
            logging.WARNING,
            "container runner-ALPHA-10 left out: label specwrit-orchestrator.project is 'a=b'",
        )
    ]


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


@pytest.mark.parametrize(
    "text",
    ["not json", "[1, 2]", '{"Labels": 3}'],
    ids=["not json", "not an object", "labels not text"],
)
def test_an_output_line_that_is_not_a_json_object_is_refused(text: str) -> None:
    with pytest.raises(UnrecognisedOutput) as caught:
        read_containers(text + "\n")

    assert str(caught.value) == f"docker ps answered a line that is not a container: {text!r}"
