from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from orchestrator.adapters.codehost_github.codehost import open_codehost
from orchestrator.adapters.codehost_github.errors import (
    GithubError,
    RepositoryNotFound,
    UnexpectedAnswer,
    UnrecognisedAnswer,
)
from orchestrator.adapters.codehost_github.token import MissingToken
from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.config import from_mapping
from orchestrator.core.model.snapshot import PullRequest, PullRequestState
from support.fakes.misc import FakeClock
from support.github_connect import Connect, pulls_of
from support.github_pulls import pull
from support.jira_replay import FIXTURES, Exchange

GITHUB = FIXTURES.parent / "github"


def recorded(name: str) -> Exchange:
    return Exchange.recorded(name, GITHUB)


NEXT_PAGE = '<https://api.github.com/repositories/1/pulls?page=2>; rel="next"'


def url(number: int) -> str:
    return f"https://github.com/example-org/alpha/pull/{number}"


def head_of(branch: str) -> str:
    return f"example-org:{branch}"


def asked_for(exchange: Exchange, branch: str, page: int = 1) -> Exchange:
    """The recorded exchange, answering the request the adapter makes for `branch` and `page`
    (a recording of a page of a different size is made for the same branch)."""
    return replace(exchange, query=pulls_of("alpha", page, head_of(branch)).query)


@pytest.mark.parametrize(
    ("fixture", "branch", "expected"),
    [
        pytest.param(
            "pulls-open",
            "milestone-m2",
            PullRequest(repository="alpha", state=PullRequestState.OPEN, url=url(2)),
            id="open",
        ),
        pytest.param(
            "pulls-merged",
            "milestone-m1",
            PullRequest(repository="alpha", state=PullRequestState.MERGED, url=url(1)),
            id="merged",
        ),
        pytest.param(
            "pulls-none",
            "milestone-m9",
            PullRequest(repository="alpha", state=PullRequestState.NONE),
            id="none",
        ),
        pytest.param(
            "pulls-closed-without-merge",
            "milestone-m3",
            PullRequest(repository="alpha", state=PullRequestState.NONE),
            id="closed-without-merge",
        ),
        pytest.param(
            "pulls-closed-and-open",
            "milestone-m5",
            PullRequest(repository="alpha", state=PullRequestState.OPEN, url=url(7)),
            id="one-closed-and-one-open",
        ),
        pytest.param(
            "pulls-merged-and-open",
            "milestone-m4",
            PullRequest(repository="alpha", state=PullRequestState.OPEN, url=url(5)),
            id="one-merged-and-one-open",
        ),
    ],
)
async def test_the_pull_request_of_the_branch_is_read_from_the_code_host(
    connect_host: Connect, fixture: str, branch: str, expected: PullRequest
) -> None:
    connected = await connect_host(recorded(fixture))

    answer = await connected.host.pull_request("alpha", branch)

    assert answer == expected
    assert connected.replay.requests == [pulls_of("alpha", head=head_of(branch))]


def listed_with(fixture: str, change: Callable[[dict[str, Any]], None]) -> Exchange:
    """The recorded list of an open pull request of `milestone-m2`, its entry changed by
    `change`: the head filter of a real answer never lets such an entry through."""
    exchange = recorded(fixture)
    change(exchange.body[0])
    return exchange


def other_branch(entry: dict[str, Any]) -> None:
    entry["head"]["ref"] = "milestone-m1"


def fork_of_the_repository(entry: dict[str, Any]) -> None:
    entry["head"]["repo"]["full_name"] = "forker/alpha"
    entry["head"]["repo"]["fork"] = True


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(other_branch, id="other-branch"),
        pytest.param(fork_of_the_repository, id="fork-branch-of-the-same-name"),
    ],
)
async def test_an_entry_the_head_filter_let_through_is_not_the_milestones(
    connect_host: Connect, change: Callable[[dict[str, Any]], None]
) -> None:
    connected = await connect_host(listed_with("pulls-open", change))

    answer = await connected.host.pull_request("alpha", "milestone-m2")

    assert answer == PullRequest(repository="alpha", state=PullRequestState.NONE)


async def test_the_matching_pull_request_on_the_second_page_is_found(connect_host: Connect) -> None:
    first_page = [pull(number, ref="milestone-m1") for number in range(100, 200)]
    connected = await connect_host(
        Exchange(
            "/repos/example-org/alpha/pulls",
            body=first_page,
            query=pulls_of("alpha", head=head_of("milestone-m4")).query,
            link=NEXT_PAGE,
        ),
        asked_for(recorded("pulls-merged-and-open-paged-2"), "milestone-m4", 2),
    )

    answer = await connected.host.pull_request("alpha", "milestone-m4")

    assert answer == PullRequest(repository="alpha", state=PullRequestState.OPEN, url=url(5))
    assert connected.replay.requests == [
        pulls_of("alpha", 1, head_of("milestone-m4")),
        pulls_of("alpha", 2, head_of("milestone-m4")),
    ]


