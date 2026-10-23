import os
from datetime import UTC, timedelta
from typing import Any

from orchestrator.adapters.codehost_github.codehost import GithubCodeHost
from orchestrator.adapters.engine_docker.engine import DockerEngine
from orchestrator.adapters.tracker_jira.tracker import JiraTracker
from orchestrator.config import from_mapping
from orchestrator.reconcile.peers import open_peers
from orchestrator.reconcile.shell import SystemClock, system_shell
from support.fakes import FakeClock


async def test_the_peers_are_the_jira_tracker_the_github_code_host_and_the_docker_engine(
    minimal_config: dict[str, Any],
) -> None:
    environ = {"JIRA_EMAIL": "bot@example.org", "JIRA_TOKEN": "t", "GITHUB_TOKEN": "g"}

    async with open_peers(from_mapping(minimal_config), "alpha", environ, FakeClock()) as peers:
        assert isinstance(peers.tracker, JiraTracker)
        assert isinstance(peers.code_host, GithubCodeHost)
        assert isinstance(peers.engine, DockerEngine)


def test_the_system_clock_tells_the_time_in_utc() -> None:
    assert SystemClock().now().tzinfo == UTC


def test_the_system_shell_names_each_decision_with_a_new_identifier() -> None:
    shell = system_shell()

    first, second = shell.new_id(), shell.new_id()

    assert first != second
    assert len(first) == 32


async def test_the_system_shell_sleeps_for_the_duration_it_is_given() -> None:
    await system_shell().sleep(timedelta(0))


def test_the_system_shell_reads_the_process_environment_and_connects_the_real_peers() -> None:
    shell = system_shell()

    assert shell.environ is os.environ
    assert isinstance(shell.clock, SystemClock)
    assert shell.connect is open_peers
