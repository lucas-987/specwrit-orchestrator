"""The read-only token of the code host, read from the environment."""

from collections.abc import Mapping


class MissingToken(Exception):
    """Names the variable that is unset or empty, never a value."""

    def __init__(self, variable: str) -> None:
        super().__init__(f"code host token missing from the environment: {variable}")
        self.variable = variable


def read_token(token_env: str, environ: Mapping[str, str]) -> str:
    token = environ.get(token_env)
    if not token:
        raise MissingToken(token_env)
    return token
