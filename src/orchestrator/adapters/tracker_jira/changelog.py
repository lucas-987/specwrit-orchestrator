"""The status changes of an issue: the entry time of its current status comes from them."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from orchestrator.adapters.tracker_jira.errors import Unusable
from orchestrator.adapters.tracker_jira.reads import API, Reader

PAGE = 100


@dataclass
class Changelog:
    """The status changes of an issue, read page by page: `recorded` entries are known of
    `total`."""

    key: str
    changes: list[datetime] = field(default_factory=list)
    recorded: int = 0
    total: int = 0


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


async def complete_changelog(read: Reader, log: Changelog) -> None:
    while log.recorded < log.total:
        page = await read(
            f"{API}/issue/{log.key}/changelog",
            params={"startAt": str(log.recorded), "maxResults": str(PAGE)},
        )
        values = page["values"]
        if not values:
            raise Unusable(f'the changelog of "{log.key}" ends before its {log.total} changes')
        log.changes += status_changes(values)
        log.recorded += len(values)
