from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.errors import (
    AnswerLost,
    ConflictingUpdate,
    TransitionUnconfirmed,
    UnconfiguredProject,
    UnexpectedAnswer,
    UnrecognisedAnswer,
)
from orchestrator.core.model.tracker_actions import IssueState, Moved, Posted, Refused
from orchestrator.core.model.values import TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from support.jira_connect import Connect, get, post
from support.jira_moves import (
    ISSUE_QUERY,
    comment_exchange,
    entry,
    issue_exchange,
    issue_path,
    offered_exchange,
    transition_exchange,
)
from support.jira_replay import Exchange

TICKET = TicketKey("TEST-10")
RECORDED = TicketKey("TEST-6")
ENTERED_READY = datetime(2026, 10, 2, 9, 30, tzinfo=UTC)
ENTERED_IN_PROGRESS = datetime(2026, 10, 21, 10, 15, tzinfo=UTC)
# The entry times of the recorded issue TEST-6, whose changelog Jira lists newest first.
RECORDED_IN_PROGRESS = datetime(2026, 10, 30, 21, 3, 53, 552000, tzinfo=UTC)
CREATED = datetime(2026, 10, 1, 8, tzinfo=UTC)


def recorded(*names: str) -> list[Exchange]:
    return [Exchange.recorded(name) for name in names]


def read_issue(key: str = "TEST-10") -> Any:
    return get(issue_path(key), ISSUE_QUERY)


def read_transitions(key: str = "TEST-10") -> Any:
    return get(f"{issue_path(key)}/transitions")


def send_transition(transition_id: str, key: str = "TEST-10") -> Any:
    return post(f"{issue_path(key)}/transitions", {"transition": {"id": transition_id}})


