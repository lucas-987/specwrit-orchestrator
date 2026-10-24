"""The `CodeHost` protocol over the GitHub REST API."""

import asyncio
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from urllib.parse import quote

import aiohttp
from pydantic import JsonValue, ValidationError

from orchestrator.adapters.codehost_github.errors import (
    RepositoryNotFound,
    UnexpectedAnswer,
    UnrecognisedAnswer,
)
from orchestrator.adapters.codehost_github.pulls import milestone_pull_request
from orchestrator.adapters.codehost_github.token import read_token
from orchestrator.adapters.http.breaker import CircuitBreaker
from orchestrator.adapters.http.client import PeerClient
from orchestrator.adapters.validation import Wire, describe, parse
from orchestrator.config.model import Breaker
from orchestrator.config.model import Codehost as CodehostConfig
from orchestrator.core.model.snapshot import PullRequest
from orchestrator.core.ports.codehost import CodeHost
from orchestrator.core.ports.runtime import Clock

OK = 200
NOT_FOUND = 404
PAGE_SIZE = 100
MAX_PAGES = 50


class GithubCodeHost(CodeHost):
    """The pull requests of the repositories of one owner."""

    def __init__(self, client: PeerClient, owner: str) -> None:
        self._client = client
        self._owner = owner

    async def pull_request(self, repository: str, branch: str) -> PullRequest:
        """Lists, page by page, the pull requests of any state whose head is `branch` of the
        owner, and picks the milestone's among them."""
        call = f'the pull requests of "{repository}"'
        listed: list[JsonValue] = []
        page = 1
        while True:
            found = await self._page(repository, branch, page)
            if not isinstance(found, list):
                raise UnrecognisedAnswer(call, "a list of pull requests was expected")
            listed.extend(found)
            if len(found) < PAGE_SIZE:
                break
            if page == MAX_PAGES:
                raise UnrecognisedAnswer(call, f"more than {MAX_PAGES} pages")
            page += 1
        try:
            return milestone_pull_request(repository, self._owner, branch, listed)
        except ValidationError as bad:
            raise UnrecognisedAnswer(call, describe(bad)) from bad

    async def _page(self, repository: str, branch: str, page: int) -> JsonValue:
        params = {
            "state": "all",
            "head": f"{self._owner}:{branch}",
            "per_page": str(PAGE_SIZE),
            "page": str(page),
        }
        path = f"/repos/{quote(self._owner, safe='')}/{quote(repository, safe='')}/pulls"
        answer = await self._client.read(path, params=params)
        if answer.status == NOT_FOUND:
            raise RepositoryNotFound(f"{self._owner}/{repository}")
        if answer.status != OK:
            raise UnexpectedAnswer(answer.status, _message(answer.body))
        return answer.body


@asynccontextmanager
async def open_codehost(
    config: CodehostConfig,
    environ: Mapping[str, str],
    *,
    owner: str,
    retries: int,
    breaker: Breaker,
    clock: Clock,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    jitter: Callable[[], float] = random.random,
) -> AsyncIterator[GithubCodeHost]:
    """The code host of `owner`, authenticated by the token the environment holds. The code host
    has no retry nor breaker setting of its own: the caller passes the tracker's."""
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {read_token(config.token_env, environ)}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    async with aiohttp.ClientSession(headers=headers) as session:
        client = PeerClient(
            "code host",
            session=session,
            base_url=config.api_url.rstrip("/"),
            timeout=config.timeout.total_seconds(),
            retries=retries,
            breaker=CircuitBreaker(
                "code host", failures=breaker.failures, cooldown=breaker.cooldown, clock=clock
            ),
            clock=clock,
            sleep=sleep,
            jitter=jitter,
        )
        yield GithubCodeHost(client, owner)


class _Refusal(Wire):
    message: str | None = None


def _message(body: JsonValue) -> str | None:
    try:
        return parse(_Refusal, body).message
    except ValidationError:
        return None
