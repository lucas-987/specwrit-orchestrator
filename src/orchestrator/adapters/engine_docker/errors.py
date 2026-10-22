"""What the engine answers that the container engine port has no error for."""


class DockerError(Exception):
    """The common base of what the adapter reports, for a caller that handles them all."""


class CommandFailed(DockerError):
    def __init__(self, subcommand: str, code: int, stderr: str) -> None:
        super().__init__(f"docker {subcommand} failed with exit code {code}: {stderr}")
        self.code = code
        self.stderr = stderr


class UnrecognisedOutput(DockerError):
    def __init__(self, line: str) -> None:
        super().__init__(f"docker ps answered a line that is not a container: {line!r}")
