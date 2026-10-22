"""The argument lists of `docker run` for a container specification."""

from orchestrator.adapters.engine_docker import labels
from orchestrator.core.ports.engine import ContainerRole, ContainerSpec, Mount, container_name


def run_arguments(spec: ContainerSpec) -> list[str]:
    """A named, labelled, detached container; a sidecar is removed by the engine when it stops."""
    container = spec.container
    arguments = ["run", "-d"]
    if container.role is ContainerRole.SIDECAR:
        arguments.append("--rm")
    arguments += ["--name", container_name(container.session, container.role)]
    arguments += _options(spec)
    for key, label in (
        (labels.SESSION, container.session),
        (labels.ATTEMPT, container.attempt),
        (labels.PROJECT, container.project),
        (labels.SITUATION, container.situation),
        (labels.ROLE, container.role),
    ):
        arguments += ["--label", f"{key}={label}"]
    return [*arguments, spec.image, *spec.argv]


def maintenance_arguments(spec: ContainerSpec) -> list[str]:
    """A container run in the foreground and removed at its end; it is unnamed and unlabelled."""
    return ["run", "--rm", *_options(spec), spec.image, *spec.argv]


def _options(spec: ContainerSpec) -> list[str]:
    arguments: list[str] = []
    for flag, value in (("--user", spec.user), ("--network", spec.network)):
        if value is not None:
            arguments += [flag, value]
    if spec.privileged:
        arguments.append("--privileged")
    for flag, value in (("--entrypoint", spec.entrypoint), ("-w", spec.workdir)):
        if value is not None:
            arguments += [flag, value]
    for mount in spec.mounts:
        arguments += ["-v", _volume(mount)]
    for name, value in spec.env.items():
        arguments += ["-e", f"{name}={value}"]
    if spec.env_file is not None:
        arguments += ["--env-file", str(spec.env_file)]
    for flag, value in (("--cpus", spec.cpus), ("--memory", spec.memory)):
        if value is not None:
            arguments += [flag, value]
    return arguments


def _volume(mount: Mount) -> str:
    return f"{mount.source}:{mount.target}" + (":ro" if mount.read_only else "")
