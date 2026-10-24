"""Which of the pull requests listed for a branch is the milestone's."""

from collections.abc import Iterable
from datetime import datetime

from pydantic import JsonValue

from orchestrator.adapters.validation import Instant, Wire, parse
from orchestrator.core.model.snapshot import PullRequest, PullRequestState


class _Repository(Wire):
    full_name: str


class _Head(Wire):
    ref: str
    # Null when the repository of the head was deleted.
    repo: _Repository | None


class _Listed(Wire):
    head: _Head


class _Pull(_Listed):
    created_at: Instant
    number: int
    html_url: str
    state: str
    merged_at: str | None


def milestone_pull_request(
    repository: str, owner: str, branch: str, listed: Iterable[JsonValue]
) -> PullRequest:
    """The open pull request whose head is `branch` of `owner/repository`, else the merged one,
    the most recent of its state; `none` without a link when there is neither. One closed without
    merge counts for nothing; so does one of another branch or of a fork, whatever the list holds,
    since the head filter of the request is not relied upon alone. Raises `ValidationError` when a
    field it reads is missing or of another type; the fields of an entry that is not the
    milestone's are not read beyond its head."""
    head_repository = f"{owner}/{repository}".casefold()
    open_ones: list[tuple[datetime, int, str]] = []
    merged_ones: list[tuple[datetime, int, str]] = []
    for found in listed:
        head = parse(_Listed, found).head
        full_name = "" if head.repo is None else head.repo.full_name
        if head.ref != branch or full_name.casefold() != head_repository:
            continue
        pull = parse(_Pull, found)
        entry = (pull.created_at, pull.number, pull.html_url)
        if pull.state == "open":
            open_ones.append(entry)
        elif pull.merged_at is not None:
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
