from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.errors import (
    BlockerWithoutMilestone,
    JiraError,
    UnconfiguredProject,
    UnexpectedAnswer,
    UnrecognisedAnswer,
)
from orchestrator.core.model.snapshot import Dependency, Ticket
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import WorkflowState
from orchestrator.core.ports.tracker import TrackedMilestone
from support.jira_connect import Connect, get, post
from support.jira_issues import (
    PAGE,
    RANK,
    SEARCH,
    TICKET_FIELDS,
    blocker,
    blockers_exchange,
    changelog_exchange,
    epic,
    epics_exchange,
    history,
    link,
    other_history,
    rank_field_exchange,
    task,
    tickets_exchange,
    tickets_jql,
)
from support.jira_replay import Exchange

RANK_FIELD = get("/rest/api/3/field")
CREATED = datetime(2026, 10, 1, 8, tzinfo=UTC)
READY = (WorkflowState.READY_TO_PICK, "Ready", CREATED)
BACKLOG = (WorkflowState.NOT_READY, "Backlog", CREATED)
DONE = (WorkflowState.FINISHED, "Done", CREATED)


def recorded(*names: str) -> list[Exchange]:
    return [Exchange.recorded(name) for name in names]


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, day, hour, minute, tzinfo=UTC)


def ticket(
    key: str,
    state: WorkflowState,
    status: str,
    entered: datetime,
    *,
    rank: str = "0|i00000:",
    dependencies: tuple[Dependency, ...] = (),
) -> Ticket:
    return Ticket(
        key=TicketKey(key),
        state=state,
        status=status,
        dependencies=dependencies,
        rank=rank,
        state_entered_at=entered,
    )


def dependency(key: str, milestone: str, state: WorkflowState) -> Dependency:
    return Dependency(key=TicketKey(key), milestone=Milestone(milestone), state=state)


def tracked(milestone: str, issue: str, *tickets: Ticket) -> TrackedMilestone:
    return TrackedMilestone(key=Milestone(milestone), issue=TicketKey(issue), tickets=tickets)


def ticket_search(*parents: str, token: str | None = None) -> Any:
    body = {
        "jql": tickets_jql(*parents),
        "fields": TICKET_FIELDS,
        "expand": "changelog",
        "maxResults": PAGE,
        **({"nextPageToken": token} if token else {}),
    }
    return post(SEARCH, body)


EPICS_SEARCH = post(
    SEARCH,
    {"jql": 'project = "TEST" AND issuetype = "Epic"', "fields": ["labels"], "maxResults": 100},
)


async def read_one(
    connect: Connect, *exchanges: Exchange, milestones: str | list[str] = "auto"
) -> tuple[list[TrackedMilestone], Any]:
    c = await connect(*exchanges, milestones=milestones)
    found = await c.tracker.milestones("TEST")
    return list(found), c.replay.requests


def one_epic_board(*issues: dict[str, Any]) -> list[Exchange]:
    return [
        epics_exchange(epic("TEST-1", "M1")),
        rank_field_exchange(),
        tickets_exchange(["TEST-1"], list(issues)),
    ]


def instant(day: int, hour: int, minute: int, second: int, millisecond: int) -> datetime:
    return datetime(2026, 10, day, hour, minute, second, millisecond * 1000, tzinfo=UTC)


async def test_a_project_with_two_active_milestones_returns_both_with_their_tickets(
    connect_project: Connect,
) -> None:
    """Both milestones, each with its tickets, states, ranks, entry times and dependencies."""
    found, requests = await read_one(
        connect_project,
        *recorded("search-epics-test", "field-rank", "search-tickets-test"),
    )

    # TEST-2 was last touched by link changes, long after it entered review: only the status
    # change sets its entry time. The changelog of every issue lists the newest entry first.
    assert (found, requests) == (
        [
            tracked(
                "M1",
                "TEST-1",
                ticket(
                    "TEST-2",
                    WorkflowState.AWAITING_REVIEW,
                    "In Review",
                    instant(25, 23, 58, 43, 358),
                    rank="0|i000ew:",
                ),
                ticket(
                    "TEST-6",
                    WorkflowState.READY_TO_PICK,
                    "Ready",
                    instant(30, 21, 1, 45, 226),
                    rank="0|i000kx:",
                ),
            ),
            tracked(
                "M2",
                "TEST-3",
                ticket(
                    "TEST-4",
                    WorkflowState.BEING_WORKED,
                    "In Progress",
                    instant(30, 20, 38, 32, 24),
                    rank="0|i000kn:",
                    dependencies=(dependency("TEST-2", "M1", WorkflowState.AWAITING_REVIEW),),
                ),
                ticket(
                    "TEST-5",
                    WorkflowState.READY_TO_PICK,
                    "Ready",
                    instant(30, 20, 38, 11, 527),
                    rank="0|i000kw:",
                    dependencies=(dependency("TEST-4", "M2", WorkflowState.BEING_WORKED),),
                ),
                ticket(
                    "TEST-7",
                    WorkflowState.NOT_READY,
                    "Backlog",
                    instant(30, 20, 57, 27, 106),
                    rank="0|i000l5:",
                ),
            ),
        ],
        [EPICS_SEARCH, RANK_FIELD, ticket_search("TEST-3", "TEST-1")],
    )


