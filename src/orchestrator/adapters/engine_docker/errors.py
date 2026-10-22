"""What the engine answers that the container engine port has no error for."""


class CommandFailed(Exception):
    def __init__(self, subcommand: str, code: int, stderr: str) -> None:
        super().__init__(f"docker {subcommand} failed with exit code {code}: {stderr}")
        self.code = code
        self.stderr = stderr


class UnrecognisedOutput(Exception):
    def __init__(self, line: str) -> None:
        super().__init__(f"docker ps answered a line that is not a container: {line!r}")