def send_comment(content: list[dict[str, Any]], key: str = "TEST-10") -> Any:
    body = {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": content}]}
    return post(f"{issue_path(key)}/comment", {"body": body})


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def adf(value: str) -> dict[str, Any]:
    return {
        "type": "doc",
        "version": 1,
        "content": [{"type": "paragraph", "content": [text(value)]}],
    }


@pytest.mark.scenario("M2-S08")
async def test_a_move_is_made_on_the_board_by_its_configured_name_with_its_fixed_comment(
    connect_project: Connect,
) -> None:
    """A move is made on the board by its configured name, with its fixed comment."""
    c = await connect_project(
        replace(Exchange.recorded("issue-test-6-ready"), times=1),
        *recorded(
            "transitions-test-6-ready",
            "transition-test-6-start",
            "issue-test-6-in-progress",
            "comment-test-6-posted",
        ),
    )

    moved = await c.tracker.move(RECORDED, TransitionKey.START)
    posted = await c.tracker.comment(RECORDED, "Picked up")
    state = await c.tracker.state_of(RECORDED)

    assert (moved, posted, state) == (
        Moved(entered_at=RECORDED_IN_PROGRESS),
        Posted(),
        IssueState(state=WorkflowState.BEING_WORKED, entered_at=RECORDED_IN_PROGRESS),
    )
    assert c.replay.requests == [
        read_issue("TEST-6"),
        read_transitions("TEST-6"),
        send_transition("3", "TEST-6"),
        read_issue("TEST-6"),
        send_comment([text("Picked up")], "TEST-6"),
        read_issue("TEST-6"),
    ]


# (transition, configured name, status before, status after) of the board the minimal
# configuration maps.
BOARD = [
    (TransitionKey.START, "Start", "Ready", "In Progress"),
    (TransitionKey.RESUME, "Resume", "Changes Requested", "In Progress"),
    (TransitionKey.SUBMIT, "Submit for review", "In Progress", "In Review"),
    (TransitionKey.BLOCK, "Block", "In Progress", "Blocked"),
    (TransitionKey.FINISH, "Complete", "In Review", "Done"),
]
BOARD_IDS = ["start", "resume", "submit", "block", "finish"]


async def test_a_move_waits_for_its_status_change_in_the_changelog(
    connect_project: Connect,
) -> None:
    previous = entry("2026-10-02T09:30:00.000+0000", "Ready")
    moved_entry = entry("2026-10-21T10:15:00.000+0000", "In Progress")
    c = await connect_project(
        issue_exchange("TEST-10", "Ready", histories=[previous], times=1),
        issue_exchange("TEST-10", "In Progress", histories=[previous], times=1),
        issue_exchange("TEST-10", "In Progress", histories=[previous, moved_entry]),
        offered_exchange("TEST-10", ("7", "Start")),
        transition_exchange("TEST-10", "7"),
    )

    moved = await c.tracker.move(TICKET, TransitionKey.START)

    assert moved == Moved(entered_at=ENTERED_IN_PROGRESS)
    assert c.replay.requests == [
        read_issue(),
        read_transitions(),
        send_transition("7"),
        read_issue(),
        read_issue(),
    ]


async def test_a_move_without_a_visible_changelog_entry_stays_unconfirmed(
    connect_project: Connect,
) -> None:
    previous = entry("2026-10-02T09:30:00.000+0000", "Ready")
    c = await connect_project(
        issue_exchange("TEST-10", "Ready", histories=[previous], times=1),
        issue_exchange("TEST-10", "In Progress", histories=[previous]),
        offered_exchange("TEST-10", ("7", "Start")),
        transition_exchange("TEST-10", "7"),
    )
    with pytest.raises(TransitionUnconfirmed) as error:
        await c.tracker.move(TICKET, TransitionKey.START)
    assert str(error.value) == 'the transition "start" of "TEST-10" is not yet visible in Jira'
    assert c.replay.requests == [
        read_issue(), read_transitions(), send_transition("7"),
        read_issue(), read_issue(), read_issue(), read_issue(), read_issue(),
    ]
    assert c.sleeps == [1, 1, 1, 1]


async def test_a_target_entry_at_the_previous_entry_time_is_not_the_new_transition(
    connect_project: Connect,
) -> None:
    previous = entry("2026-10-02T09:30:00.000+0000", "Ready")
    same_time = entry("2026-10-02T09:30:00.000+0000", "In Progress")
    moved = entry("2026-10-21T10:15:00.000+0000", "In Progress")
    c = await connect_project(
        issue_exchange("TEST-10", "Ready", histories=[previous], times=1),
        issue_exchange("TEST-10", "In Progress", histories=[same_time], times=1),
        issue_exchange("TEST-10", "In Progress", histories=[previous, moved]),
        offered_exchange("TEST-10", ("7", "Start")),
        transition_exchange("TEST-10", "7"),
    )

    assert await c.tracker.move(TICKET, TransitionKey.START) == Moved(
        entered_at=ENTERED_IN_PROGRESS
    )
    assert c.replay.requests == [
        read_issue(), read_transitions(), send_transition("7"), read_issue(), read_issue()
    ]


@pytest.mark.parametrize(("transition", "name", "before", "after"), BOARD, ids=BOARD_IDS)
async def test_each_transition_is_sent_by_the_id_of_the_offered_one_with_its_configured_name(
    connect_project: Connect, transition: TransitionKey, name: str, before: str, after: str
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", before, times=1),
        issue_exchange("TEST-10", after, histories=[entry("2026-10-21T10:15:00.000+0000", after)]),
        offered_exchange("TEST-10", ("1", "Another one"), ("7", name), ("9", "Yet another")),
        transition_exchange("TEST-10", "7"),
    )

    moved = await c.tracker.move(TICKET, transition)

    assert moved == Moved(entered_at=ENTERED_IN_PROGRESS)
    assert c.replay.requests == [
        read_issue(),
        read_transitions(),
        send_transition("7"),
        read_issue(),
    ]


@pytest.mark.parametrize(
    "offered", ["START", "  Start  ", "start"], ids=["upper", "spaces", "lower"]
)
async def test_the_offered_transition_is_found_ignoring_case_and_surrounding_spaces(
    connect_project: Connect, offered: str
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready", times=1),
        issue_exchange(
            "TEST-10",
            "In Progress",
            histories=[entry("2026-10-21T10:15:00.000+0000", "In Progress")],
        ),
        offered_exchange("TEST-10", ("7", offered)),
        transition_exchange("TEST-10", "7"),
    )

    moved = await c.tracker.move(TICKET, TransitionKey.START)

    assert moved == Moved(entered_at=ENTERED_IN_PROGRESS)


async def test_the_first_of_two_transitions_with_the_configured_name_is_sent(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready", times=1),
        issue_exchange(
            "TEST-10",
            "In Progress",
            histories=[entry("2026-10-21T10:15:00.000+0000", "In Progress")],
        ),
        offered_exchange("TEST-10", ("3", "Start"), ("7", " START ")),
        transition_exchange("TEST-10", "3"),
    )

    moved = await c.tracker.move(TICKET, TransitionKey.START)

    assert (moved, c.replay.requests) == (
        Moved(entered_at=ENTERED_IN_PROGRESS),
        [read_issue(), read_transitions(), send_transition("3"), read_issue()],
    )


async def test_a_name_only_part_of_the_configured_one_is_not_the_transition(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "In Progress"),
        offered_exchange("TEST-10", ("7", "Submit")),
    )

    refused = await c.tracker.move(TICKET, TransitionKey.SUBMIT)

    assert (refused, c.replay.requests) == (Refused(), [read_issue(), read_transitions()])


