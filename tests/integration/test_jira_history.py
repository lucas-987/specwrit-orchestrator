from datetime import UTC, datetime
from typing import Any

import pytest

from orchestrator.adapters.tracker_jira.errors import UnconfiguredProject, UnrecognisedAnswer
from orchestrator.core.model.tracker_actions import Refused, StatusEntry
from orchestrator.core.model.values import TicketKey
from orchestrator.core.model.workflow import WorkflowState
from support.jira_connect import Connect, get
from support.jira_moves import CREATED, ISSUE_QUERY, issue_exchange, issue_path
from support.jira_replay import Exchange

TICKET = TicketKey("TEST-10")
CREATION = datetime(2026, 10, 1, 8, tzinfo=UTC)


def change(created: str, source: str, target: str) -> dict[str, Any]:
    return {
        "created": created,
        "items": [{"field": "status", "fromString": source, "toString": target}],
    }


def second_page(total: int, *histories: dict[str, Any], start: int = 1) -> Exchange:
    return Exchange(
        f"{issue_path('TEST-10')}/changelog",
        query={"startAt": str(start), "maxResults": "100"},
        body={"total": total, "values": list(histories)},
    )


def at(day: int, hour: int) -> datetime:
    return datetime(2026, 10, day, hour, tzinfo=UTC)


async def test_a_ticket_with_several_status_changes_gives_its_states_oldest_first_from_creation(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "In Review",
            histories=[
                change("2026-10-02T09:00:00.000+0000", "Backlog", "Ready"),
                change("2026-10-03T10:00:00.000+0000", "Ready", "In Progress"),
                change("2026-10-04T11:00:00.000+0000", "In Progress", "In Review"),
            ],
        )
    )

    history = await c.tracker.history_of(TICKET)

    assert (history, c.replay.requests) == (
        [
            StatusEntry(state=WorkflowState.NOT_READY, entered_at=CREATION),
            StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=at(2, 9)),
            StatusEntry(state=WorkflowState.BEING_WORKED, entered_at=at(3, 10)),
            StatusEntry(state=WorkflowState.AWAITING_REVIEW, entered_at=at(4, 11)),
        ],
        [get(issue_path("TEST-10"), ISSUE_QUERY)],
    )


async def test_the_changes_are_given_oldest_first_whatever_the_order_jira_lists_them(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "In Progress",
            histories=[
                change("2026-10-03T10:00:00.000+0000", "Ready", "In Progress"),
                change("2026-10-02T09:00:00.000+0000", "Backlog", "Ready"),
            ],
        )
    )

    history = await c.tracker.history_of(TICKET)

    assert history == [
        StatusEntry(state=WorkflowState.NOT_READY, entered_at=CREATION),
        StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=at(2, 9)),
        StatusEntry(state=WorkflowState.BEING_WORKED, entered_at=at(3, 10)),
    ]


async def test_two_changes_at_the_same_time_keep_the_order_jira_lists_them(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "In Progress",
            histories=[
                change("2026-10-02T09:00:00.000+0000", "Backlog", "Ready"),
                change("2026-10-02T09:00:00.000+0000", "Ready", "In Progress"),
            ],
        )
    )

    history = await c.tracker.history_of(TICKET)

    assert history == [
        StatusEntry(state=WorkflowState.NOT_READY, entered_at=CREATION),
        StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=at(2, 9)),
        StatusEntry(state=WorkflowState.BEING_WORKED, entered_at=at(2, 9)),
    ]


async def test_a_later_status_change_with_no_target_is_unusable(
    connect_project: Connect,
) -> None:
    later = {
        "created": "2026-10-03T10:00:00.000+0000",
        "items": [{"field": "status", "fromString": "Ready"}],
    }
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "Ready",
            histories=[change("2026-10-02T09:00:00.000+0000", "Backlog", "Ready"), later],
        )
    )

    with pytest.raises(UnrecognisedAnswer) as raised:
        await c.tracker.history_of(TICKET)

    assert str(raised.value) == (
        'Jira\'s answer to history_of of "TEST-10" was not recognised: '
        'a status change of "TEST-10" has no target'
    )


