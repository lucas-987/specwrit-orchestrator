"""Which of the pull requests listed for a branch is the milestone's."""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from orchestrator.core.model.snapshot import PullRequest, PullRequestState


class InvalidTime(Exception):
    def __init__(self, text: Any) -> None:
        super().__init__(f"no valid time in {text!r}")


def milestone_pull_request(
    repository: str, owner: str, branch: str, listed: Iterable[Any]
) -> PullRequest:
    """The open pull request whose head is `branch` of `owner/repository`, else the merged one,
    the most recent of its state; `none` without a link when there is neither. One closed without
    merge counts for nothing; so does one of another branch or of a fork, whatever the list holds,
    since the head filter of the request is not relied upon alone."""
    head_repository = f"{owner}/{repository}".casefold()
    open_ones: list[tuple[datetime, int, str]] = []
    merged_ones: list[tuple[datetime, int, str]] = []
    for found in listed:
        head = found["head"]
        full_name = (head["repo"] or {}).get("full_name", "")
        if head["ref"] != branch or full_name.casefold() != head_repository:
            continue
        entry = (_instant(found["created_at"]), found["number"], found["html_url"])
        if found["state"] == "open":
            open_ones.append(entry)
        elif found["merged_at"] is not None:
            merged_ones.append(entry)
    if open_ones:
        return PullRequest(
            repository=repository, state=PullRequestState.OPEN, url=max(open_ones)[2]
        )
    if merged_ones:
        return PullRequest(
            repository=repository, state=PullRequestState.MERGED, url=max(merged_ones)[2]
        )
    return PullRequest(repository=repository, state=PullRequestState.NONE)


def _instant(text: Any) -> datetime:
    try:
        moment: datetime | None = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        moment = None
    if moment is None or moment.tzinfo is None:
        raise InvalidTime(text)
    return moment.astimezone(UTC)
