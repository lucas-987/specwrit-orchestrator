"""The active milestones of a Jira project: the epics that carry a milestone label, and their
tasks with the state, rank, entry time and blockers of each.

Reads, in order: the epics of the project; the field that holds the rank; the tasks of the
selected epics, with the first page of their changelog; the rest of the changelog of the tasks
of the active milestones; the blockers that are not among the tasks read.
"""

import re
from collections.abc import Awaitable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from orchestrator.adapters.tracker_jira.errors import BlockerWithoutMilestone, Unusable
from orchestrator.adapters.tracker_jira.scopes import AUTO, ProjectScope
from orchestrator.core.model.snapshot import Dependency, Ticket
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TrackerMapping, WorkflowState, normalise
from orchestrator.core.ports.tracker import TrackedMilestone

API = "/rest/api/3"
PAGE = 100
LEXORANK = "com.pyxis.greenhopper.jira:gh-lexo-rank"
TICKET_FIELDS = ["status", "issuelinks", "created", "parent"]
BLOCKER_FIELDS = ["status", "parent"]


class Reader(Protocol):
    def __call__(
        self,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        method: str = "GET",
        body: Any = None,
    ) -> Awaitable[Any]: ...


@dataclass
class _Read:
    """A task as the search answered, before its changelog is complete."""

    key: str
    epic: str
    status: str
    state: WorkflowState
    created: datetime
    rank: str
    blockers: list[str]
    changes: list[datetime] = field(default_factory=list)
    recorded: int = 0
    total: int = 0

    @property
    def entered_at(self) -> datetime:
        return max(self.changes, default=self.created)


async def read_milestones(
    read: Reader, project_key: str, scope: ProjectScope
) -> list[TrackedMilestone]:
    mapping = scope.mapping
    epics = await _epics(read, project_key, mapping)
    chosen = {
        key: milestone
        for key, milestone in epics.items()
        if scope.milestones == AUTO or milestone.text in scope.milestones
    }
    if not chosen:
        return []
    rank_field = await _rank_field(read)
    tasks = [
        _task(issue, rank_field, mapping)
        for issue in await _search(
            read,
            _tasks_jql(project_key, mapping, list(chosen)),
            [*TICKET_FIELDS, rank_field],
            expand="changelog",
        )
    ]
    by_epic = {key: [task for task in tasks if task.epic == key] for key in chosen}
    active = {
        key: found
        for key, found in by_epic.items()
        if scope.milestones != AUTO or _is_active([task.state for task in found])
    }
    for found in active.values():
        for task in found:
            await _complete_changelog(read, task)
    known = {task.key: (chosen[task.epic], task.state) for task in tasks}
    outside = await _blockers(read, active, known, epics, mapping)
    known.update(outside)
    return [
        TrackedMilestone(
            key=chosen[epic],
            issue=TicketKey(epic),
            tickets=tuple(_ticket(task, known) for task in found),
        )
        for epic, found in sorted(active.items(), key=lambda item: chosen[item[0]].number)
    ]


async def _epics(read: Reader, project_key: str, mapping: TrackerMapping) -> dict[str, Milestone]:
    jql = f"project = {_quote(project_key)} AND issuetype = {_quote(mapping.milestone_issue_type)}"
    epics: dict[str, Milestone] = {}
    for issue in await _search(read, jql, ["labels"]):
        milestone = _milestone(issue["fields"]["labels"], mapping.milestone_label)
        if milestone is not None:
            epics[issue["key"]] = milestone
    return epics


def _milestone(labels: Iterable[str], template: str) -> Milestone | None:
    before, _, after = template.partition("{n}")
    pattern = re.compile(f"{re.escape(before)}([0-9]+){re.escape(after)}")
    for label in labels:
        found = pattern.fullmatch(label)
        if found:
            return Milestone(f"M{found[1]}")
    return None


async def _rank_field(read: Reader) -> str:
    for known in await read(f"{API}/field"):
        if known.get("schema", {}).get("custom") == LEXORANK:
            return str(known["id"])
    raise Unusable("no rank field")


def _tasks_jql(project_key: str, mapping: TrackerMapping, epics: Sequence[str]) -> str:
    return (
        f"project = {_quote(project_key)} AND issuetype = {_quote(mapping.ticket_issue_type)}"
        f" AND parent in ({', '.join(epics)}) ORDER BY Rank ASC"
    )


