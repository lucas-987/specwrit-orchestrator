"""The status changes of an issue: the entry time of its current status and its status history
come from them."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from orchestrator.adapters.tracker_jira.errors import Unusable
from orchestrator.adapters.tracker_jira.reads import API, Reader
from orchestrator.adapters.tracker_jira.wire import ChangelogPage, History

PAGE = 100


@dataclass(frozen=True)
class StatusChange:
    """A move from the status named `source` to the one named `target`, at `at`; Jira may leave a
    name out."""

    at: datetime
    source: str | None
    target: str | None


@dataclass
class Changelog:
    """The status changes of an issue, read page by page: `recorded` entries are known of
    `total`."""

    key: str
    changes: list[StatusChange] = field(default_factory=list)
    recorded: int = 0
    total: int = 0


def status_changes(histories: Iterable[History]) -> list[StatusChange]:
    return [
        StatusChange(history.created, item.from_string, item.to_string)
        for history in histories
        for item in history.items
        if item.field == "status"
    ]


async def complete_changelog(read: Reader, log: Changelog) -> None:
    while log.recorded < log.total:
        page = await read(
            f"{API}/issue/{log.key}/changelog",
            ChangelogPage,
            params={"startAt": str(log.recorded), "maxResults": str(PAGE)},
        )
        values = page.values
        if not values:
            raise Unusable(f'the changelog of "{log.key}" ends before its {log.total} changes')
        log.changes += status_changes(values)
        log.recorded += len(values)
