import asyncio
import dataclasses
import tomllib
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AsyncExitStack
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from orchestrator.adapters.codehost_github.codehost import open_codehost
from orchestrator.adapters.tracker_jira.scopes import project_scopes
from orchestrator.adapters.tracker_jira.tracker import open_tracker
from orchestrator.config import ConfigError, Kind, Problem, from_mapping
from support import github_connect
from support.fakes.misc import FakeClock
from support.jira_connect import ENVIRON, Connect, Connected
from support.jira_replay import Exchange, JiraReplay
from support.json_log import remove_json_logging

pytest_plugins = ["pytester"]

# The smallest valid configuration: each test adds or changes only what it checks.
MINIMAL_TOML = """
[runner]
workspace = "/var/lib/agents/workspace"

[tracker]
site = "https://example.atlassian.net"
email_env = "JIRA_EMAIL"
token_env = "JIRA_TOKEN"

[tracker.states]
not_ready = ["Backlog"]
ready_to_pick = ["Ready"]
being_worked = ["In Progress"]
needs_human = ["Blocked"]
awaiting_review = ["In Review"]
changes_to_address = ["Changes Requested"]
finished = ["Done"]

[tracker.transitions]
start = "Start"
resume = "Resume"
submit = "Submit for review"
block = "Block"
finish = "Complete"

[tracker.model]
milestone_issue_type = "Epic"
ticket_issue_type = "Task"
dependency_link = "Blocks"
milestone_label = "M{n}"

[codehost]
owner = "example-org"
token_env = "GITHUB_TOKEN"

[projects.alpha]
tracker_key = "ALPHA"
repositories = ["alpha"]

[projects.alpha.runner.profiles.work]
image = "agent-runner"

[projects.alpha.runner.situations]
start_ticket = "work"
resume_ticket = "work"
address_review = "work"
publish_milestone = "work"
"""


@pytest.fixture(autouse=True)
def _no_json_logging_left() -> Iterator[None]:
    yield
    remove_json_logging()


@pytest.fixture
def minimal_toml() -> str:
    return MINIMAL_TOML


@pytest.fixture
def minimal_config() -> dict[str, Any]:
    return tomllib.loads(MINIMAL_TOML)


@pytest.fixture
def global_runner_config(minimal_config: dict[str, Any]) -> dict[str, Any]:
    """The minimal configuration with its runner made global, so its project overrides nothing."""
    minimal_config["runner"] |= minimal_config["projects"]["alpha"].pop("runner")
    return minimal_config


@pytest.fixture
def refused() -> Callable[[dict[str, Any]], tuple[Problem, ...]]:
    def problems(document: dict[str, Any]) -> tuple[Problem, ...]:
        with pytest.raises(ConfigError) as caught:
            from_mapping(document)
        return caught.value.problems

    return problems


@pytest.fixture
def problems_of(
    refused: Callable[[dict[str, Any]], tuple[Problem, ...]],
) -> Callable[[dict[str, Any]], list[tuple[str, Kind]]]:
    def problems(document: dict[str, Any]) -> list[tuple[str, Kind]]:
        return [(problem.path, problem.kind) for problem in refused(document)]

    return problems


@pytest.fixture
def write_config(tmp_path: Path) -> Callable[[str], Path]:
    def write(text: str) -> Path:
        path = tmp_path / "config.toml"
        path.write_text(text, encoding="utf-8")
        return path

    return write


@pytest.fixture
async def connect_project(minimal_config: dict[str, Any]) -> AsyncIterator[Connect]:
    """Connects the tracker to the project `TEST`, mapped like the minimal configuration."""
    async with AsyncExitStack() as stack:

        async def open_(
            *exchanges: Exchange,
            milestones: str | list[str] = "auto",
            retries: int = 2,
            timeout: timedelta = timedelta(seconds=15),
            states: dict[str, list[str]] | None = None,
            model: dict[str, str] | None = None,
        ) -> Connected:
            replay = JiraReplay(*exchanges)
            await replay.start()
            stack.push_async_callback(replay.stop)
            minimal_config["tracker"]["email_env"] = "SVC_EMAIL"
            minimal_config["tracker"]["token_env"] = "SVC_TOKEN"
            alpha = minimal_config["projects"]["alpha"]
            alpha["tracker_key"] = "TEST"
            alpha["milestones"] = milestones
            alpha["tracker"] = {"states": states or {}, "model": model or {}}
            config = from_mapping(minimal_config)
            tracker_config = dataclasses.replace(
                config.tracker, site=replay.url, retries=retries, timeout=timeout
            )
            sleeps: list[float] = []

            async def sleep(seconds: float) -> None:
                sleeps.append(seconds)

            tracker = await stack.enter_async_context(
                open_tracker(
                    tracker_config,
                    ENVIRON,
                    scopes=project_scopes(config),
                    clock=FakeClock(),
                    sleep=sleep,
                    jitter=lambda: 0.0,
                )
            )
            return Connected(tracker, replay, sleeps)

        yield open_


@pytest.fixture
async def connect_host(minimal_config: dict[str, Any]) -> AsyncIterator[github_connect.Connect]:
    """Connects the code host of owner `example-org` to a replay of GitHub."""
    async with AsyncExitStack() as stack:

        async def open_(
            *exchanges: Exchange,
            retries: int = 2,
            timeout: timedelta = timedelta(seconds=15),
            trailing_slash: bool = False,
        ) -> github_connect.Connected:
            replay = JiraReplay(*exchanges, watch=github_connect.WATCHED)
            await replay.start()
            stack.push_async_callback(replay.stop)
            minimal_config["codehost"]["token_env"] = "GH_TOKEN"
            config = from_mapping(minimal_config)
            codehost = dataclasses.replace(
                config.codehost,
                api_url=replay.url + ("/" if trailing_slash else ""),
                timeout=timeout,
            )
            tracker = dataclasses.replace(config.tracker, retries=retries)
            sleeps: list[float] = []

            async def sleep(seconds: float) -> None:
                sleeps.append(seconds)

            host = await stack.enter_async_context(
                open_codehost(
                    codehost,
                    github_connect.ENVIRON,
                    owner=codehost.owner,
                    retries=tracker.retries,
                    breaker=tracker.breaker,
                    clock=FakeClock(),
                    sleep=sleep,
                    jitter=lambda: 0.0,
                )
            )
            return github_connect.Connected(host, replay, sleeps)

        yield open_


@pytest.fixture
async def advance_deadline(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    loop = asyncio.get_running_loop()
    original = loop.time
    offset = 0.0

    def now() -> float:
        return original() + offset

    def advance() -> None:
        nonlocal offset
        offset += 60.0

    monkeypatch.setattr(loop, "time", now)
    return advance
