"""The argument list of `docker run` for a container specification."""

from orchestrator.adapters.engine_docker import labels
from orchestrator.core.ports.engine import ContainerSpec, Mount, container_name


def run_arguments(spec: ContainerSpec) -> list[str]:
    container = spec.container
    arguments = ["run", "-d", "--name", container_name(container.session, container.role)]
    for flag, value in (("--user", spec.user), ("--network", spec.network)):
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
    for key, label in (
        (labels.SESSION, container.session),
        (labels.ATTEMPT, container.attempt),
        (labels.PROJECT, container.project),
        (labels.SITUATION, container.situation),
        (labels.ROLE, container.role),
    ):
        arguments += ["--label", f"{key}={label}"]
    return [*arguments, spec.image, *spec.argv]


def _volume(mount: Mount) -> str:
    return f"{mount.source}:{mount.target}" + (":ro" if mount.read_only else "")
