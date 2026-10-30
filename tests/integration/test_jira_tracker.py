import dataclasses
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.credentials import MissingCredential
from orchestrator.adapters.tracker_jira.errors import (
    JiraError,
    NoWorkflowScheme,
    UnexpectedAnswer,
    UnknownProject,
    UnrecognisedAnswer,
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
            *exchanges: Exchange,
            retries: int = 2,
            timeout: timedelta = timedelta(seconds=15),
            site_suffix: str = "",
            environ: dict[str, str] = ENVIRON,
        ) -> Connected:
            replay = JiraReplay(*exchanges)
            await replay.start()
            stack.push_async_callback(replay.stop)
            minimal_config["tracker"]["email_env"] = "SVC_EMAIL"
            minimal_config["tracker"]["token_env"] = "SVC_TOKEN"
            config = dataclasses.replace(
                from_mapping(minimal_config).tracker,
                site=replay.url + site_suffix,
                retries=retries,
                timeout=timeout,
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
            "Ready",
            "Backlog",
            "In Progress",
            "To Do Human",
            "Done",
            "In Review",
            "Changes Requested",
            "Blocked",
        ],
        [seen(f"{PROJECT}/statuses")],
    )


async def test_issue_types_are_those_of_the_project(connect: Connect) -> None:
    c = await connect(*recorded("project-test"))

    names = await c.tracker.issue_types("TEST")

    assert (names, c.replay.requests) == (
        ["Sub-task", "Epic", "Story", "Bug", "Task"],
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
            seen("/rest/api/3/workflowscheme/project", {"projectId": "10036"}),
            Seen("POST", WORKFLOWS, {}, {"workflowNames": ["SWO workflow"]}, BASIC_FOR_ENVIRON),
        ],
    )


def status(number: int, name: str) -> dict[str, str]:
    return {"statusReference": f"r{number}", "name": name}


def directed(name: str, sources: list[int], target: int) -> dict[str, Any]:
    return {
        "name": name,
        "type": "DIRECTED",
        "toStatusReference": f"r{target}",
        "links": [{"fromStatusReference": f"r{source}"} for source in sources],
    }


def global_(name: str, target: int) -> dict[str, Any]:
    return {"name": name, "type": "GLOBAL", "toStatusReference": f"r{target}"}


def initial(target: int) -> dict[str, Any]:
    return {"name": "Create", "type": "INITIAL", "toStatusReference": f"r{target}"}


def project_exchange() -> Exchange:
    return Exchange(PROJECT, body={"id": "7"}, query={"expand": "issueTypes"})


def scheme_exchange(scheme: dict[str, Any]) -> Exchange:
    return Exchange(
        "/rest/api/3/workflowscheme/project",
        query={"projectId": "7"},
        body={"values": [{"workflowScheme": scheme}]},
    )


def workflows_exchange(
    names: list[str], statuses: list[dict[str, str]], workflows: list[dict[str, Any]]
) -> Exchange:
    return Exchange(
        WORKFLOWS,
        method="POST",
        request_body={"workflowNames": names},
        # Jira names every workflow it answers; the tests that do not care leave the name out.
        body={
            "statuses": statuses,
            "workflows": [
                {"name": name, **workflow} for name, workflow in zip(names, workflows, strict=False)
            ],
        },
    )


def one_workflow(
    statuses: list[dict[str, str]], transitions: list[dict[str, Any]]
) -> list[Exchange]:
    return [
        project_exchange(),
        scheme_exchange({"defaultWorkflow": "A", "issueTypeMappings": {}}),
        workflows_exchange(["A"], statuses, [{"statuses": statuses, "transitions": transitions}]),
    ]