async def test_a_changelog_over_two_pages_gives_the_changes_of_both(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "In Progress",
            histories=[change("2026-10-02T09:00:00.000+0000", "Backlog", "Ready")],
            total=2,
        ),
        second_page(2, change("2026-10-03T10:00:00.000+0000", "Ready", "In Progress")),
    )

    history = await c.tracker.history_of(TICKET)

    assert (history, c.replay.requests) == (
        [
            StatusEntry(state=WorkflowState.NOT_READY, entered_at=CREATION),
            StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=at(2, 9)),
            StatusEntry(state=WorkflowState.BEING_WORKED, entered_at=at(3, 10)),
        ],
        [
            get(issue_path("TEST-10"), ISSUE_QUERY),
            get(f"{issue_path('TEST-10')}/changelog", {"startAt": "1", "maxResults": "100"}),
        ],
    )


async def test_an_issue_with_no_status_change_has_its_current_status_at_its_creation(
    connect_project: Connect,
) -> None:
    c = await connect_project(issue_exchange("TEST-10", "Ready", created=CREATED))

    assert await c.tracker.history_of(TICKET) == [
        StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=CREATION)
    ]


async def test_a_history_item_changing_another_field_than_the_status_is_ignored(
    connect_project: Connect,
) -> None:
    assignee = {
        "created": "2026-10-02T08:00:00.000+0000",
        "items": [{"field": "assignee", "fromString": None, "toString": "Ada"}],
    }
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "Ready",
            histories=[assignee, change("2026-10-02T09:00:00.000+0000", "Backlog", "Ready")],
        )
    )

    assert await c.tracker.history_of(TICKET) == [
        StatusEntry(state=WorkflowState.NOT_READY, entered_at=CREATION),
        StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=at(2, 9)),
    ]


async def test_an_unmapped_status_gives_the_unknown_state(connect_project: Connect) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "Ready",
            histories=[
                change("2026-10-02T09:00:00.000+0000", "Parked", "Waiting"),
                change("2026-10-03T09:00:00.000+0000", "Waiting", "Ready"),
            ],
        )
    )

    history = await c.tracker.history_of(TICKET)

    assert history == [
        StatusEntry(state=WorkflowState.UNKNOWN, entered_at=CREATION),
        StatusEntry(state=WorkflowState.UNKNOWN, entered_at=at(2, 9)),
        StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=at(3, 9)),
    ]


async def test_a_changelog_page_that_gives_fewer_entries_than_the_total_promises_is_unusable(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "Ready",
            histories=[change("2026-10-02T09:00:00.000+0000", "Backlog", "Ready")],
            total=2,
        ),
        second_page(2),
    )

    with pytest.raises(UnrecognisedAnswer) as raised:
        await c.tracker.history_of(TICKET)

    assert str(raised.value) == (
        'Jira\'s answer to history_of of "TEST-10" was not recognised: '
        'the changelog of "TEST-10" ends before its 2 changes'
    )


@pytest.mark.parametrize(
    ("item", "detail"),
    [
        (
            {"field": "status", "fromString": "Backlog"},
            'a status change of "TEST-10" has no target',
        ),
        ({"field": "status", "toString": "Ready"}, 'a status change of "TEST-10" has no source'),
    ],
    ids=["no target", "no source"],
)
async def test_a_status_change_that_names_no_status_is_unusable(
    connect_project: Connect, item: dict[str, Any], detail: str
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "Ready",
            histories=[{"created": "2026-10-02T09:00:00.000+0000", "items": [item]}],
        )
    )

    with pytest.raises(UnrecognisedAnswer) as raised:
        await c.tracker.history_of(TICKET)

    assert str(raised.value) == (
        f'Jira\'s answer to history_of of "TEST-10" was not recognised: {detail}'
    )