async def test_the_blocker_of_a_listed_milestone_that_lies_in_another_is_read_by_key(
    connect_project: Connect,
) -> None:
    found, requests = await read_one(
        connect_project,
        *recorded(
            "search-epics-test", "field-rank", "search-tickets-test-m2", "search-blockers-test"
        ),
        milestones=["M2"],
    )

    assert ([ticket.dependencies for ticket in found[0].tickets], requests) == (
        [
            (dependency("TEST-2", "M1", WorkflowState.AWAITING_REVIEW),),
            (dependency("TEST-4", "M2", WorkflowState.BEING_WORKED),),
            (),
        ],
        [
            EPICS_SEARCH,
            RANK_FIELD,
            ticket_search("TEST-3"),
            post(
                SEARCH,
                {"jql": "key in (TEST-2)", "fields": ["status", "parent"], "maxResults": PAGE},
            ),
        ],
    )


async def test_the_recorded_pages_of_the_epic_search_are_followed_with_the_token_of_the_first(
    connect_project: Connect,
) -> None:
    """The recorded pages hold one Epic each; the adapter asks for more per page, so their
    requests are set to its size."""
    pages = [
        replace(
            exchange,
            request_body={**exchange.request_body, "maxResults": PAGE},
        )
        for exchange in recorded(
            "search-epics-test-first-page",
            "search-epics-test-second-page",
            "search-epics-test-third-page",
        )
    ]

    found, requests = await read_one(
        connect_project, *pages, *recorded("field-rank", "search-tickets-test")
    )

    # Jira announces a next page after the last Epic: the page that follows is empty.
    assert ([milestone.issue for milestone in found], [r.body for r in requests[:3]]) == (
        [TicketKey("TEST-1"), TicketKey("TEST-3")],
        [
            pages[0].request_body,
            {**pages[0].request_body, "nextPageToken": pages[0].body["nextPageToken"]},
            {**pages[0].request_body, "nextPageToken": pages[1].body["nextPageToken"]},
        ],
    )


async def test_the_rest_of_a_recorded_changelog_is_read_from_the_entry_after_the_first_page(
    connect_project: Connect,
) -> None:
    """The first page of the changelog of TEST-2 is cut to its newest entry, so that the rest is
    read from the recorded second page, which holds the status change of the entry time."""
    board = Exchange.recorded("search-tickets-test")
    first = board.body["issues"][0]
    assert first["key"] == "TEST-2"
    first["changelog"]["histories"] = first["changelog"]["histories"][:1]

    found, requests = await read_one(
        connect_project,
        *recorded("search-epics-test", "field-rank"),
        board,
        *recorded("changelog-test-2-from-the-second-entry"),
    )

    assert (found[0].tickets[0].state_entered_at, requests[-1]) == (
        instant(25, 23, 58, 43, 358),
        get(
            "/rest/api/3/issue/TEST-2/changelog",
            {"startAt": "1", "maxResults": "100"},
        ),
    )


async def test_the_blocker_of_a_link_is_the_inward_end_seen_from_the_blocked_ticket(
    connect_project: Connect,
) -> None:
    """A dependency link is read in the right direction."""
    blocked = task(
        "TEST-2",
        "Ready",
        links=[link("Blocks", inward="TEST-3"), link("Blocks", outward="TEST-4")],
    )
    blocking = task(
        "TEST-3", "In Progress", rank="0|i00001:", links=[link("Blocks", outward="TEST-2")]
    )
    waiting = task("TEST-4", "Backlog", rank="0|i00002:", links=[link("Blocks", inward="TEST-2")])

    found, _ = await read_one(connect_project, *one_epic_board(blocked, blocking, waiting))

    assert found == [
        tracked(
            "M1",
            "TEST-1",
            ticket(
                "TEST-2",
                WorkflowState.READY_TO_PICK,
                "Ready",
                at(1, 8),
                dependencies=(dependency("TEST-3", "M1", WorkflowState.BEING_WORKED),),
            ),
            ticket("TEST-3", WorkflowState.BEING_WORKED, "In Progress", at(1, 8), rank="0|i00001:"),
            ticket(
                "TEST-4",
                WorkflowState.NOT_READY,
                "Backlog",
                at(1, 8),
                rank="0|i00002:",
                dependencies=(dependency("TEST-2", "M1", WorkflowState.READY_TO_PICK),),
            ),
        )
    ]


async def test_a_link_of_another_type_is_not_a_dependency(connect_project: Connect) -> None:
    related = task("TEST-2", "Ready", links=[link("Relates", inward="TEST-3")])

    found, _ = await read_one(connect_project, *one_epic_board(related))

    assert found[0].tickets[0].dependencies == ()


async def test_the_link_type_is_compared_ignoring_case_to_the_one_configured(
    connect_project: Connect,
) -> None:
    blocked = task("TEST-2", "Ready", links=[link("blocks", inward="TEST-3")])
    done = task("TEST-3", "Done", rank="0|i00001:")

    found, _ = await read_one(connect_project, *one_epic_board(blocked, done))

    assert found[0].tickets[0].dependencies == (dependency("TEST-3", "M1", WorkflowState.FINISHED),)


