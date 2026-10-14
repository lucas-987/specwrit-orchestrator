import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from orchestrator.config import ConfigError, Kind, Problem, from_mapping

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