async def test_an_open_pull_request_on_a_later_page_wins_over_a_merged_one_on_the_first(
    connect_host: Connect,
) -> None:
    """The recorded pages list one pull request each, oldest first: the merged one, then the
    open one; the first page carries the `Link` header that announces the second."""
    connected = await connect_host(
        asked_for(recorded("pulls-merged-and-open-paged-1"), "milestone-m4", 1),
        asked_for(recorded("pulls-merged-and-open-paged-2"), "milestone-m4", 2),
    )

    answer = await connected.host.pull_request("alpha", "milestone-m4")

    assert answer == PullRequest(repository="alpha", state=PullRequestState.OPEN, url=url(5))
    assert connected.replay.requests == [
        pulls_of("alpha", 1, head_of("milestone-m4")),
        pulls_of("alpha", 2, head_of("milestone-m4")),
    ]


async def test_a_full_page_without_a_next_link_ends_the_list(connect_host: Connect) -> None:
    full_page = [pull(number, ref="milestone-m1") for number in range(100, 200)]
    connected = await connect_host(
        Exchange("/repos/example-org/alpha/pulls", body=full_page, query=pulls_of("alpha").query),
    )

    answer = await connected.host.pull_request("alpha", "milestone-m2")

    assert answer == PullRequest(repository="alpha", state=PullRequestState.NONE)
    assert connected.replay.requests == [pulls_of("alpha", 1)]


async def test_a_repository_the_token_cannot_see_is_reported_naming_it(
    connect_host: Connect,
) -> None:
    connected = await connect_host(recorded("pulls-not-found"))

    with pytest.raises(RepositoryNotFound) as raised:
        await connected.host.pull_request("hidden", "milestone-m2")

    assert str(raised.value) == (
        'repository "example-org/hidden" is unknown to the code host or not visible to the token'
    )
    assert raised.value.repository == "example-org/hidden"
    assert connected.replay.requests == [pulls_of("hidden")]


async def test_a_refused_token_is_an_authentication_error_and_is_not_retried(
    connect_host: Connect,
) -> None:
    connected = await connect_host(recorded("pulls-unauthorized"))

    with pytest.raises(PeerUnavailable) as raised:
        await connected.host.pull_request("alpha", "milestone-m2")

    assert str(raised.value) == "code host did not answer: credentials refused (HTTP 401)"
    assert (raised.value.peer, raised.value.status) == ("code host", 401)
    assert connected.replay.requests == [pulls_of("alpha")]
    assert connected.sleeps == []


async def test_a_503_followed_by_a_200_succeeds_after_one_retry(connect_host: Connect) -> None:
    flaky = Exchange(
        "/repos/example-org/alpha/pulls", status=503, body=None, query=pulls_of("alpha").query
    )
    flaky.times = 1
    connected = await connect_host(flaky, recorded("pulls-open"))

    answer = await connected.host.pull_request("alpha", "milestone-m2")

    assert answer == PullRequest(repository="alpha", state=PullRequestState.OPEN, url=url(2))
    assert connected.replay.requests == [pulls_of("alpha"), pulls_of("alpha")]
    assert connected.sleeps == [0.5]


async def test_another_refusal_is_reported_with_its_status_and_message(
    connect_host: Connect,
) -> None:
    rate_limited = Exchange(
        "/repos/example-org/alpha/pulls",
        status=403,
        body={"message": "API rate limit exceeded", "status": "403"},
        query=pulls_of("alpha").query,
    )
    connected = await connect_host(rate_limited)

    with pytest.raises(UnexpectedAnswer) as raised:
        await connected.host.pull_request("alpha", "milestone-m2")

    assert str(raised.value) == "the code host answered 403: API rate limit exceeded"
    assert raised.value.status == 403


async def test_a_refusal_without_a_message_is_reported_with_its_status_only(
    connect_host: Connect,
) -> None:
    refused = Exchange(
        "/repos/example-org/alpha/pulls", status=422, body=None, query=pulls_of("alpha").query
    )
    connected = await connect_host(refused)

    with pytest.raises(UnexpectedAnswer) as raised:
        await connected.host.pull_request("alpha", "milestone-m2")

    assert str(raised.value) == "the code host answered 422"


async def test_the_trailing_slash_of_the_api_url_is_dropped(connect_host: Connect) -> None:
    connected = await connect_host(recorded("pulls-open"), trailing_slash=True)

    answer = await connected.host.pull_request("alpha", "milestone-m2")

    assert answer == PullRequest(repository="alpha", state=PullRequestState.OPEN, url=url(2))
    assert connected.replay.requests == [pulls_of("alpha")]