async def test_a_blocker_of_a_milestone_that_is_not_active_is_read_with_its_milestone_and_state(
    connect_project: Connect,
) -> None:
    blocked = task("TEST-12", "Ready", parent="TEST-10", links=[link("Blocks", inward="TEST-3")])

    found, requests = await read_one(
        connect_project,
        epics_exchange(epic("TEST-1", "M1"), epic("TEST-10", "M2")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], [blocked]),
        blockers_exchange(["TEST-3"], [blocker("TEST-3", "In Review", "TEST-1")]),
        milestones=["M2"],
    )

    assert (found[0].tickets[0].dependencies, requests[-1].body["jql"]) == (
        (dependency("TEST-3", "M1", WorkflowState.AWAITING_REVIEW),),
        "key in (TEST-3)",
    )


async def test_the_blockers_outside_the_active_milestones_are_read_together_once_each(
    connect_project: Connect,
) -> None:
    first = task("TEST-12", "Ready", parent="TEST-10", links=[link("Blocks", inward="TEST-3")])
    second = task(
        "TEST-13",
        "Ready",
        parent="TEST-10",
        rank="0|i00001:",
        links=[link("Blocks", inward="TEST-4"), link("Blocks", inward="TEST-3")],
    )

    _, requests = await read_one(
        connect_project,
        epics_exchange(epic("TEST-1", "M1"), epic("TEST-10", "M2")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], [first, second]),
        blockers_exchange(
            ["TEST-3", "TEST-4"],
            [blocker("TEST-3", "Done", "TEST-1"), blocker("TEST-4", "Done", "TEST-1")],
        ),
        milestones=["M2"],
    )

    assert [r.body["jql"] for r in requests[3:]] == ["key in (TEST-3, TEST-4)"]


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param([], id="not-found-or-not-visible"),
        pytest.param([blocker("TEST-3", "Done", None)], id="without-an-epic"),
        pytest.param([blocker("TEST-3", "Done", "TEST-9")], id="in-an-epic-without-milestone"),
    ],
)
async def test_a_blocker_that_belongs_to_no_milestone_is_reported(
    connect_project: Connect, answer: list[dict[str, Any]]
) -> None:
    blocked = task("TEST-12", "Ready", parent="TEST-10", links=[link("Blocks", inward="TEST-3")])
    c = await connect_project(
        epics_exchange(epic("TEST-10", "M2"), epic("TEST-9", "backend")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], [blocked]),
        blockers_exchange(["TEST-3"], answer),
        milestones=["M2"],
    )

    with pytest.raises(BlockerWithoutMilestone) as raised:
        await c.tracker.milestones("TEST")

    assert (str(raised.value), raised.value.key) == (
        'blocker "TEST-3" is in no milestone the tracker lists, or is not visible to the '
        "service account",
        "TEST-3",
    )


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        pytest.param(
            {"key": "TEST-3", "fields": {"parent": {"key": "TEST-1"}}},
            'no "status"',
            id="without-a-status",
        ),
        pytest.param(
            {"key": "TEST-3", "fields": {"status": {"name": 5}, "parent": {"key": "TEST-1"}}},
            "unexpected structure",
            id="with-a-status-name-that-is-not-text",
        ),
    ],
)
async def test_a_blocker_not_in_the_expected_shape_is_reported(
    connect_project: Connect, answer: dict[str, Any], detail: str
) -> None:
    blocked = task("TEST-12", "Ready", parent="TEST-10", links=[link("Blocks", inward="TEST-3")])
    c = await connect_project(
        epics_exchange(epic("TEST-1", "M1"), epic("TEST-10", "M2")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], [blocked]),
        blockers_exchange(["TEST-3"], [answer]),
        milestones=["M2"],
    )

    with pytest.raises(UnrecognisedAnswer) as raised:
        await c.tracker.milestones("TEST")

    assert str(raised.value) == (
        f'Jira\'s answer to milestones of "TEST" was not recognised: {detail}'
    )


async def test_a_ticket_whose_current_status_was_entered_twice_gets_the_last_entry(
    connect_project: Connect,
) -> None:
    """A ticket moved away and back gets the time of the last entry."""
    moved = task(
        "TEST-2",
        "Ready",
        histories=[
            history("2026-10-05T09:00:00.000+0000", "Ready", "Backlog"),
            history("2026-10-06T09:00:00.000+0000", "In Progress"),
            history("2026-10-07T15:45:30.000+0000", "Ready", "In Progress"),
            other_history("2026-10-08T09:00:00.000+0000"),
        ],
    )

    found, _ = await read_one(connect_project, *one_epic_board(moved))

    assert found[0].tickets[0].state_entered_at == datetime(2026, 10, 7, 15, 45, 30, tzinfo=UTC)


async def test_the_last_entry_is_found_whatever_the_order_of_the_changelog(
    connect_project: Connect,
) -> None:
    moved = task(
        "TEST-2",
        "Ready",
        histories=[
            history("2026-10-07T15:45:30.000+0000", "Ready", "In Progress"),
            history("2026-10-05T09:00:00.000+0000", "Ready", "Backlog"),
        ],
    )

    found, _ = await read_one(connect_project, *one_epic_board(moved))

    assert found[0].tickets[0].state_entered_at == at(7, 15, 45).replace(second=30)


async def test_a_ticket_never_transitioned_takes_its_creation_time_as_entry_time(
    connect_project: Connect,
) -> None:
    fresh = task(
        "TEST-2",
        "Backlog",
        created="2026-10-02T09:30:00.250+0200",
        histories=[other_history("2026-10-03T09:00:00.000+0000")],
    )

    found, _ = await read_one(connect_project, *one_epic_board(fresh), milestones=["M1"])

    assert found[0].tickets[0].state_entered_at == datetime(
        2026, 10, 2, 7, 30, 0, 250000, tzinfo=UTC
    )


