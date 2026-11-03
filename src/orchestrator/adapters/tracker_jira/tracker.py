"""The `Tracker` protocol over the Jira Cloud REST API v3."""

import asyncio
import base64
import random
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager, contextmanager
from urllib.parse import quote

import aiohttp
from pydantic import BaseModel, JsonValue, ValidationError

from orchestrator.adapters.http.breaker import CircuitBreaker
from orchestrator.adapters.http.client import PeerClient
from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.credentials import Credentials, read_credentials
from orchestrator.adapters.tracker_jira.errors import (
    AnswerLost,
    NoWorkflowScheme,
    UnconfiguredProject,
    UnexpectedAnswer,
    UnknownProject,
    UnrecognisedAnswer,
    Unusable,
)
from orchestrator.adapters.tracker_jira.issues import (
    issue_history,
    issue_state,
    move_issue,
    post_comment,
)
from orchestrator.adapters.tracker_jira.milestones import read_milestones
from orchestrator.adapters.tracker_jira.scopes import ProjectScope
from orchestrator.adapters.tracker_jira.wire import (
    IssueTypeStatuses,
    LinkTypes,
    Project,
    ProjectWithIssueTypes,
    SchemesOfProject,
    Workflow,
    Workflows,
    WorkflowsRequest,
    dump,
)
from orchestrator.adapters.validation import describe, parse
from orchestrator.config.model import Tracker as TrackerConfig
from orchestrator.core.model.tracker_actions import (
    IssueState,
    Moved,
    Posted,
    Refused,
    StatusEntry,
)
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TrackerMapping, TransitionKey
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.tracker import TrackedMilestone, Tracker, Transition

API = "/rest/api/3"
OK = 200
NOT_FOUND = 404
FORBIDDEN = 403


