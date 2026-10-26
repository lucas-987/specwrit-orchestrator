"""The container specifications of a session attempt, from its profile and the runner settings.

Every template is rendered from validated values only, so a value never adds an argument.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from orchestrator.config.model import Maintenance, Profile, Runner
from orchestrator.config.model import Mount as ConfiguredMount
from orchestrator.core.model.decision import StartSession
from orchestrator.core.model.values import ProjectId, SidecarName, WorkspacePath
from orchestrator.core.ports.engine import (
    Container,
    ContainerRole,
    ContainerSpec,
    Mount,
    container_name,
)
from orchestrator.core.session.profiles import Value, render, render_text


class IncompleteSidecar(ValueError):
    """A profile asks for a sidecar the runner settings do not describe."""

    def __init__(self, key: str) -> None:
        super().__init__(f"{key} is required by a profile with a sidecar")
        self.key = key


@dataclass(frozen=True, kw_only=True)
class StartRequest:
    """What starting an attempt takes: `profile` is the one `start` names, as the project's
    configuration resolves it."""

    start: StartSession
    project: ProjectId
    profile: Profile
    runner: Runner


def runner_spec(request: StartRequest) -> ContainerSpec:
    profile = request.profile
    values = _values(request)
    return ContainerSpec(
        container=_container(request, ContainerRole.RUNNER),
        image=profile.image,
        argv=request.start.argv,
        mounts=tuple(_mount(mount, values) for mount in profile.mounts),
        env=_env(profile.env, values),
        env_file=profile.env_file,
        user=profile.user,
        network=_network(request),
        cpus=profile.cpus,
        memory=profile.memory,
        entrypoint=profile.entrypoint,
        workdir=None if profile.workdir is None else render_text(profile.workdir, values),
    )


def maintenance_spec(request: StartRequest, step: Maintenance) -> ContainerSpec:
    values = _values(request)
    return ContainerSpec(
        container=_container(request, ContainerRole.MAINTENANCE),
        image=step.image,
        argv=tuple(render(step.argv, values)),
        mounts=tuple(_mount(mount, values) for mount in step.mounts),
        env=_env(step.env, values),
        env_file=step.env_file,
        user=step.user,
        network=step.network or request.runner.network,
        cpus=step.cpus,
        memory=step.memory,
        entrypoint=step.entrypoint,
        workdir=None if step.workdir is None else render_text(step.workdir, values),
    )


def sidecar_spec(request: StartRequest) -> ContainerSpec:
    sidecar = request.runner.sidecar
    if sidecar.image is None:
        raise IncompleteSidecar("runner.sidecar.image")
    return ContainerSpec(
        container=_container(request, ContainerRole.SIDECAR),
        image=sidecar.image,
        argv=(),
        env=_env(sidecar.env, _values(request)),
        network=_network(request),
        privileged=sidecar.privileged,
    )


def probe_spec(request: StartRequest) -> ContainerSpec:
    probe = request.runner.sidecar.readiness
    if probe is None:
        raise IncompleteSidecar("runner.sidecar.readiness")
    return ContainerSpec(
        container=_container(request, ContainerRole.MAINTENANCE),
        image=probe.image,
        argv=tuple(render(probe.argv, _values(request))),
        network=_network(request),
    )


def _container(request: StartRequest, role: ContainerRole) -> Container:
    start = request.start
    return Container(
        session=start.session,
        attempt=start.attempt,
        project=request.project,
        situation=start.situation,
        role=role,
    )


def _values(request: StartRequest) -> Mapping[str, Value]:
    start = request.start
    values: dict[str, Value] = {
        "project": request.project,
        "milestone": start.milestone,
        "session": start.session,
        "attempt": start.attempt,
        "workspace": WorkspacePath(str(request.runner.workspace)),
        "sidecar": SidecarName(container_name(start.session, ContainerRole.SIDECAR)),
    }
    if start.ticket is not None:
        values["ticket"] = start.ticket
    return values


def _network(request: StartRequest) -> str | None:
    return request.profile.network or request.runner.network


def _env(env: Mapping[str, str], values: Mapping[str, Value]) -> dict[str, str]:
    return {name: render_text(template, values) for name, template in env.items()}


def _mount(mount: ConfiguredMount, values: Mapping[str, Value]) -> Mount:
    return Mount(
        source=render_text(mount.source, values),
        target=render_text(mount.target, values),
        read_only=mount.read_only,
    )