async def test_the_status_change_that_sets_the_entry_time_may_be_on_the_changelog_second_page(
    connect_project: Connect,
) -> None:
    long_history = task(
        "TEST-2",
        "Ready",
        histories=[other_history("2026-10-03T09:00:00.000+0000")],
        total=3,
    )

    found, requests = await read_one(
        connect_project,
        *one_epic_board(long_history),
        changelog_exchange(
            "TEST-2",
            1,
            3,
            [other_history("2026-10-04T09:00:00.000+0000")],
        ),
        changelog_exchange(
            "TEST-2",
            2,
            3,
            [history("2026-10-09T13:00:00.000+0000", "Ready", "In Progress")],
        ),
    )

    assert (found[0].tickets[0].state_entered_at, [r.query for r in requests[3:]]) == (
        at(9, 13),
        [
            {"startAt": "1", "maxResults": "100"},
            {"startAt": "2", "maxResults": "100"},
        ],
    )


async def test_an_empty_page_of_a_changelog_that_is_not_complete_is_reported(
    connect_project: Connect,
) -> None:
    long_history = task("TEST-2", "Ready", histories=[], total=2)
    c = await connect_project(*one_epic_board(long_history), changelog_exchange("TEST-2", 0, 2, []))

    with pytest.raises(UnrecognisedAnswer) as raised:
        await c.tracker.milestones("TEST")

    assert str(raised.value) == (
        'Jira\'s answer to milestones of "TEST" was not recognised: '
        'the changelog of "TEST-2" ends before its 2 changes'
    )


async def test_the_changelog_of_a_ticket_of_a_milestone_that_is_not_active_is_not_read_further(
    connect_project: Connect,
) -> None:
    done = task("TEST-2", "Done", histories=[], total=5)

    found, requests = await read_one(connect_project, *one_epic_board(done))

    assert (found, len(requests)) == ([], 3)


async def test_three_pages_of_tickets_come_back_as_one_list_in_the_order_of_the_pages(
    connect_project: Connect,
) -> None:
    def page(*numbers: int) -> list[dict[str, Any]]:
        return [task(f"TEST-{n}", "Ready", rank=f"0|i0000{n}:") for n in numbers]

    found, requests = await read_one(
        connect_project,
        epics_exchange(epic("TEST-1", "M1")),
        rank_field_exchange(),
        tickets_exchange(["TEST-1"], page(2, 3), next_token="t2"),
        tickets_exchange(["TEST-1"], page(4, 5), token="t2", next_token="t3"),
        tickets_exchange(["TEST-1"], page(6), token="t3"),
    )

    assert (found, requests[2:]) == (
        [
            tracked(
                "M1",
                "TEST-1",
                *(ticket(f"TEST-{n}", *READY, rank=f"0|i0000{n}:") for n in range(2, 7)),
            )
        ],
        [
            ticket_search("TEST-1"),
            ticket_search("TEST-1", token="t2"),
            ticket_search("TEST-1", token="t3"),
        ],
    )


async def test_the_pages_of_the_epic_search_are_followed(connect_project: Connect) -> None:
    first = Exchange(
        SEARCH,
        method="POST",
        request_body={
            "jql": 'project = "TEST" AND issuetype = "Epic"',
            "fields": ["labels"],
            "maxResults": PAGE,
        },
        body={"issues": [epic("TEST-1", "M1")], "nextPageToken": "e2"},
    )
    second = Exchange(
        SEARCH,
        method="POST",
        request_body={
            "jql": 'project = "TEST" AND issuetype = "Epic"',
            "fields": ["labels"],
            "maxResults": PAGE,
            "nextPageToken": "e2",
        },
        body={"issues": [epic("TEST-10", "M2")]},
    )
    ready = task("TEST-12", "Ready", parent="TEST-10")

    found, _ = await read_one(
        connect_project,
        first,
        second,
        rank_field_exchange(),
        tickets_exchange(["TEST-1", "TEST-10"], [ready]),
    )

    assert found == [tracked("M2", "TEST-10", ticket("TEST-12", *READY))]


async def test_a_ticket_in_a_status_absent_from_the_mapping_comes_back_unknown_with_its_status(
    connect_project: Connect,
) -> None:
    odd = task("TEST-2", "Waiting for vendor", created="2026-10-02T09:00:00.000+0000")
    ready = task("TEST-3", "Ready", rank="0|i00001:")

    found, _ = await read_one(connect_project, *one_epic_board(odd, ready))

    assert found[0].tickets[0] == ticket(
        "TEST-2", WorkflowState.UNKNOWN, "Waiting for vendor", at(2, 9)
    )


async def test_a_status_is_translated_ignoring_case_and_surrounding_spaces(
    connect_project: Connect,
) -> None:
    found, _ = await read_one(connect_project, *one_epic_board(task("TEST-2", " in progress ")))

    assert found == [
        tracked(
            "M1",
            "TEST-1",
            ticket("TEST-2", WorkflowState.BEING_WORKED, " in progress ", at(1, 8)),
        )
    ]


