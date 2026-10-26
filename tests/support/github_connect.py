"""A GitHub code host connected to a replay server, for the tests of the adapter."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from orchestrator.adapters.codehost_github.codehost import GithubCodeHost
from support.jira_replay import JiraReplay, Seen

ENVIRON = {"GH_TOKEN": "ghp-s3cret"}
BEARER = "Bearer ghp-s3cret"
HEAD = "example-org:milestone-m2"
WATCHED = ("Accept", "X-GitHub-Api-Version")
HEADERS: dict[str, str | None] = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}


@dataclass
class Connected:
    host: GithubCodeHost
    replay: JiraReplay
    sleeps: list[float]


Connect = Callable[..., Awaitable[Connected]]


def pulls_of(repository: str, page: int = 1, head: str = HEAD, path: str | None = None) -> Seen:
    """The request that lists page `page`; `path` overrides the percent-encoded path."""
    query = {"state": "all", "head": head, "per_page": "100", "page": str(page)}
    return Seen(
        "GET", path or f"/repos/example-org/{repository}/pulls", query, None, BEARER, HEADERS
    )