async def test_a_repository_name_is_percent_encoded_in_the_path(connect_host: Connect) -> None:
    path = "/repos/example-org/a%2Fb%3Fc%20d/pulls"
    connected = await connect_host(Exchange(path, body=[], query=pulls_of("x").query))

    answer = await connected.host.pull_request("a/b?c d", "milestone-m2")

    assert answer == PullRequest(repository="a/b?c d", state=PullRequestState.NONE)
    assert connected.replay.requests == [pulls_of("x", path=path)]


async def test_a_call_that_exceeds_the_configured_timeout_is_a_failure_of_the_code_host(
    connect_host: Connect,
) -> None:
    hanging = Exchange("/repos/example-org/alpha/pulls", query=pulls_of("alpha").query, hang=True)
    connected = await connect_host(hanging, retries=0, timeout=timedelta(milliseconds=50))

    with pytest.raises(PeerUnavailable) as raised:
        await connected.host.pull_request("alpha", "milestone-m2")

    assert str(raised.value) == "code host did not answer: timeout"
    assert connected.replay.requests == [pulls_of("alpha")]


async def test_a_refusal_on_a_later_page_is_reported(connect_host: Connect) -> None:
    full_page = [pull(number, ref="milestone-m1") for number in range(100, 200)]
    connected = await connect_host(
        Exchange(
            "/repos/example-org/alpha/pulls",
            body=full_page,
            query=pulls_of("alpha").query,
            link=NEXT_PAGE,
        ),
        Exchange(
            "/repos/example-org/alpha/pulls",
            status=403,
            body={"message": "API rate limit exceeded"},
            query=pulls_of("alpha", 2).query,
        ),
    )

    with pytest.raises(UnexpectedAnswer) as raised:
        await connected.host.pull_request("alpha", "milestone-m2")

    assert str(raised.value) == "the code host answered 403: API rate limit exceeded"
    assert connected.replay.requests == [pulls_of("alpha", 1), pulls_of("alpha", 2)]


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        pytest.param({"pulls": []}, "a list of pull requests was expected", id="not-a-list"),
        pytest.param(None, "a list of pull requests was expected", id="no-body"),
        pytest.param(["pull"], "unexpected structure", id="entry-not-an-object"),
        pytest.param([{"state": "open"}], 'no "head"', id="no-head"),
        pytest.param([{"head": "milestone-m2"}], "unexpected structure", id="head-text"),
        pytest.param([{"head": {"ref": "milestone-m2"}}], 'no "repo"', id="no-head-repo"),
        pytest.param(
            [{"head": {"ref": "milestone-m2", "repo": {}}}], 'no "full_name"', id="no-full-name"
        ),
        pytest.param([{**pull(3), "number": "3"}], "unexpected structure", id="number-text"),
        pytest.param([{**pull(3), "number": True}], "unexpected structure", id="number-boolean"),
        pytest.param(
            [{k: v for k, v in pull(3, state="closed").items() if k != "merged_at"}],
            'no "merged_at"',
            id="no-merged-at",
        ),
        pytest.param(
            [{**pull(3), "created_at": "yesterday"}], "no valid time in 'yesterday'", id="bad-time"
        ),
        pytest.param([{**pull(3), "created_at": 3}], "no valid time in 3", id="time-not-text"),
        pytest.param(
            [{**pull(3), "created_at": "2026-10-01T08:00:00"}],
            "no valid time in '2026-10-01T08:00:00'",
            id="time-without-zone",
        ),
    ],
)
async def test_an_answer_not_in_the_expected_shape_is_reported(
    connect_host: Connect, body: object, detail: str
) -> None:
    connected = await connect_host(
        Exchange("/repos/example-org/alpha/pulls", body=body, query=pulls_of("alpha").query)
    )

    with pytest.raises(UnrecognisedAnswer) as raised:
        await connected.host.pull_request("alpha", "milestone-m2")

    assert str(raised.value) == (
        f'the answer of the code host to the pull requests of "alpha" was not recognised: {detail}'
    )
    assert isinstance(raised.value, GithubError)


async def test_the_code_host_is_not_opened_without_its_token(
    minimal_config: dict[str, Any],
) -> None:
    config = from_mapping(minimal_config)

    with pytest.raises(MissingToken) as raised:
        async with open_codehost(
            config.codehost,
            {},
            owner="example-org",
            retries=2,
            breaker=config.tracker.breaker,
            clock=FakeClock(),
        ):
            pass

    assert str(raised.value) == "code host token missing from the environment: GITHUB_TOKEN"
