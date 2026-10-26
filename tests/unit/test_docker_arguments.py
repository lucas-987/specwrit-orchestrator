from pathlib import Path

from orchestrator.adapters.engine_docker.arguments import maintenance_arguments, run_arguments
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
        "--rm",
        "--name",
        "sidecar-ALPHA-10",
        *LABELS[:-1],
        "specwrit-orchestrator.role=sidecar",
        "dind",
        "--tls=false",
    ]


def test_the_entrypoint_the_workdir_and_the_privilege_come_before_the_mounts() -> None:
    spec = ContainerSpec(
        container=container(),
        image="agent-runner:1",
        argv=("-c", "id"),
        mounts=(Mount(source="/srv/work", target="/work"),),
        network="sessions",
        entrypoint="sh",
        workdir="/work",
        privileged=True,
    )

    assert run_arguments(spec) == [
        "run",
        "-d",
        "--name",
        "runner-ALPHA-10",
        "--network",
        "sessions",
        "--privileged",
        "--entrypoint",
        "sh",
        "-w",
        "/work",
        "-v",
        "/srv/work:/work",
        *LABELS,
        "agent-runner:1",
        "-c",
        "id",
    ]


def test_a_sidecar_is_removed_by_the_engine_when_it_stops() -> None:
    spec = ContainerSpec(
        container=container(ContainerRole.SIDECAR),
        image="docker:dind",
        argv=(),
        env={"DOCKER_TLS_CERTDIR": ""},
        network="sessions",
        privileged=True,
    )

    assert run_arguments(spec) == [
        "run",
        "-d",
        "--rm",
        "--name",
        "sidecar-ALPHA-10",
        "--network",
        "sessions",
        "--privileged",
        "-e",
        "DOCKER_TLS_CERTDIR=",
        *LABELS[:-1],
        "specwrit-orchestrator.role=sidecar",
        "docker:dind",
    ]


def test_a_maintenance_container_runs_to_its_end_unnamed_and_unlabelled() -> None:
    spec = ContainerSpec(
        container=container(ContainerRole.MAINTENANCE),
        image="agent-runner",
        argv=("docker", "-H", "tcp://sidecar-ALPHA-10:2375", "info"),
        network="sessions",
    )

    assert maintenance_arguments(spec) == [
        "run",
        "--rm",
        "--network",
        "sessions",
        "agent-runner",
        "docker",
        "-H",
        "tcp://sidecar-ALPHA-10:2375",
        "info",
    ]


def test_a_maintenance_container_takes_every_run_option() -> None:
    spec = ContainerSpec(
        container=container(ContainerRole.MAINTENANCE),
        image="agent-runner",
        argv=("git", "status"),
        mounts=(Mount(source="/srv/work", target="/work", read_only=True),),
        env={"MODE": "ci"},
        env_file=Path("/run/secrets/alpha.env"),
        user="0:0",
        network="sessions",
        cpus="1",
        memory="1g",
        entrypoint="sh",
        workdir="/work",
        privileged=True,
    )

    assert maintenance_arguments(spec) == [
        "run",
        "--rm",
        "--user",
        "0:0",
        "--network",
        "sessions",
        "--privileged",
        "--entrypoint",
        "sh",
        "-w",
        "/work",
        "-v",
        "/srv/work:/work:ro",
        "-e",
        "MODE=ci",
        "--env-file",
        "/run/secrets/alpha.env",
        "--cpus",
        "1",
        "--memory",
        "1g",
        "agent-runner",
        "git",
        "status",
    ]
