"""The service account of the tracker, read from the environment."""

from collections.abc import Mapping
from dataclasses import dataclass, field


class MissingCredential(Exception):
    """Names the variables that are unset or empty, never a value."""

    def __init__(self, variables: tuple[str, ...]) -> None:
        super().__init__(
            f"tracker credentials missing from the environment: {', '.join(variables)}"
        )
        self.variables = variables


@dataclass(frozen=True)
class Credentials:
    email: str
    token: str = field(repr=False)


def read_credentials(email_env: str, token_env: str, environ: Mapping[str, str]) -> Credentials:
    missing = tuple(name for name in (email_env, token_env) if not environ.get(name))
    if missing:
        raise MissingCredential(missing)
    return Credentials(environ[email_env], environ[token_env])
