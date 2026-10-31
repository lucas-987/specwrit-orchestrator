"""The active milestones of a Jira project: the epics that carry a milestone label, and their
tasks with the state, rank, entry time and blockers of each.

Reads, in order: the epics of the project; the field that holds the rank; the tasks of the
selected epics, with the first page of their changelog; the rest of the changelog of the tasks
of the active milestones; the blockers that are not among the tasks read.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from orchestrator.adapters.tracker_jira.changelog import (
    PAGE,
    Changelog,
    complete_changelog,
    status_changes,
)
from orchestrator.adapters.tracker_jira.errors import BlockerWithoutMilestone, Unusable
from orchestrator.adapters.tracker_jira.reads import API, Reader
from orchestrator.adapters.tracker_jira.scopes import AUTO, ProjectScope
from orchestrator.adapters.tracker_jira.wire import (
    BlockerPage,
    EpicPage,
    IssueLink,
    SearchPage,
    SearchRequest,
    SiteField,
    Task,
    TaskPage,
)
from orchestrator.core.model.snapshot import Dependency, Ticket
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TrackerMapping, WorkflowState, normalise
from orchestrator.core.ports.tracker import TrackedMilestone

LEXORANK = "com.pyxis.greenhopper.jira:gh-lexo-rank"
TICKET_FIELDS = ["status", "issuelinks", "created", "parent"]
BLOCKER_FIELDS = ["status", "parent"]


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
    log: Changelog

    @property
    def entered_at(self) -> datetime:
        return max((change.at for change in self.log.changes), default=self.created)


async def read_milestones(
    read: Reader, project_key: str, scope: ProjectScope, *, with_dependencies: bool = True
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
    pages = await _search(
        read,
        _tasks_jql(project_key, mapping, list(chosen)),
        [*TICKET_FIELDS, rank_field],
        TaskPage,
        expand="changelog",
    )
    tasks = [_task(issue, rank_field, mapping) for page in pages for issue in page.issues]
    by_epic = {key: [task for task in tasks if task.epic == key] for key in chosen}
    active = {
        key: found
        for key, found in by_epic.items()
        if scope.milestones != AUTO or _is_active([task.state for task in found])
    }
    for found in active.values():
        for task in found:
            await complete_changelog(read, task.log)
    known = {task.key: (chosen[task.epic], task.state) for task in tasks}
    if with_dependencies:
        outside = await _blockers(read, active, known, epics, mapping)
        known.update(outside)
    return [
        TrackedMilestone(
            key=chosen[epic],
            issue=TicketKey(epic),
            tickets=tuple(
                _ticket(task if with_dependencies else replace(task, blockers=[]), known)
                for task in found
            ),
        )
        for epic, found in sorted(active.items(), key=lambda item: chosen[item[0]].number)
    ]


async def _epics(read: Reader, project_key: str, mapping: TrackerMapping) -> dict[str, Milestone]:
    jql = f"project = {_quote(project_key)} AND issuetype = {_quote(mapping.milestone_issue_type)}"
    epics: dict[str, Milestone] = {}
    for page in await _search(read, jql, ["labels"], EpicPage):
        for issue in page.issues:
            milestone = _milestone(issue.fields.labels, mapping.milestone_label)
            if milestone is not None:
                epics[issue.key] = milestone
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
    for known in await read(f"{API}/field", list[SiteField]):
        if known.schema_ is not None and known.schema_.custom == LEXORANK:
            return known.id
    raise Unusable("no rank field")


def _tasks_jql(project_key: str, mapping: TrackerMapping, epics: Sequence[str]) -> str:
    return (
        f"project = {_quote(project_key)} AND issuetype = {_quote(mapping.ticket_issue_type)}"
        f" AND parent in ({', '.join(epics)}) ORDER BY Rank ASC"
    )


async def _search[P: SearchPage](
    read: Reader, jql: str, fields: list[str], page: type[P], *, expand: str | None = None
) -> list[P]:
    pages: list[P] = []
    token = None
    while True:
        request = SearchRequest(
            jql=jql, fields=fields, maxResults=PAGE, expand=expand, nextPageToken=token
        )
        answer = await read(f"{API}/search/jql", page, method="POST", body=request)
        pages.append(answer)
        token = answer.next_page_token
        if not token:
            return pages


def _task(issue: Task, rank_field: str, mapping: TrackerMapping) -> _Read:
    fields = issue.fields
    # The rank is not a listed field: its name is the site's.
    if rank_field not in (fields.model_extra or {}):
        raise Unusable(f'no "{rank_field}"')
    rank = (fields.model_extra or {})[rank_field]
    if not isinstance(rank, str):
        raise Unusable(f'no rank in "{rank_field}"')
    histories = issue.changelog.histories
    return _Read(
        key=issue.key,
        epic=fields.parent.key,
        status=fields.status.name,
        state=mapping.translate(fields.status.name),
        created=fields.created,
        rank=rank,
        blockers=_blockers_of(fields.issuelinks, mapping.dependency_link),
        log=Changelog(
            issue.key,
            status_changes(histories),
            recorded=len(histories),
            total=issue.changelog.total,
        ),
    )


def _blockers_of(links: Iterable[IssueLink], link_type: str) -> list[str]:
    """On an issue, the `Blocks` link whose other end is the inward issue says "is blocked by":
    that end is the blocker. The outward end is blocked by this issue. A blocker linked twice
    counts once."""
    return list(
        dict.fromkeys(
            link.inward_issue.key
            for link in links
            if link.inward_issue is not None and normalise(link.type.name) == normalise(link_type)
        )
    )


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
    pages = await _search(read, f"key in ({', '.join(wanted)})", BLOCKER_FIELDS, BlockerPage)
    answered = {issue.key: issue.fields for page in pages for issue in page.issues}
    outside: dict[str, tuple[Milestone, WorkflowState]] = {}
    for key in wanted:
        fields = answered.get(key)
        if fields is None or fields.parent is None or fields.parent.key not in epics:
            raise BlockerWithoutMilestone(key)
        if fields.status is None:
            raise Unusable('no "status"')
        outside[key] = (epics[fields.parent.key], mapping.translate(fields.status.name))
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