async def test_a_transition_the_issue_does_not_offer_in_its_status_is_refused_and_not_sent(
    connect_project: Connect,
) -> None:
    c = await connect_project(*recorded("issue-test-2-in-review", "transitions-test-2-in-review"))

    refused = await c.tracker.move(TicketKey("TEST-2"), TransitionKey.START)

    assert (refused, c.replay.requests) == (
        Refused(),
        [read_issue("TEST-2"), read_transitions("TEST-2")],
    )


async def test_an_issue_that_offers_no_transition_at_all_is_refused(
    connect_project: Connect,
) -> None:
    c = await connect_project(issue_exchange("TEST-10", "Done"), offered_exchange("TEST-10"))

    refused = await c.tracker.move(TICKET, TransitionKey.START)

    assert (refused, c.replay.requests) == (Refused(), [read_issue(), read_transitions()])


async def test_a_move_on_an_issue_the_tracker_does_not_know_is_refused(
    connect_project: Connect,
) -> None:
    c = await connect_project(*recorded("issue-test-99-unknown"))

    refused = await c.tracker.move(TicketKey("TEST-99"), TransitionKey.START)

    assert (refused, c.replay.requests) == (Refused(), [read_issue("TEST-99")])


async def test_a_move_on_an_issue_that_vanishes_before_its_transitions_are_read_is_refused(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready"),
        Exchange(f"{issue_path('TEST-10')}/transitions", status=404, body={"errorMessages": []}),
    )

    refused = await c.tracker.move(TICKET, TransitionKey.START)

    assert (refused, c.replay.requests) == (Refused(), [read_issue(), read_transitions()])


@pytest.mark.parametrize(("transition", "after"), [(b[0], b[3]) for b in BOARD], ids=BOARD_IDS)
async def test_an_issue_already_in_the_target_state_is_not_moved_and_answers_its_entry_time(
    connect_project: Connect, transition: TransitionKey, after: str
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", after, histories=[entry("2026-10-02T09:30:00.000+0000", after)])
    )

    moved = await c.tracker.move(TICKET, transition)

    assert (moved, c.replay.requests) == (Moved(entered_at=ENTERED_READY), [read_issue()])


async def test_an_issue_in_another_status_of_the_target_state_is_not_moved(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10", "In QA", histories=[entry("2026-10-02T09:30:00.000+0000", "In QA")]
        ),
        states={"awaiting_review": ["In Review", "In QA"]},
    )

    moved = await c.tracker.move(TICKET, TransitionKey.SUBMIT)

    assert (moved, c.replay.requests) == (Moved(entered_at=ENTERED_READY), [read_issue()])


async def test_the_status_of_the_target_state_is_compared_ignoring_case_and_spaces(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            " in progress ",
            histories=[entry("2026-10-02T09:30:00.000+0000", " in progress ")],
        )
    )

    moved = await c.tracker.move(TICKET, TransitionKey.START)

    assert (moved, c.replay.requests) == (Moved(entered_at=ENTERED_READY), [read_issue()])


async def test_a_transition_answered_503_is_not_retried_and_raises_the_peer_did_not_answer_error(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready"),
        offered_exchange("TEST-10", ("11", "Start")),
        transition_exchange("TEST-10", "11", status=503),
    )

    with pytest.raises(PeerUnavailable) as raised:
        await c.tracker.move(TICKET, TransitionKey.START)

    assert (str(raised.value), raised.value.status, raised.value.answer_lost) == (
        "tracker did not answer: HTTP 503",
        503,
        False,
    )
    assert c.replay.requests == [
        read_issue(),
        read_transitions(),
        send_transition("11"),
    ]
    assert c.sleeps == []


