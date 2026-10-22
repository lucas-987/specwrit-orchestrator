from dataclasses import replace
from pathlib import Path

import pytest

from orchestrator.config.model import Maintenance, Probe, Sidecar
from orchestrator.config.model import Mount as ConfiguredMount
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId
from orchestrator.core.ports.engine import Container, ContainerRole, ContainerSpec, Mount
from orchestrator.core.session.profiles import MissingValue
from orchestrator.sessions.specs import (
    IncompleteSidecar,
    maintenance_spec,
    probe_spec,
    runner_spec,
    sidecar_spec,
)
from support.sessions import PROBE, a_profile, a_request, a_runner, a_sidecar, a_start, with_sidecar


def container(role: ContainerRole) -> Container:
    return Container(
        session=SessionId("ALPHA-10"),
        attempt=Attempt(1),
        project=ProjectId("alpha"),
        situation=Situation.START_TICKET,
        role=role,
    )


def test_a_runner_with_every_option_gets_them_all_rendered() -> None:
    profile = a_profile(
        image="agent-runner:2",
        entrypoint="sh",
        user="0:0",
        workdir="{workspace}/milestones/alpha-{milestone_lower}",
        mounts=(
            ConfiguredMount(source="{workspace}", target="{workspace}"),
            ConfiguredMount(source="/cache/{project}", target="/cache", read_only=True),
        ),
        env={"DOCKER_HOST": "tcp://{sidecar}:2375", "TICKET": "{ticket}-{attempt}"},
        env_file=Path("/etc/orchestrator/runner.env"),
        network="sessions",
        cpus="1.5",
        memory="2g",
    )
    request = a_request(
        start=a_start(argv=("-c", "echo ALPHA-10")),
        profile=profile,
        runner=a_runner(network="agents"),
    )

    assert runner_spec(request) == ContainerSpec(
        container=container(ContainerRole.RUNNER),
        image="agent-runner:2",
        argv=("-c", "echo ALPHA-10"),
        mounts=(
            Mount(source="/var/lib/agents/workspace", target="/var/lib/agents/workspace"),
            Mount(source="/cache/alpha", target="/cache", read_only=True),
        ),
        env={"DOCKER_HOST": "tcp://sidecar-ALPHA-10:2375", "TICKET": "ALPHA-10-1"},
        env_file=Path("/etc/orchestrator/runner.env"),
        user="0:0",
        network="sessions",
        cpus="1.5",
        memory="2g",
        entrypoint="sh",
        workdir="/var/lib/agents/workspace/milestones/alpha-m2",
    )


def test_a_runner_of_a_minimal_profile_gets_only_its_image_and_its_argv() -> None:
    request = a_request(start=a_start(argv=("/implement-ticket", "ALPHA-10")))

    assert runner_spec(request) == ContainerSpec(
        container=container(ContainerRole.RUNNER),
        image="agent-runner",
        argv=("/implement-ticket", "ALPHA-10"),
    )


def test_a_runner_without_a_network_of_its_profile_joins_the_network_of_the_runners() -> None:
    request = a_request(runner=a_runner(network="agents"))

    assert runner_spec(request).network == "agents"


def test_the_network_of_the_profile_wins_over_the_network_of_the_runners() -> None:
    request = a_request(profile=a_profile(network="sessions"), runner=a_runner(network="agents"))

    assert runner_spec(request).network == "sessions"


def test_the_labels_come_from_the_attempt_and_the_situation_it_starts() -> None:
    request = a_request(
        start=a_start(
            session=SessionId("ALPHA-12"),
            attempt=Attempt(3),
            situation=Situation.RESUME_TICKET,
        )
    )

    assert runner_spec(request).container == Container(
        session=SessionId("ALPHA-12"),
        attempt=Attempt(3),
        project=ProjectId("alpha"),
        situation=Situation.RESUME_TICKET,
        role=ContainerRole.RUNNER,
    )


def test_a_publishing_session_renders_its_templates_without_a_ticket() -> None:
    request = a_request(
        start=a_start(
            ticket=None,
            session=SessionId("alpha-m2-publish"),
            situation=Situation.PUBLISH_MILESTONE,
            milestone=Milestone("M2"),
        ),
        profile=a_profile(env={"BRANCH": "milestone-{milestone_lower}", "PROJECT": "{project}"}),
    )

    assert dict(runner_spec(request).env) == {"BRANCH": "milestone-m2", "PROJECT": "alpha"}


def test_a_template_using_the_ticket_of_a_session_without_one_is_refused() -> None:
    request = a_request(start=a_start(ticket=None), profile=a_profile(env={"TICKET": "{ticket}"}))

    with pytest.raises(MissingValue) as refused:
        runner_spec(request)

    assert str(refused.value) == "no value for the placeholder {ticket}"