async def test_a_project_with_its_own_states_translates_through_them(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        *one_epic_board(task("TEST-2", "Doing")), states={"being_worked": ["Doing"]}
    )

    found = await c.tracker.milestones("TEST")

    assert found == [
        tracked("M1", "TEST-1", ticket("TEST-2", WorkflowState.BEING_WORKED, "Doing", at(1, 8)))
    ]


async def test_only_the_listed_milestone_is_returned_and_only_its_tickets_are_searched(
    connect_project: Connect,
) -> None:
    found, requests = await read_one(
        connect_project,
        epics_exchange(epic("TEST-1", "M1"), epic("TEST-10", "M2"), epic("TEST-20", "M3")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], [task("TEST-12", "Backlog", parent="TEST-10")]),
        milestones=["M2"],
    )

    assert (found, requests[2]) == (
        [tracked("M2", "TEST-10", ticket("TEST-12", *BACKLOG))],
        ticket_search("TEST-10"),
    )


async def test_a_listed_milestone_without_ticket_is_returned_with_none(
    connect_project: Connect,
) -> None:
    found, _ = await read_one(
        connect_project,
        epics_exchange(epic("TEST-10", "M2")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], []),
        milestones=["M2"],
    )

    assert found == [tracked("M2", "TEST-10")]


async def test_a_listed_milestone_that_no_epic_carries_is_left_out(
    connect_project: Connect,
) -> None:
    found, requests = await read_one(
        connect_project, epics_exchange(epic("TEST-1", "M1")), milestones=["M5"]
    )

    assert (found, len(requests)) == ([], 1)


def milestone_board(label: str, *statuses: str) -> list[Exchange]:
    return [
        epics_exchange(epic("TEST-10", label)),
        rank_field_exchange(),
        tickets_exchange(
            ["TEST-10"],
            [
                task(f"TEST-{20 + n}", status, parent="TEST-10", rank=f"0|i0000{n}:")
                for n, status in enumerate(statuses)
            ],
        ),
    ]


@pytest.mark.parametrize(
    ("board", "active"),
    [
        pytest.param(
            [("Ready", WorkflowState.READY_TO_PICK), ("Backlog", WorkflowState.NOT_READY)],
            True,
            id="a-ticket-ready",
        ),
        pytest.param(
            [("In Review", WorkflowState.AWAITING_REVIEW), ("Backlog", WorkflowState.NOT_READY)],
            True,
            id="a-ticket-in-review-and-one-not-ready",
        ),
        pytest.param(
            [("Done", WorkflowState.FINISHED), ("Backlog", WorkflowState.NOT_READY)],
            True,
            id="one-finished-and-one-not-ready",
        ),
        pytest.param(
            [("Done", WorkflowState.FINISHED), ("Done", WorkflowState.FINISHED)],
            False,
            id="every-ticket-finished",
        ),
        pytest.param([("Done", WorkflowState.FINISHED)], False, id="the-only-ticket-finished"),
        pytest.param(
            [("Backlog", WorkflowState.NOT_READY), ("Backlog", WorkflowState.NOT_READY)],
            False,
            id="every-ticket-not-ready",
        ),
        pytest.param([], False, id="no-ticket"),
        pytest.param(
            [("Waiting", WorkflowState.UNKNOWN), ("Backlog", WorkflowState.NOT_READY)],
            False,
            id="an-unknown-ticket-and-one-not-ready",
        ),
        pytest.param(
            [("Waiting", WorkflowState.UNKNOWN), ("Done", WorkflowState.FINISHED)],
            False,
            id="an-unknown-ticket-and-one-finished",
        ),
        pytest.param(
            [("Waiting", WorkflowState.UNKNOWN), ("Ready", WorkflowState.READY_TO_PICK)],
            True,
            id="an-unknown-ticket-and-one-ready",
        ),
    ],
)
async def test_auto_keeps_a_milestone_not_finished_with_a_ticket_out_of_not_ready(
    connect_project: Connect, board: list[tuple[str, WorkflowState]], active: bool
) -> None:
    found, _ = await read_one(
        connect_project, *milestone_board("M1", *(status for status, _ in board))
    )

    assert found == (
        [
            tracked(
                "M1",
                "TEST-10",
                *(
                    ticket(f"TEST-{20 + n}", state, status, CREATED, rank=f"0|i0000{n}:")
                    for n, (status, state) in enumerate(board)
                ),
            )
        ]
        if active
        else []
    )


async def test_auto_returns_the_active_milestones_by_number(connect_project: Connect) -> None:
    found, _ = await read_one(
        connect_project,
        epics_exchange(epic("TEST-30", "M10"), epic("TEST-20", "M3"), epic("TEST-10", "M2")),
        rank_field_exchange(),
        tickets_exchange(
            ["TEST-30", "TEST-20", "TEST-10"],
            [
                task("TEST-31", "Ready", parent="TEST-30", rank="0|i00001:"),
                task("TEST-21", "Ready", parent="TEST-20", rank="0|i00002:"),
                task("TEST-11", "Ready", parent="TEST-10", rank="0|i00003:"),
            ],
        ),
    )

    assert found == [
        tracked("M2", "TEST-10", ticket("TEST-11", *READY, rank="0|i00003:")),
        tracked("M3", "TEST-20", ticket("TEST-21", *READY, rank="0|i00002:")),
        tracked("M10", "TEST-30", ticket("TEST-31", *READY, rank="0|i00001:")),
    ]