async def test_a_transition_whose_answer_times_out_raises_the_answer_lost_error(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready"),
        offered_exchange("TEST-10", ("11", "Start")),
        transition_exchange("TEST-10", "11", hang=True),
        timeout=timedelta(milliseconds=50),
    )

    with pytest.raises(AnswerLost) as raised:
        await c.tracker.move(TICKET, TransitionKey.START)

    assert str(raised.value) == (
        'the answer of Jira to the move "start" of "TEST-10" was lost (timeout): '
        "it may have been applied"
    )
    assert c.replay.requests == [
        read_issue(),
        read_transitions(),
        send_transition("11"),
    ]
    assert c.sleeps == []


@pytest.mark.parametrize("status", [300, 399, 400, 403, 404], ids=str)
async def test_a_transition_the_tracker_does_not_accept_is_refused(
    connect_project: Connect, status: int
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready"),
        offered_exchange("TEST-10", ("11", "Start")),
        transition_exchange("TEST-10", "11", status=status, body={"errorMessages": ["No."]}),
    )

    refused = await c.tracker.move(TICKET, TransitionKey.START)

    assert (refused, c.replay.requests) == (
        Refused(),
        [read_issue(), read_transitions(), send_transition("11")],
    )


async def test_a_transition_answered_409_is_a_conflict_that_is_neither_a_refusal_nor_a_failure(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready"),
        offered_exchange("TEST-10", ("11", "Start")),
        transition_exchange("TEST-10", "11", status=409, body={"errorMessages": ["Conflict."]}),
    )

    with pytest.raises(ConflictingUpdate) as raised:
        await c.tracker.move(TICKET, TransitionKey.START)

    assert (str(raised.value), c.replay.requests, c.sleeps) == (
        'Jira answered 409 to the move "start" of "TEST-10": the update conflicts with another',
        [read_issue(), read_transitions(), send_transition("11")],
        [],
    )


@pytest.mark.parametrize("status", [200, 201, 204, 299], ids=str)
async def test_a_transition_the_tracker_accepts_is_a_move(
    connect_project: Connect, status: int
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready", times=1),
        issue_exchange(
            "TEST-10",
            "In Progress",
            histories=[entry("2026-10-21T10:15:00.000+0000", "In Progress")],
        ),
        offered_exchange("TEST-10", ("11", "Start")),
        transition_exchange("TEST-10", "11", status=status),
    )

    moved = await c.tracker.move(TICKET, TransitionKey.START)

    assert (moved, c.replay.requests) == (
        Moved(entered_at=ENTERED_IN_PROGRESS),
        [read_issue(), read_transitions(), send_transition("11"), read_issue()],
    )


@pytest.mark.parametrize(
    ("status", "reason"),
    [(429, "HTTP 429"), (401, "credentials refused (HTTP 401)")],
    ids=["429", "401"],
)
async def test_a_transition_answered_429_or_401_raises_the_peer_did_not_answer_error(
    connect_project: Connect, status: int, reason: str
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready"),
        offered_exchange("TEST-10", ("11", "Start")),
        transition_exchange("TEST-10", "11", status=status),
    )

    with pytest.raises(PeerUnavailable) as raised:
        await c.tracker.move(TICKET, TransitionKey.START)

    assert (str(raised.value), raised.value.answer_lost, c.sleeps) == (
        f"tracker did not answer: {reason}",
        False,
        [],
    )
    assert c.replay.requests == [read_issue(), read_transitions(), send_transition("11")]


async def test_a_transition_whose_connection_drops_raises_the_answer_lost_error(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready"),
        offered_exchange("TEST-10", ("11", "Start")),
        transition_exchange("TEST-10", "11", drop=True),
    )

    with pytest.raises(AnswerLost) as raised:
        await c.tracker.move(TICKET, TransitionKey.START)

    assert str(raised.value) == (
        'the answer of Jira to the move "start" of "TEST-10" was lost (network error): '
        "it may have been applied"
    )
    assert c.replay.requests == [read_issue(), read_transitions(), send_transition("11")]
    assert c.sleeps == []


