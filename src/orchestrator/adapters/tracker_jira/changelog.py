"""The status changes of an issue: the entry time of its current status comes from them."""

from collections.abc import Awaitable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Protocol

from orchestrator.adapters.tracker_jira.errors import Unusable

API = "/rest/api/3"
PAGE = 100


class Reader(Protocol):
    def __call__(
        self,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        method: str = "GET",
        body: Any = None,
    ) -> Awaitable[Any]: ...


class Changelog(Protocol):
    """An issue whose changelog is read page by page: `recorded` entries are known of `total`."""

    key: str
    changes: list[datetime]
    recorded: int
    total: int


def status_changes(histories: Iterable[Any]) -> list[datetime]:
    return [
        instant(history["created"])
        for history in histories
        for item in history["items"]
        if item["field"] == "status"
    ]


def instant(text: Any) -> datetime:
    try:
        moment: datetime | None = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        moment = None
    if moment is None or moment.tzinfo is None:
        raise Unusable(f"no valid time in {text!r}")
    return moment.astimezone(UTC)


async def complete_changelog(read: Reader, task: Changelog) -> None:
    while task.recorded < task.total:
        page = await read(
            f"{API}/issue/{task.key}/changelog",
            params={"startAt": str(task.recorded), "maxResults": str(PAGE)},
        )
        values = page["values"]
        if not values:
            raise Unusable(f'the changelog of "{task.key}" ends before its {task.total} changes')
        task.changes += status_changes(values)
        task.recorded += len(values)
