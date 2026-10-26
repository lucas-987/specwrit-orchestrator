"""How the Jira adapter reads: the API root and the callable that reads a path."""

from collections.abc import Awaitable, Mapping
from typing import Protocol

from pydantic import BaseModel

API = "/rest/api/3"


class Reader(Protocol):
    """Reads `path` and validates the answer as `shape`; `body` is sent as JSON."""

    def __call__[T](
        self,
        path: str,
        shape: type[T],
        *,
        params: Mapping[str, str] | None = None,
        method: str = "GET",
        body: BaseModel | None = None,
    ) -> Awaitable[T]: ...