async def _search(
    read: Reader, jql: str, fields: list[str], *, expand: str | None = None
) -> list[Any]:
    issues: list[Any] = []
    token = None
    while True:
        body = {
            "jql": jql,
            "fields": fields,
            "maxResults": PAGE,
            **({"expand": expand} if expand else {}),
            **({"nextPageToken": token} if token else {}),
        }
        answer = await read(f"{API}/search/jql", method="POST", body=body)
        issues += answer["issues"]
        token = answer.get("nextPageToken")
        if not token:
            return issues


def _task(issue: Any, rank_field: str, mapping: TrackerMapping) -> _Read:
    fields = issue["fields"]
    status = fields["status"]["name"]
    changelog = issue["changelog"]
    histories = changelog["histories"]
    links = fields["issuelinks"]
    rank = fields[rank_field]
    if not isinstance(rank, str):
        raise Unusable(f'no rank in "{rank_field}"')
    return _Read(
        key=issue["key"],
        epic=fields["parent"]["key"],
        status=status,
        state=mapping.translate(status),
        created=_instant(fields["created"]),
        rank=rank,
        blockers=_blockers_of(links, mapping.dependency_link),
        changes=_status_changes(histories),
        recorded=len(histories),
        total=changelog["total"],
    )


def _blockers_of(links: Iterable[Any], link_type: str) -> list[str]:
    """On an issue, the `Blocks` link whose other end is the inward issue says "is blocked by":
    that end is the blocker. The outward end is blocked by this issue. A blocker linked twice
    counts once."""
    return list(
        dict.fromkeys(
            link["inwardIssue"]["key"]
            for link in links
            if normalise(link["type"]["name"]) == normalise(link_type) and "inwardIssue" in link
        )
    )


def _status_changes(histories: Iterable[Any]) -> list[datetime]:
    return [
        _instant(history["created"])
        for history in histories
        for item in history["items"]
        if item["field"] == "status"
    ]


def _instant(text: Any) -> datetime:
    try:
        moment: datetime | None = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        moment = None
    if moment is None or moment.tzinfo is None:
        raise Unusable(f"no valid time in {text!r}")
    return moment.astimezone(UTC)


async def _complete_changelog(read: Reader, task: _Read) -> None:
    while task.recorded < task.total:
        page = await read(
            f"{API}/issue/{task.key}/changelog",
            params={"startAt": str(task.recorded), "maxResults": str(PAGE)},
        )
        values = page["values"]
        if not values:
            raise Unusable(f'the changelog of "{task.key}" ends before its {task.total} changes')
        task.changes += _status_changes(values)
        task.recorded += len(values)


def _is_active(states: Sequence[WorkflowState]) -> bool:
    """Not finished, with a ticket out of `not_ready`; a ticket of unknown state counts for
    neither."""
    known = [state for state in states if state is not WorkflowState.UNKNOWN]
    return any(state is not WorkflowState.NOT_READY for state in known) and any(
        state is not WorkflowState.FINISHED for state in known
    )


async def _blockers(
    read: Reader,
    active: Mapping[str, Sequence[_Read]],
    known: Mapping[str, tuple[Milestone, WorkflowState]],
    epics: Mapping[str, Milestone],
    mapping: TrackerMapping,
) -> dict[str, tuple[Milestone, WorkflowState]]:
    wanted = list(
        dict.fromkeys(
            blocker
            for found in active.values()
            for task in found
            for blocker in task.blockers
            if blocker not in known
        )
    )
    if not wanted:
        return {}
    answered = {
        issue["key"]: issue["fields"]
        for issue in await _search(read, f"key in ({', '.join(wanted)})", BLOCKER_FIELDS)
    }
    outside: dict[str, tuple[Milestone, WorkflowState]] = {}
    for key in wanted:
        fields = answered.get(key, {})
        epic = fields.get("parent", {}).get("key")
        if epic not in epics:
            raise BlockerWithoutMilestone(key)
        outside[key] = (epics[epic], mapping.translate(fields["status"]["name"]))
    return outside


def _ticket(task: _Read, known: Mapping[str, tuple[Milestone, WorkflowState]]) -> Ticket:
    return Ticket(
        key=TicketKey(task.key),
        state=task.state,
        status=task.status,
        dependencies=tuple(
            Dependency(key=TicketKey(blocker), milestone=known[blocker][0], state=known[blocker][1])
            for blocker in task.blockers
        ),
        rank=task.rank,
        state_entered_at=task.entered_at,
    )


def _quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'