@pytest.mark.parametrize("privileged", [True, False], ids=["privileged", "not privileged"])
def test_a_sidecar_is_privileged_as_configured(privileged: bool) -> None:
    request = with_sidecar(a_request(), privileged=privileged)

    assert sidecar_spec(request) == ContainerSpec(
        container=container(ContainerRole.SIDECAR),
        image="docker:dind",
        argv=(),
        privileged=privileged,
    )


def test_the_environment_of_a_sidecar_is_rendered_with_its_own_name() -> None:
    request = with_sidecar(
        a_request(runner=a_runner(network="agents")),
        env={"DOCKER_TLS_CERTDIR": "", "ADVERTISE": "{sidecar}.{project}.{session}"},
    )

    spec = sidecar_spec(request)

    assert (dict(spec.env), spec.network) == (
        {"DOCKER_TLS_CERTDIR": "", "ADVERTISE": "sidecar-ALPHA-10.alpha.ALPHA-10"},
        "agents",
    )


def test_a_sidecar_joins_the_network_of_the_profile_that_asks_for_it() -> None:
    request = with_sidecar(a_request(profile=a_profile(network="sessions")))

    assert sidecar_spec(request).network == "sessions"


def test_the_probe_is_a_maintenance_container_of_the_readiness_image_on_the_network() -> None:
    probe = Probe(image="checker:1", argv=("check", "--host", "{sidecar}", "{session}"))
    request = with_sidecar(a_request(runner=a_runner(network="agents")), readiness=probe)

    assert probe_spec(request) == ContainerSpec(
        container=container(ContainerRole.MAINTENANCE),
        image="checker:1",
        argv=("check", "--host", "sidecar-ALPHA-10", "ALPHA-10"),
        network="agents",
    )


def test_a_sidecar_without_an_image_cannot_be_specified() -> None:
    request = replace(a_request(), runner=a_runner(sidecar=Sidecar(readiness=PROBE)))

    with pytest.raises(IncompleteSidecar) as refused:
        sidecar_spec(request)

    assert str(refused.value) == "runner.sidecar.image is required by a profile with a sidecar"
    assert refused.value.key == "runner.sidecar.image"


def test_a_sidecar_without_a_readiness_probe_cannot_be_probed() -> None:
    request = replace(a_request(), runner=a_runner(sidecar=a_sidecar(readiness=None)))

    with pytest.raises(IncompleteSidecar) as refused:
        probe_spec(request)

    assert str(refused.value) == "runner.sidecar.readiness is required by a profile with a sidecar"


def test_a_maintenance_step_with_every_option_gets_them_all_rendered() -> None:
    step = Maintenance(
        image="agent-runner:2",
        argv=("-c", "git -C {workspace}/code status # {ticket}"),
        entrypoint="sh",
        user="0:0",
        workdir="{workspace}/milestones/{project}-{milestone_lower}",
        mounts=(ConfiguredMount(source="{workspace}", target="{workspace}", read_only=True),),
        env={"TICKET": "{ticket}-{attempt}"},
        env_file=Path("/etc/orchestrator/maintenance.env"),
        network="steps",
        cpus="0.5",
        memory="512m",
    )

    assert maintenance_spec(a_request(runner=a_runner(network="agents")), step) == ContainerSpec(
        container=container(ContainerRole.MAINTENANCE),
        image="agent-runner:2",
        argv=("-c", "git -C /var/lib/agents/workspace/code status # ALPHA-10"),
        mounts=(
            Mount(
                source="/var/lib/agents/workspace",
                target="/var/lib/agents/workspace",
                read_only=True,
            ),
        ),
        env={"TICKET": "ALPHA-10-1"},
        env_file=Path("/etc/orchestrator/maintenance.env"),
        user="0:0",
        network="steps",
        cpus="0.5",
        memory="512m",
        entrypoint="sh",
        workdir="/var/lib/agents/workspace/milestones/alpha-m2",
    )


def test_a_minimal_maintenance_step_gets_only_its_image_and_its_argv() -> None:
    step = Maintenance(image="agent-runner", argv=("reset",))

    assert maintenance_spec(a_request(), step) == ContainerSpec(
        container=container(ContainerRole.MAINTENANCE),
        image="agent-runner",
        argv=("reset",),
    )


def test_a_maintenance_step_without_a_network_joins_the_network_of_the_runners() -> None:
    request = a_request(runner=a_runner(network="agents"))

    assert maintenance_spec(request, Maintenance(image="agent-runner")).network == "agents"


def test_a_maintenance_step_of_a_publishing_session_renders_without_a_ticket() -> None:
    request = a_request(start=a_start(ticket=None))
    step = Maintenance(image="agent-runner", argv=("reset", "{project}"))

    assert maintenance_spec(request, step).argv == ("reset", "alpha")