def two_workflows() -> list[Exchange]:
    close = directed("Close", [1], 2)
    return [
        project_exchange(),
        scheme_exchange({"defaultWorkflow": "A", "issueTypeMappings": {"1": "B"}}),
        workflows_exchange(
            ["A", "B"],
            [status(1, "Open"), status(2, "Closed"), status(3, "Review")],
            [
                {"statuses": [status(1, "Open"), status(2, "Closed")], "transitions": [close]},
                {
                    "statuses": [status(1, "Open"), status(2, "Closed"), status(3, "Review")],
                    "transitions": [close, directed("Review", [2], 3)],
                },
            ],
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


OPEN_CLOSED_REVIEW = [status(1, "Open"), status(2, "Closed"), status(3, "Review")]


async def test_a_global_transition_is_available_from_every_other_status(connect: Connect) -> None:
    c = await connect(*one_workflow(OPEN_CLOSED_REVIEW, [global_("Park", 3)]))

    transitions = await c.tracker.transitions("TEST")

    assert transitions == [
        Transition("Park", "Open", "Review"),
        Transition("Park", "Closed", "Review"),
    ]


async def test_a_directed_transition_with_two_sources_is_listed_once_per_source(
    connect: Connect,
) -> None:
    c = await connect(*one_workflow(OPEN_CLOSED_REVIEW, [directed("Finish", [1, 3], 2)]))

    transitions = await c.tracker.transitions("TEST")

    assert transitions == [
        Transition("Finish", "Open", "Closed"),
        Transition("Finish", "Review", "Closed"),
    ]


async def test_the_initial_transition_that_creates_an_issue_is_left_out(connect: Connect) -> None:
    c = await connect(*one_workflow(OPEN_CLOSED_REVIEW, [initial(1), directed("Close", [1], 2)]))

    transitions = await c.tracker.transitions("TEST")

    assert transitions == [Transition("Close", "Open", "Closed")]


async def test_a_workflow_with_only_the_initial_transition_has_no_transition(
    connect: Connect,
) -> None:
    c = await connect(*one_workflow([status(1, "Open")], [initial(1)]))

    assert await c.tracker.transitions("TEST") == []


async def test_a_global_transition_in_a_workflow_of_one_status_has_no_source(
    connect: Connect,
) -> None:
    c = await connect(*one_workflow([status(1, "Open")], [global_("Park", 1)]))

    assert await c.tracker.transitions("TEST") == []


@pytest.mark.parametrize("read", ["statuses", "issue_types"])
async def test_a_project_without_issue_types_has_no_status_and_no_issue_type(
    connect: Connect, read: str
) -> None:
    c = await connect(
        Exchange(f"{PROJECT}/statuses", body=[]),
        Exchange(PROJECT, query={"expand": "issueTypes"}, body={"id": "7", "issueTypes": []}),
    )

    assert await getattr(c.tracker, read)("TEST") == []


@pytest.mark.parametrize(
    ("scheme", "names"),
    [
        pytest.param({"defaultWorkflow": "A"}, ["A"], id="only-the-default-workflow"),
        pytest.param(
            {"issueTypeMappings": {"1": "B", "2": "C", "3": "B"}},
            ["B", "C"],
            id="only-the-mapped-workflows-listed-once",
        ),
        pytest.param(
            {"defaultWorkflow": None, "issueTypeMappings": {"1": None, "2": "B"}},
            ["B"],
            id="null-names-are-left-out",
        ),
    ],
)
async def test_a_scheme_names_the_workflows_it_has(
    connect: Connect, scheme: dict[str, Any], names: list[str]
) -> None:
    c = await connect(
        project_exchange(),
        scheme_exchange(scheme),
        workflows_exchange(names, [status(1, "Open")], []),
    )

    await c.tracker.transitions("TEST")

    assert c.replay.requests[-1].body == {"workflowNames": names}


@pytest.mark.parametrize(
    "scheme",
    [
        pytest.param({"issueTypeMappings": {}}, id="no-default-and-no-mapping"),
        pytest.param(
            {"defaultWorkflow": None, "issueTypeMappings": {"1": None}}, id="only-null-names"
        ),
    ],
)
async def test_a_scheme_without_any_workflow_is_reported_as_no_scheme(
    connect: Connect, scheme: dict[str, Any]
) -> None:
    c = await connect(project_exchange(), scheme_exchange(scheme))

    with pytest.raises(NoWorkflowScheme) as raised:
        await c.tracker.transitions("TEST")

    assert str(raised.value) == 'project "TEST" has no workflow scheme'


@pytest.mark.parametrize("stage", ["scheme", "workflows"])
async def test_transitions_are_unknown_when_jira_reserves_the_workflow_to_administrators(
    connect: Connect, stage: str
) -> None:
    exchanges = {
        "scheme": recorded("project-test", "workflowscheme-project-test-forbidden"),
        # The scheme is the handwritten one that names "SWO workflow": the recorded refusal of
        # the workflows read asks for the workflow of another name, so its request is set to it.
        "workflows": [
            *recorded("project-test", "workflowscheme-project-test"),
            dataclasses.replace(
                Exchange.recorded("workflows-test-forbidden"),
                request_body={"workflowNames": ["SWO workflow"]},
            ),
        ],
    }
    c = await connect(*exchanges[stage])

    assert await c.tracker.transitions("TEST") is None


async def test_a_refusal_of_the_project_read_is_not_taken_for_unknown_transitions(
    connect: Connect,
) -> None:
    exchange = project_exchange()
    exchange.status = 403
    exchange.body = {"errorMessages": ["No permission."]}
    c = await connect(exchange)

    with pytest.raises(UnexpectedAnswer):
        await c.tracker.transitions("TEST")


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
        pytest.param(
            {"errorMessages": "Forbidden."}, "Jira answered 403", id="messages-not-a-list"
        ),
        pytest.param({"errors": ["Not allowed."]}, "Jira answered 403", id="errors-not-an-object"),
        pytest.param(
            {"errorMessages": ["Forbidden.", 2], "errors": {"a": None, "b": "Not allowed."}},
            "Jira answered 403: Forbidden.; Not allowed.",
            id="entries-that-are-not-text-are-left-out",
        ),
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

    assert (raised.value.variables, str(raised.value)) == (
        ("SVC_TOKEN",),
        "tracker credentials missing from the environment: SVC_TOKEN",
    )


async def test_a_refusal_other_than_404_on_the_project_is_not_reported_as_an_unknown_project(
    connect: Connect,
) -> None:
    c = await connect(
        Exchange(f"{PROJECT}/statuses", status=403, body={"errorMessages": ["No permission."]})
    )

    with pytest.raises(UnexpectedAnswer) as raised:
        await c.tracker.statuses("TEST")

    assert str(raised.value) == "Jira answered 403: No permission."


async def test_a_read_that_exceeds_the_timeout_of_the_configuration_is_retried_then_reported(
    connect: Connect,
) -> None:
    c = await connect(
        Exchange("/rest/api/3/issueLinkType", hang=True),
        retries=1,
        timeout=timedelta(milliseconds=50),
    )

    with pytest.raises(PeerUnavailable) as raised:
        await c.tracker.link_types("TEST")

    assert (raised.value.reason, len(c.replay.requests), c.sleeps) == ("timeout", 2, [0.5])


async def test_a_site_configured_with_a_trailing_slash_is_called_without_a_double_slash(
    connect: Connect,
) -> None:
    c = await connect(*recorded("issuelinktype"), site_suffix="/")

    await c.tracker.link_types("TEST")

    assert [request.path for request in c.replay.requests] == ["/rest/api/3/issueLinkType"]


async def test_a_project_key_with_a_reserved_character_is_percent_encoded_in_the_path(
    connect: Connect,
) -> None:
    c = await connect(Exchange("/rest/api/3/project/A%2FB/statuses", body=[]))

    await c.tracker.statuses("A/B")

    assert [request.path for request in c.replay.requests] == ["/rest/api/3/project/A%2FB/statuses"]


@pytest.mark.parametrize("status_code", [404])
@pytest.mark.parametrize("stage", ["scheme", "workflows"])
async def test_a_refusal_of_a_later_read_of_the_workflow_is_not_an_unknown_project(
    connect: Connect, stage: str, status_code: int
) -> None:
    exchanges = two_workflows()
    refused = {"scheme": 1, "workflows": 2}[stage]
    exchanges[refused].status = status_code
    exchanges[refused].body = {"errorMessages": ["Refused."]}
    c = await connect(*exchanges)

    with pytest.raises(UnexpectedAnswer) as raised:
        await c.tracker.transitions("TEST")

    assert str(raised.value) == f"Jira answered {status_code}: Refused."


@pytest.mark.parametrize(
    ("exchanges", "read", "detail"),
    [
        pytest.param(
            [Exchange("/rest/api/3/issueLinkType", body=None)],
            "link_types",
            "unexpected structure",
            id="body-not-an-object",
        ),
        pytest.param(
            [Exchange("/rest/api/3/issueLinkType", body={})],
            "link_types",
            'no "issueLinkTypes"',
            id="link-types-field-missing",
        ),
        pytest.param(
            [Exchange(f"{PROJECT}/statuses", body=[{"name": "Task"}])],
            "statuses",
            'no "statuses"',
            id="statuses-field-missing",
        ),
        pytest.param(
            [Exchange(PROJECT, query={"expand": "issueTypes"}, body={"id": "7"})],
            "issue_types",
            'no "issueTypes"',
            id="issue-types-field-missing",
        ),
        pytest.param(
            [
                project_exchange(),
                Exchange("/rest/api/3/workflowscheme/project", query={"projectId": "7"}, body={}),
            ],
            "transitions",
            'no "values"',
            id="scheme-values-missing",
        ),
        pytest.param(
            [
                project_exchange(),
                scheme_exchange({"defaultWorkflow": "A", "issueTypeMappings": ["B"]}),
            ],
            "transitions",
            "unexpected structure",
            id="mappings-not-an-object",
        ),
        pytest.param(
            [
                project_exchange(),
                scheme_exchange({"defaultWorkflow": "A"}),
                workflows_exchange(
                    ["A"],
                    [status(1, "Open")],
                    [
                        {
                            "name": "A",
                            "statuses": [status(1, "Open")],
                            "transitions": [directed("Close", [1], 9)],
                        }
                    ],
                ),
            ],
            "transitions",
            'no status "r9" for workflow "A"',
            id="transition-to-a-status-the-answer-does-not-list",
        ),
    ],
)
async def test_an_answer_not_in_the_expected_shape_is_reported_naming_the_read(
    connect: Connect, exchanges: list[Exchange], read: str, detail: str
) -> None:
    c = await connect(*exchanges)

    with pytest.raises(UnrecognisedAnswer) as raised:
        await getattr(c.tracker, read)("TEST")

    assert str(raised.value) == f'Jira\'s answer to {read} of "TEST" was not recognised: {detail}'


@pytest.mark.parametrize(
    "exchange",
    [
        pytest.param(Exchange("/rest/api/3/issueLinkType", status=403, body={}), id="refusal"),
        pytest.param(Exchange("/rest/api/3/issueLinkType", body={}), id="unrecognised-answer"),
    ],
)
async def test_a_caller_handling_jira_error_catches_a_failure_of_a_read(
    connect: Connect, exchange: Exchange
) -> None:
    c = await connect(exchange)

    with pytest.raises(JiraError):
        await c.tracker.link_types("TEST")
