"""How the Jira adapter reads: the API root and the callable that reads a path."""

from collections.abc import Awaitable, Mapping
from typing import Any, Protocol

API = "/rest/api/3"


class Reader(Protocol):
    def __call__(
        self,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        method: str = "GET",
        body: Any = None,
    ) -> Awaitable[Any]: ...