async def test_the_listed_milestones_are_returned_even_when_finished(
    connect_project: Connect,
) -> None:
    found, _ = await read_one(
        connect_project,
        *milestone_board("M1", "Done"),
        milestones=["M1"],
    )

    assert found == [tracked("M1", "TEST-10", ticket("TEST-20", *DONE))]


@pytest.mark.parametrize(
    "labels",
    [
        pytest.param([], id="no-label"),
        pytest.param(["backend"], id="a-label-that-is-not-a-milestone"),
        pytest.param(["M"], id="no-number"),
        pytest.param(["m2"], id="another-case"),
        pytest.param(["M2x"], id="trailing-text"),
        pytest.param(["xM2"], id="leading-text"),
        pytest.param(["M2.1"], id="a-number-with-a-point"),
    ],
)
async def test_an_epic_without_a_label_that_fits_the_milestone_label_is_ignored(
    connect_project: Connect, labels: list[str]
) -> None:
    c = await connect_project(epics_exchange(epic("TEST-10", *labels)))

    found = await c.tracker.milestones("TEST")

    assert (found, len(c.replay.requests)) == ([], 1)


async def test_the_milestone_is_read_from_the_label_that_fits_among_others(
    connect_project: Connect,
) -> None:
    found, _ = await read_one(
        connect_project,
        epics_exchange(epic("TEST-10", "backend", "M7", "urgent")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], [task("TEST-11", "Ready", parent="TEST-10")]),
    )

    assert found == [tracked("M7", "TEST-10", ticket("TEST-11", *READY))]


async def test_the_milestone_label_of_the_project_tells_how_to_read_the_number(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        epics_exchange(epic("TEST-10", "ms-4", "M9")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], [task("TEST-11", "Ready", parent="TEST-10")]),
        model={"milestone_label": "ms-{n}"},
    )

    found = await c.tracker.milestones("TEST")

    assert found == [tracked("M4", "TEST-10", ticket("TEST-11", *READY))]


async def test_a_project_without_active_milestones_returns_an_empty_list(
    connect_project: Connect,
) -> None:
    found, requests = await read_one(connect_project, epics_exchange())

    assert (found, requests) == ([], [EPICS_SEARCH])


async def test_a_rank_is_the_text_of_the_rank_field(connect_project: Connect) -> None:
    found, _ = await read_one(
        connect_project, *one_epic_board(task("TEST-2", "Ready", rank="1|hzzzzz:"))
    )

    assert found == [
        tracked("M1", "TEST-1", ticket("TEST-2", *READY, rank="1|hzzzzz:")),
    ]


async def test_the_tickets_keep_the_order_of_the_search_by_rank(connect_project: Connect) -> None:
    found, _ = await read_one(
        connect_project,
        *one_epic_board(task("TEST-9", "Ready", rank="0|a:"), task("TEST-3", "Ready", rank="0|b:")),
    )

    assert found == [
        tracked(
            "M1",
            "TEST-1",
            ticket("TEST-9", *READY, rank="0|a:"),
            ticket("TEST-3", *READY, rank="0|b:"),
        )
    ]


async def test_the_search_answered_503_then_200_succeeds(connect_project: Connect) -> None:
    c = await connect_project(
        epics_exchange(status=503, times=1),
        epics_exchange(epic("TEST-10", "M2")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], [task("TEST-11", "Ready", parent="TEST-10")]),
    )

    found = await c.tracker.milestones("TEST")

    assert (found, len(c.replay.requests), c.sleeps) == (
        [tracked("M2", "TEST-10", ticket("TEST-11", *READY))],
        4,
        [0.5],
    )


async def test_the_search_answered_503_beyond_the_retries_raises_the_peer_did_not_answer_error(
    connect_project: Connect,
) -> None:
    c = await connect_project(epics_exchange(status=503), retries=1)

    with pytest.raises(PeerUnavailable) as raised:
        await c.tracker.milestones("TEST")

    assert (str(raised.value), raised.value.status, len(c.replay.requests)) == (
        "tracker did not answer: HTTP 503",
        503,
        2,
    )


async def test_a_refused_search_is_reported_with_its_status_and_messages(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        epics_exchange(
            status=400, body={"errorMessages": ["The value 'TEST' does not exist."], "errors": {}}
        )
    )

    with pytest.raises(UnexpectedAnswer) as raised:
        await c.tracker.milestones("TEST")

    assert str(raised.value) == "Jira answered 400: The value 'TEST' does not exist."


async def test_a_project_absent_from_the_configuration_is_reported(
    connect_project: Connect,
) -> None:
    c = await connect_project()

    with pytest.raises(UnconfiguredProject) as raised:
        await c.tracker.milestones("OTHER")

    assert (str(raised.value), c.replay.requests, isinstance(raised.value, JiraError)) == (
        'project "OTHER" is not in the configuration, or is disabled',
        [],
        True,
    )


def board_without_rank_field(field: Exchange) -> list[Exchange]:
    return [epics_exchange(epic("TEST-1", "M1")), field]


async def test_a_site_without_a_rank_field_is_reported(connect_project: Connect) -> None:
    c = await connect_project(
        *board_without_rank_field(
            Exchange("/rest/api/3/field", body=[{"id": "summary", "name": "Summary"}])
        )
    )

    with pytest.raises(UnrecognisedAnswer) as raised:
        await c.tracker.milestones("TEST")

    assert str(raised.value) == (
        'Jira\'s answer to milestones of "TEST" was not recognised: no rank field'
    )


