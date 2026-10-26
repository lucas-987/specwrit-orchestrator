from typing import Any

import pytest

from orchestrator.adapters.codehost_github.pulls import milestone_pull_request
from orchestrator.core.model.snapshot import PullRequest, PullRequestState
from support.github_pulls import BRANCH, OWNER, pull


def chosen(*pulls: dict[str, Any]) -> PullRequest:
    return milestone_pull_request("alpha", OWNER, BRANCH, pulls)


def url(number: int) -> str:
    return f"https://github.com/{OWNER}/alpha/pull/{number}"


def test_no_pull_request_is_the_state_none_without_a_url() -> None:
    assert chosen() == PullRequest(repository="alpha", state=PullRequestState.NONE)


def test_an_open_pull_request_is_open_with_its_url() -> None:
    assert chosen(pull(7)) == PullRequest(
        repository="alpha", state=PullRequestState.OPEN, url=url(7)
    )


def test_a_closed_pull_request_with_a_merge_time_is_merged_with_its_url() -> None:
    merged = pull(5, state="closed", merged_at="2026-10-03T10:00:00Z")

    assert chosen(merged) == PullRequest(
        repository="alpha", state=PullRequestState.MERGED, url=url(5)
    )


def test_a_pull_request_closed_without_merge_is_none() -> None:
    assert chosen(pull(4, state="closed")) == PullRequest(
        repository="alpha", state=PullRequestState.NONE
    )


@pytest.mark.parametrize(
    ("pulls", "open_number"),
    [
        pytest.param(
            [pull(1, state="closed", merged_at="2026-10-03T10:00:00Z"), pull(2)],
            2,
            id="merged-first",
        ),
        pytest.param(
            [pull(2), pull(1, state="closed", merged_at="2026-10-03T10:00:00Z")],
            2,
            id="open-first",
        ),
        pytest.param(
            [
                pull(1, created_at="2026-10-01T08:00:00Z"),
                pull(
                    3,
                    state="closed",
                    merged_at="2026-10-04T10:00:00Z",
                    created_at="2026-10-03T08:00:00Z",
                ),
            ],
            1,
            id="merged-more-recent",
        ),
    ],
)
def test_an_open_pull_request_wins_over_a_merged_one_whatever_the_order_or_the_age(
    pulls: list[dict[str, Any]], open_number: int
) -> None:
    assert chosen(*pulls) == PullRequest(
        repository="alpha", state=PullRequestState.OPEN, url=url(open_number)
    )


def test_a_closed_pull_request_never_hides_an_open_one() -> None:
    newer_closed = pull(9, state="closed", created_at="2026-10-05T08:00:00Z")

    assert chosen(newer_closed, pull(8)) == PullRequest(
        repository="alpha", state=PullRequestState.OPEN, url=url(8)
    )


@pytest.mark.parametrize(
    ("state", "merged_at", "expected_state"),
    [
        pytest.param("open", None, PullRequestState.OPEN, id="open"),
        pytest.param("closed", "2026-10-03T10:00:00Z", PullRequestState.MERGED, id="merged"),
    ],
)
def test_the_most_recent_pull_request_of_the_state_wins(
    state: str, merged_at: str | None, expected_state: PullRequestState
) -> None:
    older = pull(3, state=state, merged_at=merged_at, created_at="2026-10-02T02:00:00Z")
    newer = pull(4, state=state, merged_at=merged_at, created_at="2026-10-01T23:00:00-05:00")
    other_day = pull(2, state=state, merged_at=merged_at, created_at="2026-09-30T23:00:00Z")

    expected = PullRequest(repository="alpha", state=expected_state, url=url(4))
    assert chosen(older, newer, other_day) == expected
    assert chosen(other_day, newer, older) == expected


def test_two_pull_requests_created_at_the_same_second_are_told_apart_by_number() -> None:
    assert chosen(pull(9), pull(10), pull(8)) == PullRequest(
        repository="alpha", state=PullRequestState.OPEN, url=url(10)
    )


def test_a_pull_request_of_another_branch_is_not_the_milestones() -> None:
    assert chosen(pull(12, ref="milestone-m1")) == PullRequest(
        repository="alpha", state=PullRequestState.NONE
    )


def test_a_pull_request_of_a_fork_with_the_same_branch_name_is_not_the_milestones() -> None:
    assert chosen(pull(13, head_repo="forker/alpha")) == PullRequest(
        repository="alpha", state=PullRequestState.NONE
    )


def test_a_pull_request_whose_head_repository_is_gone_is_not_the_milestones() -> None:
    assert chosen(pull(14, head_repo=None)) == PullRequest(
        repository="alpha", state=PullRequestState.NONE
    )


def test_the_head_repository_is_compared_ignoring_case() -> None:
    assert chosen(pull(15, head_repo="Example-Org/Alpha")) == PullRequest(
        repository="alpha", state=PullRequestState.OPEN, url=url(15)
    )


def test_the_owner_is_compared_ignoring_case() -> None:
    found = milestone_pull_request("alpha", "EXAMPLE-ORG", BRANCH, [pull(15)])

    assert found == PullRequest(repository="alpha", state=PullRequestState.OPEN, url=url(15))


def test_the_branch_name_is_compared_exactly() -> None:
    assert chosen(pull(16, ref="Milestone-M2")) == PullRequest(
        repository="alpha", state=PullRequestState.NONE
    )
