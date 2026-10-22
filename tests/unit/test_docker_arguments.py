from pathlib import Path

from orchestrator.adapters.engine_docker.arguments import run_arguments
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt, ProjectId, SessionId
from orchestrator.core.ports.engine import Container, ContainerRole, ContainerSpec, Mount

LABELS = [
    "--label",
    "specwrit-orchestrator.session=ALPHA-10",
    "--label",
    "specwrit-orchestrator.attempt=2",
    "--label",
    "specwrit-orchestrator.project=alpha",
    "--label",
    "specwrit-orchestrator.situation=resume_ticket",
    "--label",
    "specwrit-orchestrator.role=runner",
]


def container(role: ContainerRole = ContainerRole.RUNNER) -> Container:
    return Container(
        session=SessionId("ALPHA-10"),
        attempt=Attempt(2),
        project=ProjectId("alpha"),
        situation=Situation.RESUME_TICKET,
        role=role,
    )


def test_a_spec_with_every_option_becomes_one_argument_per_element() -> None:
    spec = ContainerSpec(
        container=container(),
        image="agent-runner:1",
        argv=("runner", "--prompt", "fix the build; rm -rf /"),
        mounts=(
            Mount(source="/srv/work", target="/work"),
            Mount(source="/srv/cache dir", target="/cache", read_only=True),
        ),
        env={"MODE": "ci", "GREETING": "hello world"},
        env_file=Path("/run/secrets/alpha.env"),
        user="1000:1000",
        network="sessions",
        cpus="1.5",
        memory="2g",
    )

    assert run_arguments(spec) == [
        "run",
        "-d",
        "--name",
        "runner-ALPHA-10",
        "--user",
        "1000:1000",
        "--network",
        "sessions",
        "-v",
        "/srv/work:/work",
        "-v",
        "/srv/cache dir:/cache:ro",
        "-e",
        "MODE=ci",
        "-e",
        "GREETING=hello world",
        "--env-file",
        "/run/secrets/alpha.env",
        "--cpus",
        "1.5",
        "--memory",
        "2g",
        *LABELS,
        "agent-runner:1",
        "runner",
        "--prompt",
        "fix the build; rm -rf /",
    ]


def test_a_spec_with_no_option_holds_only_the_name_the_labels_and_the_image() -> None:
    spec = ContainerSpec(container=container(), image="agent-runner:1", argv=())

    assert run_arguments(spec) == [
        "run",
        "-d",
        "--name",
        "runner-ALPHA-10",
        *LABELS,
        "agent-runner:1",
    ]


def test_the_name_and_the_role_label_follow_the_role_of_the_container() -> None:
    spec = ContainerSpec(
        container=container(ContainerRole.SIDECAR), image="dind", argv=("--tls=false",)
    )

    assert run_arguments(spec) == [
        "run",
        "-d",
        "--name",
        "sidecar-ALPHA-10",
        *LABELS[:-1],
        "specwrit-orchestrator.role=sidecar",
        "dind",
        "--tls=false",
    ]
