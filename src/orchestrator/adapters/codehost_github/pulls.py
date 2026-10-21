"""Which of the pull requests listed for a branch is the milestone's."""

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from orchestrator.core.model.snapshot import PullRequest, PullRequestState


class UnreadablePull(Exception):
    """A listed pull request lacks a field the choice reads, or holds it in another type."""


def milestone_pull_request(
    repository: str, owner: str, branch: str, listed: Iterable[Any]
) -> PullRequest:
    """The open pull request whose head is `branch` of `owner/repository`, else the merged one,
    the most recent of its state; `none` without a link when there is neither. One closed without
    merge counts for nothing; so does one of another branch or of a fork, whatever the list holds,
    since the head filter of the request is not relied upon alone. Raises `UnreadablePull` when a
    field it reads is missing or of another type; the fields of an entry that is not the
    milestone's are not read beyond its head."""
    head_repository = f"{owner}/{repository}".casefold()
    open_ones: list[tuple[datetime, int, str]] = []
    merged_ones: list[tuple[datetime, int, str]] = []
    for found in listed:
        if not isinstance(found, dict):
            raise UnreadablePull("a pull request is not an object")
        head = _member(found, "head", dict)
        head_repo = _member(head, "repo", dict, None)
        full_name = "" if head_repo is None else _member(head_repo, "full_name", str)
        if _member(head, "ref", str) != branch or full_name.casefold() != head_repository:
            continue
        entry = (
            _instant(_member(found, "created_at", str)),
            _member(found, "number", int),
            _member(found, "html_url", str),
        )
        if _member(found, "state", str) == "open":
            open_ones.append(entry)
        elif _member(found, "merged_at", str, None) is not None:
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


def _member(owner: dict[str, Any], name: str, *kinds: type | None) -> Any:
    """The member `name` of `owner`, of one of `kinds` (None stands for JSON null)."""
    if name not in owner:
        raise UnreadablePull(f'no "{name}"')
    value = owner[name]
    # bool is a subclass of int, yet a JSON true is never a number; no member is read as a bool.
    if isinstance(value, bool) or not isinstance(
        value, tuple(kind or type(None) for kind in kinds)
    ):
        raise UnreadablePull(f'"{name}" has an unexpected type')
    return value


def _instant(text: str) -> datetime:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise UnreadablePull(f"no valid time in {text!r}") from None
    if moment.tzinfo is None:
        raise UnreadablePull(f"no valid time in {text!r}")
    return moment.astimezone(UTC)