async def test_the_history_of_an_issue_the_tracker_does_not_know_is_refused(
    connect_project: Connect,
) -> None:
    c = await connect_project(Exchange.recorded("issue-test-99-unknown"))

    assert await c.tracker.history_of(TicketKey("TEST-99")) == Refused()


async def test_the_history_of_an_issue_of_a_project_not_in_the_configuration_is_reported(
    connect_project: Connect,
) -> None:
    c = await connect_project()

    with pytest.raises(UnconfiguredProject):
        await c.tracker.history_of(TicketKey("OTHER-1"))


def instant(day: int, hour: int, minute: int, second: int, millisecond: int) -> datetime:
    return datetime(2026, 10, day, hour, minute, second, millisecond * 1000, tzinfo=UTC)


async def test_the_recorded_history_of_a_ticket_ignores_the_changes_of_other_fields(
    connect_project: Connect,
) -> None:
    """Jira lists the changelog newest first and mixes link changes with status changes."""
    c = await connect_project(Exchange.recorded("issue-test-2-in-review"))

    history = await c.tracker.history_of(TicketKey("TEST-2"))

    assert (history, c.replay.requests) == (
        [
            StatusEntry(state=WorkflowState.NOT_READY, entered_at=instant(25, 23, 57, 22, 55)),
            StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=instant(25, 23, 58, 32, 549)),
            StatusEntry(state=WorkflowState.BEING_WORKED, entered_at=instant(25, 23, 58, 41, 471)),
            StatusEntry(
                state=WorkflowState.AWAITING_REVIEW, entered_at=instant(25, 23, 58, 43, 358)
            ),
        ],
        [get(issue_path("TEST-2"), ISSUE_QUERY)],
    )


async def test_the_recorded_history_of_a_ticket_that_entered_a_status_several_times(
    connect_project: Connect,
) -> None:
    c = await connect_project(Exchange.recorded("issue-test-6-in-progress"))

    history = await c.tracker.history_of(TicketKey("TEST-6"))

    ready = WorkflowState.READY_TO_PICK
    working = WorkflowState.BEING_WORKED
    blocked = WorkflowState.NEEDS_HUMAN
    assert not isinstance(history, Refused)
    assert [(entry.state, entry.entered_at) for entry in history] == [
        (WorkflowState.NOT_READY, instant(30, 20, 37, 55, 551)),
        (ready, instant(30, 20, 38, 12, 48)),
        (working, instant(30, 20, 38, 33, 122)),
        (blocked, instant(30, 20, 38, 39, 159)),
        (ready, instant(30, 20, 38, 50, 149)),
        (working, instant(30, 20, 52, 1, 93)),
        (blocked, instant(30, 20, 52, 2, 563)),
        (ready, instant(30, 20, 52, 3, 392)),
        (working, instant(30, 20, 53, 1, 448)),
        (blocked, instant(30, 20, 53, 3, 132)),
        (ready, instant(30, 20, 53, 3, 938)),
        (working, instant(30, 20, 57, 51, 735)),
        (blocked, instant(30, 20, 57, 53, 256)),
        (ready, instant(30, 21, 1, 2, 556)),
        (working, instant(30, 21, 1, 41, 956)),
        (blocked, instant(30, 21, 1, 44, 99)),
        (ready, instant(30, 21, 1, 45, 226)),
        (working, instant(30, 21, 3, 53, 552)),
    ]


async def test_the_recorded_history_of_a_ticket_that_never_changed_status_is_its_creation(
    connect_project: Connect,
) -> None:
    c = await connect_project(Exchange.recorded("issue-test-7-backlog"))

    history = await c.tracker.history_of(TicketKey("TEST-7"))

    assert history == [
        StatusEntry(state=WorkflowState.NOT_READY, entered_at=instant(30, 20, 57, 27, 106))
    ]