async def test_an_issue_unreadable_after_the_transition_raises_the_peer_did_not_answer_error(
    connect_project: Connect,
) -> None:
    # The move was made: the caller re-applies it, which is a no-op in the target state.
    c = await connect_project(
        issue_exchange("TEST-10", "Ready", times=1),
        issue_exchange("TEST-10", "In Progress", status=503),
        offered_exchange("TEST-10", ("11", "Start")),
        transition_exchange("TEST-10", "11"),
        retries=0,
    )

    with pytest.raises(PeerUnavailable) as raised:
        await c.tracker.move(TICKET, TransitionKey.START)

    assert str(raised.value) == "tracker did not answer: HTTP 503"
    assert c.replay.requests == [
        read_issue(),
        read_transitions(),
        send_transition("11"),
        read_issue(),
    ]


async def test_an_issue_that_vanishes_after_the_transition_is_refused(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready", times=1),
        issue_exchange("TEST-10", "Ready", status=404, body={"errorMessages": ["No."]}),
        offered_exchange("TEST-10", ("11", "Start")),
        transition_exchange("TEST-10", "11"),
    )

    refused = await c.tracker.move(TICKET, TransitionKey.START)

    assert (refused, c.replay.requests) == (
        Refused(),
        [read_issue(), read_transitions(), send_transition("11"), read_issue()],
    )


async def test_a_read_of_the_issue_refused_with_another_status_is_reported(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange("TEST-10", "Ready", status=403, body={"errorMessages": ["No permission."]})
    )

    with pytest.raises(UnexpectedAnswer) as raised:
        await c.tracker.move(TICKET, TransitionKey.START)

    assert str(raised.value) == "Jira answered 403: No permission."


@pytest.mark.parametrize(
    ("exchanges", "detail"),
    [
        ([issue_exchange("TEST-10", "Ready", body={"key": "TEST-10"})], 'no "fields"'),
        (
            [
                issue_exchange("TEST-10", "Ready"),
                offered_exchange("TEST-10", body={"values": []}),
            ],
            'no "transitions"',
        ),
        (
            [
                issue_exchange("TEST-10", "Ready"),
                offered_exchange("TEST-10", body={"transitions": [{"name": "Start"}]}),
            ],
            'no "id"',
        ),
    ],
    ids=["issue", "transitions", "id"],
)
async def test_an_answer_not_in_the_expected_shape_is_reported(
    connect_project: Connect, exchanges: list[Exchange], detail: str
) -> None:
    c = await connect_project(*exchanges)

    with pytest.raises(UnrecognisedAnswer) as raised:
        await c.tracker.move(TICKET, TransitionKey.START)

    assert str(raised.value) == f'Jira\'s answer to move of "TEST-10" was not recognised: {detail}'


async def test_a_move_on_an_issue_of_a_project_not_in_the_configuration_is_reported(
    connect_project: Connect,
) -> None:
    c = await connect_project()

    with pytest.raises(UnconfiguredProject) as raised:
        await c.tracker.move(TicketKey("OTHER-1"), TransitionKey.START)

    assert (str(raised.value), c.replay.requests) == (
        'project "OTHER" is not in the configuration, or is disabled',
        [],
    )


# The comment.


async def test_a_comment_is_posted_as_plain_text_in_one_paragraph(connect_project: Connect) -> None:
    c = await connect_project(*recorded("comment-test-6-posted"))

    posted = await c.tracker.comment(RECORDED, "Picked up")

    assert (posted, c.replay.requests) == (Posted(), [send_comment([text("Picked up")], "TEST-6")])


HARD_BREAK = {"type": "hardBreak"}


