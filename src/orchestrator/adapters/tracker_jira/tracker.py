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
from typing import Any
from urllib.parse import quote

import aiohttp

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
from orchestrator.adapters.tracker_jira.issues import issue_state, move_issue, post_comment
from orchestrator.adapters.tracker_jira.milestones import read_milestones
from orchestrator.adapters.tracker_jira.scopes import ProjectScope
from orchestrator.config.model import Tracker as TrackerConfig
from orchestrator.core.model.tracker_actions import IssueState, Moved, Posted, Refused
from orchestrator.core.model.values import TicketKey
from orchestrator.core.model.workflow import TrackerMapping, TransitionKey
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.tracker import TrackedMilestone, Tracker, Transition

API = "/rest/api/3"
OK = 200
NOT_FOUND = 404


class JiraTracker(Tracker):
    """The workflow of one Jira project. The statuses and issue types come from the project, the
    transitions from the workflows its scheme assigns, the link types from the site. The
    milestones are those of the projects in `scopes`, by tracker project key.
    """

    def __init__(
        self, client: PeerClient, scopes: Mapping[str, ProjectScope] | None = None
    ) -> None:
        self._client = client
        self._scopes = scopes or {}

    async def statuses(self, project_key: str) -> Sequence[str]:
        with _recognised("statuses", project_key):
            issue_types = await self._project_read(
                project_key, f"{_project_path(project_key)}/statuses"
            )
            return _unique(status["name"] for kind in issue_types for status in kind["statuses"])

    async def issue_types(self, project_key: str) -> Sequence[str]:
        with _recognised("issue_types", project_key):
            project = await self._project(project_key)
            return _unique(kind["name"] for kind in project["issueTypes"])

    async def link_types(self, project_key: str) -> Sequence[str]:
        with _recognised("link_types", project_key):
            # Link types belong to the site, not to a project.
            links = await self._read(f"{API}/issueLinkType")
            return _unique(kind["name"] for kind in links["issueLinkTypes"])

    async def transitions(self, project_key: str) -> Sequence[Transition]:
        with _recognised("transitions", project_key):
            project = await self._project(project_key)
            schemes = await self._read(
                f"{API}/workflowscheme/project", params={"projectId": project["id"]}
            )
            if not schemes["values"]:
                raise NoWorkflowScheme(project_key)
            scheme = schemes["values"][0]["workflowScheme"]
            # Both fields are optional in a scheme, and may be null: a scheme may map only some
            # issue types.
            names = _unique(
                name
                for name in [
                    scheme.get("defaultWorkflow"),
                    *scheme.get("issueTypeMappings", {}).values(),
                ]
                if isinstance(name, str)
            )
            if not names:
                raise NoWorkflowScheme(project_key)
            found = await self._read(
                f"{API}/workflows", method="POST", body={"workflowNames": names}
            )
            status_names = {
                status["statusReference"]: status["name"] for status in found["statuses"]
            }
            return list(
                dict.fromkeys(
                    transition
                    for workflow in found["workflows"]
                    for transition in _workflow_transitions(workflow, status_names)
                )
            )

    async def milestones(self, project_key: str) -> Sequence[TrackedMilestone]:
        scope = self._scopes.get(project_key)
        if scope is None:
            raise UnconfiguredProject(project_key)
        with _recognised("milestones", project_key):
            return await read_milestones(self._read, project_key, scope)

    async def state_of(self, ticket: TicketKey) -> IssueState | Refused:
        with _recognised("state_of", ticket.text):
            return await issue_state(self._read, ticket.text, self._mapping_of(ticket))

    async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused:
        """Sent once: a lost answer raises `AnswerLost` and the caller reads the issue again."""
        with _recognised("move", ticket.text):
            return await move_issue(
                self._read, self._write, ticket.text, transition, self._mapping_of(ticket)
            )

    async def comment(self, issue: TicketKey, text: str) -> Posted | Refused:
        return await post_comment(self._write, issue.text, text)

    def _mapping_of(self, ticket: TicketKey) -> TrackerMapping:
        project_key = ticket.project
        scope = self._scopes.get(project_key)
        if scope is None:
            raise UnconfiguredProject(project_key)
        return scope.mapping

    async def _write(self, path: str, body: Any, call: str) -> int:
        try:
            answer = await self._client.write(path, body=body)
        except PeerUnavailable as unavailable:
            if unavailable.answer_lost:
                raise AnswerLost(call, unavailable.reason) from unavailable
            raise
        return answer.status

    async def _project(self, key: str) -> Any:
        return await self._project_read(key, _project_path(key), params={"expand": "issueTypes"})

    async def _project_read(
        self, key: str, path: str, params: Mapping[str, str] | None = None
    ) -> Any:
        try:
            return await self._read(path, params=params)
        except UnexpectedAnswer as refused:
            # Only the read of the project itself says the key is unknown: a 404 on the scheme or
            # the workflows is reported as it is.
            if refused.status == NOT_FOUND:
                raise UnknownProject(key, refused.messages) from refused
            raise

    async def _read(
        self,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        method: str = "GET",
        body: Any = None,
    ) -> Any:
        answer = await self._client.read(path, params=params, method=method, body=body)
        if answer.status != OK:
            raise UnexpectedAnswer(answer.status, _messages(answer.body))
        return answer.body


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
        yield JiraTracker(client, scopes)


def _basic(credentials: Credentials) -> str:
    pair = f"{credentials.email}:{credentials.token}".encode()
    return "Basic " + base64.b64encode(pair).decode()


class _UnlistedStatus(Unusable):
    def __init__(self, reference: str, workflow: str) -> None:
        super().__init__(f'no status "{reference}" for workflow "{workflow}"')


@contextmanager
def _recognised(read: str, key: str) -> Iterator[None]:
    """Turns an answer that lacks what the read needs into `UnrecognisedAnswer`; the shapes of
    some answers are not confirmed against a real site."""
    try:
        yield
    except Unusable as bad:
        raise UnrecognisedAnswer(f'{read} of "{key}"', str(bad)) from bad
    except (KeyError, TypeError, AttributeError) as bad:
        detail = f'no "{bad.args[0]}"' if isinstance(bad, KeyError) else "unexpected structure"
        raise UnrecognisedAnswer(f'{read} of "{key}"', detail) from bad


def _project_path(key: str) -> str:
    return f"{API}/project/{quote(key, safe='')}"


def _unique(names: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(names))


def _messages(body: Any) -> list[str]:
    if not isinstance(body, dict):
        return []
    messages, fields = body.get("errorMessages"), body.get("errors")
    texts = [
        *(messages if isinstance(messages, list) else []),
        *(fields.values() if isinstance(fields, dict) else []),
    ]
    return [text for text in texts if isinstance(text, str)]


def _workflow_transitions(
    workflow: Mapping[str, Any], status_names: Mapping[str, str]
) -> Iterable[Transition]:
    """The initial transition, which creates an issue, has no source status and is left out; a
    global one is available from every status of the workflow but its target."""

    def name_of(reference: str) -> str:
        if reference not in status_names:
            raise _UnlistedStatus(reference, workflow["name"])
        return status_names[reference]

    for transition in workflow["transitions"]:
        target = name_of(transition["toStatusReference"])
        match transition["type"]:
            case "DIRECTED":
                sources = [name_of(link["fromStatusReference"]) for link in transition["links"]]
            case "GLOBAL":
                every = (name_of(status["statusReference"]) for status in workflow["statuses"])
                sources = [name for name in every if name != target]
            case _:
                continue
        for source in sources:
            yield Transition(transition["name"], source, target)
