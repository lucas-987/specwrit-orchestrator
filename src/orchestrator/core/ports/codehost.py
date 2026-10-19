"""The pull requests of a milestone branch, as the code host shows them."""

from typing import Protocol

from orchestrator.core.model.snapshot import PullRequest


class CodeHost(Protocol):
    """Read-only. `pull_request` answers the pull request whose head is `branch` in
    `repository`: open or merged with its link, or the state `none` without one."""

    async def pull_request(self, repository: str, branch: str) -> PullRequest: ...