@pytest.mark.parametrize(
    ("value", "content"),
    [
        (
            '*bold* _x_ [link](http://a) <b>t</b> {code} & "q" `c` # h @user :smile:',
            [text('*bold* _x_ [link](http://a) <b>t</b> {code} & "q" `c` # h @user :smile:')],
        ),
        ("first\nsecond", [text("first"), HARD_BREAK, text("second")]),
        ("first\r\nsecond", [text("first"), HARD_BREAK, text("second")]),
        (
            "first\n\nthird",
            [text("first"), HARD_BREAK, HARD_BREAK, text("third")],
        ),
        ("first\rsecond", [text("first"), HARD_BREAK, text("second")]),
        ("\nsecond", [HARD_BREAK, text("second")]),
        ("trailing\n", [text("trailing")]),
        ("a\x0bb\x85c\u2028d", [text("a\x0bb\x85c\u2028d")]),
    ],
    ids=[
        "markup characters",
        "line break",
        "windows line break",
        "blank line",
        "old Mac line break",
        "leading break",
        "trailing break",
        "other separators stay text",
    ],
)
async def test_a_comment_keeps_its_special_characters_and_line_breaks_as_text(
    connect_project: Connect, value: str, content: list[dict[str, Any]]
) -> None:
    c = await connect_project(
        comment_exchange(
            "TEST-10",
            {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": content}]},
        )
    )

    posted = await c.tracker.comment(TICKET, value)

    assert (posted, c.replay.requests) == (Posted(), [send_comment(content)])


async def test_a_comment_without_text_is_an_empty_paragraph(connect_project: Connect) -> None:
    c = await connect_project(
        comment_exchange(
            "TEST-10", {"type": "doc", "version": 1, "content": [{"type": "paragraph"}]}
        )
    )

    posted = await c.tracker.comment(TICKET, "")

    assert (posted, c.replay.requests) == (
        Posted(),
        [
            post(
                f"{issue_path('TEST-10')}/comment",
                {"body": {"type": "doc", "version": 1, "content": [{"type": "paragraph"}]}},
            )
        ],
    )


@pytest.mark.parametrize("status", [200, 201, 204, 299], ids=str)
async def test_a_comment_the_tracker_accepts_is_posted(
    connect_project: Connect, status: int
) -> None:
    c = await connect_project(comment_exchange("TEST-10", adf("Picked up"), status=status))

    posted = await c.tracker.comment(TICKET, "Picked up")

    assert (posted, c.replay.requests) == (Posted(), [send_comment([text("Picked up")])])


@pytest.mark.parametrize("status", [300, 399, 400, 403], ids=str)
async def test_a_comment_the_tracker_does_not_accept_is_refused(
    connect_project: Connect, status: int
) -> None:
    c = await connect_project(comment_exchange("TEST-10", adf("Picked up"), status=status))

    refused = await c.tracker.comment(TICKET, "Picked up")

    assert (refused, c.replay.requests) == (
        Refused(status=status),
        [send_comment([text("Picked up")])],
    )


async def test_a_comment_answered_409_is_a_conflict_that_is_neither_a_refusal_nor_a_failure(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        comment_exchange("TEST-10", adf("Picked up"), status=409, body={"errorMessages": ["No."]})
    )

    with pytest.raises(ConflictingUpdate) as raised:
        await c.tracker.comment(TICKET, "Picked up")

    assert (str(raised.value), c.replay.requests, c.sleeps) == (
        'Jira answered 409 to the comment on "TEST-10": the update conflicts with another',
        [send_comment([text("Picked up")])],
        [],
    )


@pytest.mark.parametrize(
    ("status", "reason"),
    [(429, "HTTP 429"), (401, "credentials refused (HTTP 401)")],
    ids=["429", "401"],
)
async def test_a_comment_answered_429_or_401_raises_the_peer_did_not_answer_error(
    connect_project: Connect, status: int, reason: str
) -> None:
    c = await connect_project(comment_exchange("TEST-10", adf("Picked up"), status=status))

    with pytest.raises(PeerUnavailable) as raised:
        await c.tracker.comment(TICKET, "Picked up")

    assert (str(raised.value), raised.value.answer_lost, len(c.replay.requests)) == (
        f"tracker did not answer: {reason}",
        False,
        1,
    )


async def test_a_comment_whose_connection_drops_raises_the_answer_lost_error(
    connect_project: Connect,
) -> None:
    c = await connect_project(comment_exchange("TEST-10", adf("Picked up"), drop=True))

    with pytest.raises(AnswerLost) as raised:
        await c.tracker.comment(TICKET, "Picked up")

    assert (str(raised.value), len(c.replay.requests)) == (
        'the answer of Jira to the comment on "TEST-10" was lost (network error): '
        "it may have been applied",
        1,
    )


async def test_a_comment_answered_403_is_refused(connect_project: Connect) -> None:
    c = await connect_project(*recorded("comment-test-6-forbidden"))

    refused = await c.tracker.comment(RECORDED, "Picked up")

    assert (refused, c.replay.requests) == (
        Refused(status=403),
        [send_comment([text("Picked up")], "TEST-6")],
    )


async def test_a_comment_on_an_issue_the_tracker_does_not_know_is_refused(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        comment_exchange("TEST-99", adf("Picked up"), status=404, body={"errorMessages": ["No."]})
    )

    refused = await c.tracker.comment(TicketKey("TEST-99"), "Picked up")

    assert (refused, c.replay.requests) == (
        Refused(status=404),
        [send_comment([text("Picked up")], "TEST-99")],
    )


async def test_a_comment_answered_503_is_not_retried_and_raises_the_peer_did_not_answer_error(
    connect_project: Connect,
) -> None:
    c = await connect_project(comment_exchange("TEST-10", adf("Picked up"), status=503))

    with pytest.raises(PeerUnavailable) as raised:
        await c.tracker.comment(TICKET, "Picked up")

    assert (str(raised.value), len(c.replay.requests), c.sleeps) == (
        "tracker did not answer: HTTP 503",
        1,
        [],
    )


async def test_a_comment_whose_answer_times_out_raises_the_answer_lost_error(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        comment_exchange("TEST-10", adf("Picked up"), hang=True), timeout=timedelta(milliseconds=50)
    )

    with pytest.raises(AnswerLost) as raised:
        await c.tracker.comment(TICKET, "Picked up")

    assert (str(raised.value), len(c.replay.requests)) == (
        'the answer of Jira to the comment on "TEST-10" was lost (timeout): '
        "it may have been applied",
        1,
    )


# The read of one issue.


async def test_the_state_of_an_issue_is_its_mapped_status_with_the_entry_time_of_that_status(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10", "Ready", histories=[entry("2026-10-02T09:30:00.000+0000", "Ready")]
        )
    )

    state = await c.tracker.state_of(TICKET)

    assert (state, c.replay.requests) == (
        IssueState(state=WorkflowState.READY_TO_PICK, entered_at=ENTERED_READY),
        [read_issue()],
    )