@pytest.mark.parametrize(
    ("issues", "detail"),
    [
        pytest.param([{"fields": {"labels": ["M1"]}}], 'no "key"', id="epic-without-key"),
        pytest.param([{"key": "TEST-1"}], 'no "fields"', id="epic-without-fields"),
        pytest.param([{"key": "TEST-1", "fields": {}}], 'no "labels"', id="epic-without-labels"),
    ],
)
async def test_an_epic_not_in_the_expected_shape_is_reported(
    connect_project: Connect, issues: list[dict[str, Any]], detail: str
) -> None:
    c = await connect_project(epics_exchange(*issues))

    with pytest.raises(UnrecognisedAnswer) as raised:
        await c.tracker.milestones("TEST")

    assert str(raised.value) == (
        f'Jira\'s answer to milestones of "TEST" was not recognised: {detail}'
    )


async def test_a_search_answer_without_issues_is_reported(connect_project: Connect) -> None:
    c = await connect_project(epics_exchange(status=200, body={"total": 0}))

    with pytest.raises(UnrecognisedAnswer) as raised:
        await c.tracker.milestones("TEST")

    assert (
        str(raised.value)
        == 'Jira\'s answer to milestones of "TEST" was not recognised: no "issues"'
    )


def broken(field: str) -> dict[str, Any]:
    issue = task("TEST-2", "Ready")
    del issue["fields"][field]
    return issue


@pytest.mark.parametrize(
    ("issue", "detail"),
    [
        pytest.param(broken("status"), 'no "status"', id="without-status"),
        pytest.param(broken("parent"), 'no "parent"', id="without-parent"),
        pytest.param(broken("created"), 'no "created"', id="without-creation-time"),
        pytest.param(broken("issuelinks"), 'no "issuelinks"', id="without-links"),
        pytest.param(broken(RANK), f'no "{RANK}"', id="without-rank"),
        pytest.param(
            task("TEST-2", "Ready", rank=None), f'no rank in "{RANK}"', id="with-a-null-rank"
        ),
        pytest.param(
            task("TEST-2", "Ready", created="yesterday"),
            "no valid time in 'yesterday'",
            id="bad-time",
        ),
        pytest.param(
            task("TEST-2", "Ready", created="2026-10-02T09:00:00"),
            "no valid time in '2026-10-02T09:00:00'",
            id="time-without-zone",
        ),
        pytest.param(
            task("TEST-2", "Ready", histories=[history("soon", "Ready")]),
            "no valid time in 'soon'",
            id="bad-time-in-the-changelog",
        ),
    ],
)
async def test_a_ticket_not_in_the_expected_shape_is_reported(
    connect_project: Connect, issue: dict[str, Any], detail: str
) -> None:
    c = await connect_project(*one_epic_board(issue))

    with pytest.raises(UnrecognisedAnswer) as raised:
        await c.tracker.milestones("TEST")

    assert str(raised.value) == (
        f'Jira\'s answer to milestones of "TEST" was not recognised: {detail}'
    )


def search_exchange(jql: str, fields: list[str], issues: list[dict[str, Any]]) -> Exchange:
    """A search whose JQL is written out, for the tests that vary the project's issue types."""
    return Exchange(
        SEARCH,
        method="POST",
        request_body={
            "jql": jql,
            "fields": fields,
            "maxResults": PAGE,
            **({"expand": "changelog"} if "parent in" in jql else {}),
        },
        body={"issues": issues},
    )


@pytest.mark.parametrize(
    ("epic_type", "task_type", "epics_jql", "tasks_jql"),
    [
        pytest.param(
            "Initiative",
            "Story",
            'project = "TEST" AND issuetype = "Initiative"',
            'project = "TEST" AND issuetype = "Story" AND parent in (TEST-1) ORDER BY Rank ASC',
            id="other-names",
        ),
        pytest.param(
            'Ep"ic\\',
            'Ta\\"sk',
            'project = "TEST" AND issuetype = "Ep\\"ic\\\\"',
            'project = "TEST" AND issuetype = "Ta\\\\\\"sk" AND parent in (TEST-1)'
            " ORDER BY Rank ASC",
            id="quote-and-backslash-escaped",
        ),
    ],
)
async def test_the_searches_use_the_issue_types_of_the_project_mapping(
    connect_project: Connect, epic_type: str, task_type: str, epics_jql: str, tasks_jql: str
) -> None:
    c = await connect_project(
        search_exchange(epics_jql, ["labels"], [epic("TEST-1", "M1")]),
        rank_field_exchange(),
        search_exchange(tasks_jql, TICKET_FIELDS, [task("TEST-2", "Ready")]),
        model={"milestone_issue_type": epic_type, "ticket_issue_type": task_type},
    )

    found = await c.tracker.milestones("TEST")

    assert (found, [r.body["jql"] for r in c.replay.requests if r.body]) == (
        [tracked("M1", "TEST-1", ticket("TEST-2", *READY))],
        [epics_jql, tasks_jql],
    )


