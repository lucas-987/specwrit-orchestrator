import dataclasses
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.credentials import MissingCredential
from orchestrator.adapters.tracker_jira.errors import (
    NoWorkflowScheme,
    UnexpectedAnswer,
    UnknownProject,
)
from orchestrator.adapters.tracker_jira.tracker import JiraTracker, open_tracker
from orchestrator.config import from_mapping
from orchestrator.core.ports.tracker import Transition
from support.fakes.misc import FakeClock
from support.jira_replay import Exchange, JiraReplay, Seen

ENVIRON = {"SVC_EMAIL": "service@example.org", "SVC_TOKEN": "s3cret-token"}
BASIC_FOR_ENVIRON = "Basic c2VydmljZUBleGFtcGxlLm9yZzpzM2NyZXQtdG9rZW4="
PROJECT = "/rest/api/3/project/TEST"
WORKFLOWS = "/rest/api/3/workflows"


@dataclass
class Connected:
    tracker: JiraTracker
    replay: JiraReplay
    sleeps: list[float]


Connect = Callable[..., Awaitable[Connected]]


@pytest.fixture
async def connect(minimal_config: dict[str, Any]) -> AsyncIterator[Connect]:
    async with AsyncExitStack() as stack:

        async def open_(
            *exchanges: Exchange, retries: int = 2, environ: dict[str, str] = ENVIRON
        ) -> Connected:
            replay = JiraReplay(*exchanges)
            await replay.start()
            stack.push_async_callback(replay.stop)
            minimal_config["tracker"]["email_env"] = "SVC_EMAIL"
            minimal_config["tracker"]["token_env"] = "SVC_TOKEN"
            config = dataclasses.replace(
                from_mapping(minimal_config).tracker, site=replay.url, retries=retries
            )
            sleeps: list[float] = []

            async def sleep(seconds: float) -> None:
                sleeps.append(seconds)

            tracker = await stack.enter_async_context(
                open_tracker(config, environ, clock=FakeClock(), sleep=sleep, jitter=lambda: 0.0)
            )
            return Connected(tracker, replay, sleeps)

        yield open_


def seen(path: str, query: dict[str, str] | None = None) -> Seen:
    return Seen("GET", path, query or {}, None, BASIC_FOR_ENVIRON)


def recorded(*names: str) -> list[Exchange]:
    return [Exchange.recorded(name) for name in names]


async def test_statuses_are_those_of_the_project_listed_once_across_its_issue_types(
    connect: Connect,
) -> None:
    c = await connect(*recorded("project-test-statuses"))

    names = await c.tracker.statuses("TEST")

    assert (names, c.replay.requests) == (
        [
            "To Do Human",
            "Ready",
            "In Progress",
            "Blocked",
            "In Review",
            "Changes Requested",
            "Done",
        ],
        [seen(f"{PROJECT}/statuses")],
    )


async def test_issue_types_are_those_of_the_project(connect: Connect) -> None:
    c = await connect(*recorded("project-test"))

    names = await c.tracker.issue_types("TEST")

    assert (names, c.replay.requests) == (
        ["Epic", "Task", "Subtask"],
        [seen(PROJECT, {"expand": "issueTypes"})],
    )


async def test_link_types_are_those_of_the_site(connect: Connect) -> None:
    c = await connect(*recorded("issuelinktype"))

    names = await c.tracker.link_types("TEST")

    assert (names, c.replay.requests) == (
        ["Blocks", "Cloners", "Duplicate", "Relates"],
        [seen("/rest/api/3/issueLinkType")],
    )


async def test_transitions_come_from_the_workflow_with_a_global_one_from_every_other_status(
    connect: Connect,
) -> None:
    c = await connect(*recorded("project-test", "workflowscheme-project-test", "workflows-test"))

    transitions = await c.tracker.transitions("TEST")

    assert (transitions, c.replay.requests) == (
        [
            Transition("Mark ready", "To Do Human", "Ready"),
            Transition("Start", "Ready", "In Progress"),
            Transition("Resume", "Changes Requested", "In Progress"),
            Transition("Submit for review", "In Progress", "In Review"),
            Transition("Block", "To Do Human", "Blocked"),
            Transition("Block", "Ready", "Blocked"),
            Transition("Block", "In Progress", "Blocked"),
            Transition("Block", "In Review", "Blocked"),
            Transition("Block", "Changes Requested", "Blocked"),
            Transition("Block", "Done", "Blocked"),
            Transition("Request changes", "In Review", "Changes Requested"),
            Transition("Complete", "In Review", "Done"),
            Transition("Reopen", "Done", "To Do Human"),
            Transition("Reopen", "Blocked", "To Do Human"),
        ],
        [
            seen(PROJECT, {"expand": "issueTypes"}),
            seen("/rest/api/3/workflowscheme/project", {"projectId": "10100"}),
            Seen("POST", WORKFLOWS, {}, {"workflowNames": ["SWO workflow"]}, BASIC_FOR_ENVIRON),
        ],
    )