class JiraTracker(Tracker):
    """The workflow of one Jira project. The statuses and issue types come from the project, the
    transitions from the workflows its scheme assigns, the link types from the site. The
    milestones are those of the projects in `scopes`, by tracker project key.
    """

    def __init__(
        self, client: PeerClient, scopes: Mapping[str, ProjectScope] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._scopes = scopes or {}
        self._sleep = sleep

    async def statuses(self, project_key: str) -> Sequence[str]:
        with _recognised("statuses", project_key):
            issue_types = await self._project_read(
                project_key, f"{_project_path(project_key)}/statuses", list[IssueTypeStatuses]
            )
            return _unique(status.name for kind in issue_types for status in kind.statuses)

    async def issue_types(self, project_key: str) -> Sequence[str]:
        with _recognised("issue_types", project_key):
            project = await self._project(project_key, ProjectWithIssueTypes)
            return _unique(kind.name for kind in project.issue_types)

    async def link_types(self, project_key: str) -> Sequence[str]:
        with _recognised("link_types", project_key):
            # Link types belong to the site, not to a project.
            links = await self._read(f"{API}/issueLinkType", LinkTypes)
            return _unique(kind.name for kind in links.issue_link_types)

    async def transitions(self, project_key: str) -> Sequence[Transition] | None:
        """`None` when Jira answers 403 to the workflow definition: it is reserved to Jira
        administrators, which the service account is not meant to be. `move` still reads the
        transitions the issue offers."""
        with _recognised("transitions", project_key):
            project = await self._project(project_key, Project)
            try:
                return await self._workflow_transitions(project_key, project.id)
            except UnexpectedAnswer as refused:
                if refused.status == FORBIDDEN:
                    return None
                raise

    async def _workflow_transitions(self, project_key: str, project_id: str) -> list[Transition]:
        schemes = await self._read(
            f"{API}/workflowscheme/project", SchemesOfProject, params={"projectId": project_id}
        )
        if not schemes.values:
            raise NoWorkflowScheme(project_key)
        scheme = schemes.values[0].workflow_scheme
        names = _unique(
            name
            for name in [scheme.default_workflow, *scheme.issue_type_mappings.values()]
            if name is not None
        )
        if not names:
            raise NoWorkflowScheme(project_key)
        found = await self._read(
            f"{API}/workflows",
            Workflows,
            method="POST",
            body=WorkflowsRequest(workflowNames=names),
        )
        status_names = {status.status_reference: status.name for status in found.statuses}
        return list(
            dict.fromkeys(
                transition
                for workflow in found.workflows
                for transition in _workflow_transitions(workflow, status_names)
            )
        )

    async def milestones(self, project_key: str) -> Sequence[TrackedMilestone]:
        scope = self._scopes.get(project_key)
        if scope is None:
            raise UnconfiguredProject(project_key)
        with _recognised("milestones", project_key):
            return await read_milestones(self._read, project_key, scope)

    async def milestone(self, project_key: str, milestone: Milestone) -> TrackedMilestone | None:
        scope = self._scopes.get(project_key)
        if scope is None:
            raise UnconfiguredProject(project_key)
        with _recognised("milestone", project_key):
            found = await read_milestones(
                self._read,
                project_key,
                ProjectScope(scope.mapping, frozenset({milestone.text})),
                with_dependencies=False,
            )
            return next(iter(found), None)

    async def state_of(self, ticket: TicketKey) -> IssueState | Refused:
        with _recognised("state_of", ticket.text):
            return await issue_state(self._read, ticket.text, self._mapping_of(ticket))

    async def history_of(self, ticket: TicketKey) -> Sequence[StatusEntry] | Refused:
        with _recognised("history_of", ticket.text):
            return await issue_history(self._read, ticket.text, self._mapping_of(ticket))

    async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused:
        """Sent once: a lost answer raises `AnswerLost` and the caller reads the issue again."""
        with _recognised("move", ticket.text):
            return await move_issue(
                self._read, self._write, ticket.text, transition,
                self._mapping_of(ticket), self._sleep,
            )

    async def comment(self, issue: TicketKey, text: str) -> Posted | Refused:
        return await post_comment(self._write, issue.text, text)

    def _mapping_of(self, ticket: TicketKey) -> TrackerMapping:
        project_key = ticket.project
        scope = self._scopes.get(project_key)
        if scope is None:
            raise UnconfiguredProject(project_key)
        return scope.mapping

    async def _write(self, path: str, body: BaseModel, call: str) -> int:
        try:
            answer = await self._client.write(path, body=dump(body))
        except PeerUnavailable as unavailable:
            if unavailable.answer_lost:
                raise AnswerLost(call, unavailable.reason) from unavailable
            raise
        return answer.status

    async def _project[T](self, key: str, shape: type[T]) -> T:
        return await self._project_read(
            key, _project_path(key), shape, params={"expand": "issueTypes"}
        )

    async def _project_read[T](
        self, key: str, path: str, shape: type[T], params: Mapping[str, str] | None = None
    ) -> T:
        try:
            return await self._read(path, shape, params=params)
        except UnexpectedAnswer as refused:
            # Only the read of the project itself says the key is unknown: a 404 on the scheme or
            # the workflows is reported as it is.
            if refused.status == NOT_FOUND:
                raise UnknownProject(key, refused.messages) from refused
            raise

    async def _read[T](
        self,
        path: str,
        shape: type[T],
        *,
        params: Mapping[str, str] | None = None,
        method: str = "GET",
        body: BaseModel | None = None,
    ) -> T:
        answer = await self._client.read(path, params=params, method=method, body=dump(body))
        if answer.status != OK:
            raise UnexpectedAnswer(answer.status, _messages(answer.body))
        return parse(shape, answer.body)


@asynccontextmanager
async def open_tracker(
    config: TrackerConfig,
    environ: Mapping[str, str],
    *,
    clock: Clock,
    scopes: Mapping[str, ProjectScope] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    jitter: Callable[[], float] = random.random,
) -> AsyncIterator[JiraTracker]:
    """The tracker of `config`, authenticated as the service account whose e-mail and token the
    environment holds."""
    credentials = read_credentials(config.email_env, config.token_env, environ)
    headers = {
        "Accept": "application/json",
        "Authorization": _basic(credentials),
    }
    async with aiohttp.ClientSession(headers=headers) as session:
        client = PeerClient(
            "tracker",
            session=session,
            base_url=config.site.rstrip("/"),
            timeout=config.timeout.total_seconds(),
            retries=config.retries,
            breaker=CircuitBreaker(
                "tracker",
                failures=config.breaker.failures,
                cooldown=config.breaker.cooldown,
                clock=clock,
            ),
            clock=clock,
            sleep=sleep,
            jitter=jitter,
        )
        yield JiraTracker(client, scopes, sleep)


def _basic(credentials: Credentials) -> str:
    pair = f"{credentials.email}:{credentials.token}".encode()
    return "Basic " + base64.b64encode(pair).decode()


class _UnlistedStatus(Unusable):
    def __init__(self, reference: str, workflow: str) -> None:
        super().__init__(f'no status "{reference}" for workflow "{workflow}"')


@contextmanager
def _recognised(read: str, key: str) -> Iterator[None]:
    """Turns an answer that lacks what the read needs into `UnrecognisedAnswer`. Every shape read
    is confirmed by a recording of a real site; the workflow scheme and the workflow definition
    were recorded by a Jira administrator, since an ordinary account is refused them."""
    try:
        yield
    except Unusable as bad:
        raise UnrecognisedAnswer(f'{read} of "{key}"', str(bad)) from bad
    except ValidationError as bad:
        raise UnrecognisedAnswer(f'{read} of "{key}"', describe(bad)) from bad


def _project_path(key: str) -> str:
    return f"{API}/project/{quote(key, safe='')}"


def _unique(names: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(names))


def _messages(body: JsonValue) -> list[str]:
    if not isinstance(body, dict):
        return []
    messages, fields = body.get("errorMessages"), body.get("errors")
    texts = [
        *(messages if isinstance(messages, list) else []),
        *(fields.values() if isinstance(fields, dict) else []),
    ]
    return [text for text in texts if isinstance(text, str)]


def _workflow_transitions(
    workflow: Workflow, status_names: Mapping[str, str]
) -> Iterable[Transition]:
    """The initial transition, which creates an issue, has no source status and is left out; a
    global one is available from every status of the workflow but its target."""

    def name_of(reference: str) -> str:
        if reference not in status_names:
            raise _UnlistedStatus(reference, workflow.name)
        return status_names[reference]

    for transition in workflow.transitions:
        target = name_of(transition.to_status_reference)
        match transition.type:
            case "DIRECTED":
                sources = [name_of(link.from_status_reference) for link in transition.links]
            case "GLOBAL":
                every = (name_of(status.status_reference) for status in workflow.statuses)
                sources = [name for name in every if name != target]
            case _:
                continue
        for source in sources:
            yield Transition(transition.name, source, target)