async def test_auto_returns_only_the_active_milestones_among_active_finished_and_not_ready_ones(
    connect_project: Connect,
) -> None:
    """Tickets of three milestones come on one search; only the active one is returned."""
    finished = task(
        "TEST-11",
        "Done",
        parent="TEST-10",
        links=[link("Blocks", inward="TEST-99")],
    )
    started = task(
        "TEST-21",
        "Ready",
        parent="TEST-20",
        rank="0|i00002:",
        links=[link("Blocks", inward="TEST-11")],
    )
    queued = task(
        "TEST-22",
        "Backlog",
        parent="TEST-20",
        rank="0|i00004:",
        links=[link("Blocks", inward="TEST-21")],
    )
    first_not_ready = task("TEST-31", "Backlog", parent="TEST-30", rank="0|i00003:")
    second_not_ready = task("TEST-32", "Backlog", parent="TEST-30", rank="0|i00005:")

    found, requests = await read_one(
        connect_project,
        epics_exchange(epic("TEST-30", "M3"), epic("TEST-20", "M2"), epic("TEST-10", "M1")),
        rank_field_exchange(),
        tickets_exchange(
            ["TEST-30", "TEST-20", "TEST-10"],
            [finished, started, first_not_ready, queued, second_not_ready],
        ),
    )

    assert (found, requests) == (
        [
            tracked(
                "M2",
                "TEST-20",
                ticket(
                    "TEST-21",
                    *READY,
                    rank="0|i00002:",
                    dependencies=(dependency("TEST-11", "M1", WorkflowState.FINISHED),),
                ),
                ticket(
                    "TEST-22",
                    *BACKLOG,
                    rank="0|i00004:",
                    dependencies=(dependency("TEST-21", "M2", WorkflowState.READY_TO_PICK),),
                ),
            )
        ],
        [EPICS_SEARCH, RANK_FIELD, ticket_search("TEST-30", "TEST-20", "TEST-10")],
    )


async def test_a_blocker_outside_the_milestones_in_a_status_absent_from_the_mapping_is_unknown(
    connect_project: Connect,
) -> None:
    blocked = task("TEST-12", "Ready", parent="TEST-10", links=[link("Blocks", inward="TEST-3")])

    found, _ = await read_one(
        connect_project,
        epics_exchange(epic("TEST-1", "M1"), epic("TEST-10", "M2")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], [blocked]),
        blockers_exchange(["TEST-3"], [blocker("TEST-3", "Waiting for vendor", "TEST-1")]),
        milestones=["M2"],
    )

    assert found == [
        tracked(
            "M2",
            "TEST-10",
            ticket(
                "TEST-12",
                *READY,
                dependencies=(dependency("TEST-3", "M1", WorkflowState.UNKNOWN),),
            ),
        )
    ]


async def test_two_tickets_blocked_by_the_same_outside_ticket_both_get_the_dependency(
    connect_project: Connect,
) -> None:
    first = task("TEST-12", "Ready", parent="TEST-10", links=[link("Blocks", inward="TEST-3")])
    second = task(
        "TEST-13",
        "Ready",
        parent="TEST-10",
        rank="0|i00001:",
        links=[link("Blocks", inward="TEST-3")],
    )
    shared = (dependency("TEST-3", "M1", WorkflowState.FINISHED),)

    found, _ = await read_one(
        connect_project,
        epics_exchange(epic("TEST-1", "M1"), epic("TEST-10", "M2")),
        rank_field_exchange(),
        tickets_exchange(["TEST-10"], [first, second]),
        blockers_exchange(["TEST-3"], [blocker("TEST-3", "Done", "TEST-1")]),
        milestones=["M2"],
    )

    assert found == [
        tracked(
            "M2",
            "TEST-10",
            ticket("TEST-12", *READY, dependencies=shared),
            ticket("TEST-13", *READY, rank="0|i00001:", dependencies=shared),
        )
    ]


async def test_a_blocker_linked_twice_is_one_dependency(connect_project: Connect) -> None:
    blocked = task(
        "TEST-2",
        "Ready",
        links=[link("Blocks", inward="TEST-3"), link("Blocks", inward="TEST-3")],
    )
    done = task("TEST-3", "Done", rank="0|i00001:")

    found, _ = await read_one(connect_project, *one_epic_board(blocked, done))

    assert found[0].tickets[0].dependencies == (dependency("TEST-3", "M1", WorkflowState.FINISHED),)


async def test_requested_milestone_includes_finished_tickets_in_auto_scope(
    connect_project: Connect,
) -> None:
    c = await connect_project(*one_epic_board(task("TEST-2", "Done")))
    assert await c.tracker.milestone("TEST", Milestone("M1")) == tracked(
        "M1", "TEST-1", ticket("TEST-2", *DONE)
    )


async def test_requested_milestone_refuses_an_unconfigured_project(
    connect_project: Connect,
) -> None:
    c = await connect_project()
    with pytest.raises(UnconfiguredProject) as raised:
        await c.tracker.milestone("UNKNOWN", Milestone("M1"))
    assert str(raised.value) == 'project "UNKNOWN" is not in the configuration, or is disabled'


async def test_requested_milestone_does_not_resolve_outside_blockers(
    connect_project: Connect,
) -> None:
    blocked = task("TEST-2", "Done", links=[link("Blocks", inward="TEST-3")])
    c = await connect_project(*one_epic_board(blocked), blockers_exchange(["TEST-3"], []))
    assert await c.tracker.milestone("TEST", Milestone("M1")) == tracked(
        "M1", "TEST-1", ticket("TEST-2", *DONE)
    )