def two_workflows() -> list[Exchange]:
    def status(number: int, name: str) -> dict[str, str]:
        return {"statusReference": f"r{number}", "name": name}

    def directed(name: str, source: int, target: int) -> dict[str, Any]:
        return {
            "name": name,
            "type": "DIRECTED",
            "toStatusReference": f"r{target}",
            "links": [{"fromStatusReference": f"r{source}"}],
        }

    close = directed("Close", 1, 2)
    return [
        Exchange(PROJECT, body={"id": "7"}, query={"expand": "issueTypes"}),
        Exchange(
            "/rest/api/3/workflowscheme/project",
            query={"projectId": "7"},
            body={
                "values": [
                    {"workflowScheme": {"defaultWorkflow": "A", "issueTypeMappings": {"1": "B"}}}
                ]
            },
        ),
        Exchange(
            WORKFLOWS,
            method="POST",
            request_body={"workflowNames": ["A", "B"]},
            body={
                "statuses": [status(1, "Open"), status(2, "Closed"), status(3, "Review")],
                "workflows": [
                    {"statuses": [status(1, "Open"), status(2, "Closed")], "transitions": [close]},
                    {
                        "statuses": [status(1, "Open"), status(2, "Closed"), status(3, "Review")],
                        "transitions": [close, directed("Review", 2, 3)],
                    },
                ],
            },
        ),
    ]


async def test_transitions_of_several_workflows_are_joined_and_one_seen_twice_is_listed_once(
    connect: Connect,
) -> None:
    c = await connect(*two_workflows())

    transitions = await c.tracker.transitions("TEST")

    assert (transitions, c.replay.requests[-1].body) == (
        [Transition("Close", "Open", "Closed"), Transition("Review", "Closed", "Review")],
        {"workflowNames": ["A", "B"]},
    )


async def test_a_project_without_a_workflow_scheme_is_reported_naming_the_key(
    connect: Connect,
) -> None:
    c = await connect(
        Exchange(PROJECT, body={"id": "7"}, query={"expand": "issueTypes"}),
        Exchange(
            "/rest/api/3/workflowscheme/project", query={"projectId": "7"}, body={"values": []}
        ),
    )

    with pytest.raises(NoWorkflowScheme) as raised:
        await c.tracker.transitions("TEST")

    assert str(raised.value) == 'project "TEST" has no workflow scheme'


async def test_requests_carry_the_service_account_as_basic_authentication(
    connect: Connect,
) -> None:
    c = await connect(*recorded("issuelinktype"))

    await c.tracker.link_types("TEST")

    assert [request.authorization for request in c.replay.requests] == [BASIC_FOR_ENVIRON]


@pytest.mark.parametrize(
    ("read", "exchange"),
    [
        pytest.param("statuses", "project-unknown-statuses", id="statuses"),
        pytest.param("issue_types", "project-unknown", id="issue-types"),
        pytest.param("transitions", "project-unknown", id="transitions"),
    ],
)
async def test_a_project_key_the_site_does_not_know_is_reported_naming_the_key(
    connect: Connect, read: str, exchange: str
) -> None:
    c = await connect(*recorded(exchange))

    with pytest.raises(UnknownProject) as raised:
        await getattr(c.tracker, read)("NOPE")

    assert str(raised.value) == (
        'project "NOPE" is unknown to the tracker or not visible to the service account '
        "(No project could be found with key 'NOPE'.)"
    )


@pytest.mark.parametrize(
    ("body", "message"),
    [
        pytest.param(
            {"errorMessages": ["Forbidden."], "errors": {"projectId": "Not allowed."}},
            "Jira answered 403: Forbidden.; Not allowed.",
            id="messages-and-field-errors",
        ),
        pytest.param({}, "Jira answered 403", id="no-message"),
        pytest.param(["not", "an", "object"], "Jira answered 403", id="body-not-an-object"),
    ],
)
async def test_any_other_refusal_is_reported_with_its_status_and_the_messages_of_jira(
    connect: Connect, body: Any, message: str
) -> None:
    c = await connect(Exchange("/rest/api/3/issueLinkType", status=403, body=body))

    with pytest.raises(UnexpectedAnswer) as raised:
        await c.tracker.link_types("TEST")

    assert str(raised.value) == message


async def test_a_401_is_an_authentication_failure_and_is_not_retried(connect: Connect) -> None:
    c = await connect(Exchange("/rest/api/3/issueLinkType", status=401, body={}))

    with pytest.raises(PeerUnavailable) as raised:
        await c.tracker.link_types("TEST")

    assert (raised.value.reason, raised.value.status, len(c.replay.requests), c.sleeps) == (
        "credentials refused (HTTP 401)",
        401,
        1,
        [],
    )


async def test_a_read_answered_503_then_200_succeeds_after_the_backoff(connect: Connect) -> None:
    c = await connect(
        Exchange("/rest/api/3/issueLinkType", status=503, times=1),
        *recorded("issuelinktype"),
    )

    names = await c.tracker.link_types("TEST")

    assert (names, len(c.replay.requests), c.sleeps) == (
        ["Blocks", "Cloners", "Duplicate", "Relates"],
        2,
        [0.5],
    )


async def test_the_retries_of_the_configuration_bound_the_attempts(connect: Connect) -> None:
    c = await connect(Exchange("/rest/api/3/issueLinkType", status=503), retries=1)

    with pytest.raises(PeerUnavailable) as raised:
        await c.tracker.link_types("TEST")

    assert (raised.value.reason, len(c.replay.requests)) == ("HTTP 503", 2)


async def test_a_credential_variable_unset_stops_the_connection_naming_it(
    connect: Connect,
) -> None:
    with pytest.raises(MissingCredential) as raised:
        await connect(environ={"SVC_EMAIL": "service@example.org"})

    assert raised.value.variables == ("SVC_TOKEN",)


async def test_a_refusal_other_than_404_on_the_project_is_not_reported_as_an_unknown_project(
    connect: Connect,
) -> None:
    c = await connect(
        Exchange(f"{PROJECT}/statuses", status=403, body={"errorMessages": ["No permission."]})
    )

    with pytest.raises(UnexpectedAnswer) as raised:
        await c.tracker.statuses("TEST")

    assert str(raised.value) == "Jira answered 403: No permission."