async def test_the_entry_time_is_the_latest_entry_of_the_current_status(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "In Progress",
            histories=[
                entry("2026-10-05T10:00:00.000+0000", "In Progress"),
                entry("2026-10-04T10:00:00.000+0000", "Blocked"),
                entry("2026-10-03T10:00:00.000+0000", "In Progress"),
            ],
        )
    )

    state = await c.tracker.state_of(TICKET)

    assert state == IssueState(
        state=WorkflowState.BEING_WORKED, entered_at=datetime(2026, 10, 5, 10, tzinfo=UTC)
    )


async def test_an_issue_never_transitioned_takes_its_creation_time_as_entry_time(
    connect_project: Connect,
) -> None:
    c = await connect_project(issue_exchange("TEST-10", "Backlog"))

    state = await c.tracker.state_of(TICKET)

    assert state == IssueState(state=WorkflowState.NOT_READY, entered_at=CREATED)


async def test_the_entry_time_may_be_on_the_second_page_of_the_changelog(
    connect_project: Connect,
) -> None:
    c = await connect_project(
        issue_exchange(
            "TEST-10",
            "In Progress",
            histories=[entry("2026-10-03T10:00:00.000+0000", "Ready")],
            total=2,
        ),
        Exchange(
            f"{issue_path('TEST-10')}/changelog",
            query={"startAt": "1", "maxResults": "100"},
            body={
                "total": 2,
                "values": [entry("2026-10-06T10:00:00.000+0000", "In Progress")],
            },
        ),
    )

    state = await c.tracker.state_of(TICKET)

    assert state == IssueState(
        state=WorkflowState.BEING_WORKED, entered_at=datetime(2026, 10, 6, 10, tzinfo=UTC)
    )
    assert c.replay.requests == [
        read_issue(),
        get(f"{issue_path('TEST-10')}/changelog", {"startAt": "1", "maxResults": "100"}),
    ]


async def test_a_status_absent_from_the_mapping_is_the_unknown_state(
    connect_project: Connect,
) -> None:
    c = await connect_project(issue_exchange("TEST-10", "Parked"))

    state = await c.tracker.state_of(TICKET)

    assert state == IssueState(state=WorkflowState.UNKNOWN, entered_at=CREATED)


async def test_the_state_of_an_issue_the_tracker_does_not_know_is_refused(
    connect_project: Connect,
) -> None:
    c = await connect_project(*recorded("issue-test-99-unknown"))

    assert await c.tracker.state_of(TicketKey("TEST-99")) == Refused()


async def test_the_state_of_an_issue_of_a_project_not_in_the_configuration_is_reported(
    connect_project: Connect,
) -> None:
    c = await connect_project()

    with pytest.raises(UnconfiguredProject):
        await c.tracker.state_of(TicketKey("OTHER-1"))
