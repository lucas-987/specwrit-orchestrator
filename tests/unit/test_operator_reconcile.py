from pathlib import Path

import pytest

from orchestrator.api.actions import ActionRefused
from orchestrator.api.reconciles import RequestStore
from orchestrator.config import load
from orchestrator.daemon.operator import OperatorActions
from support.fakes import FakeEngine, FakeStore, ManualTime
from support.reconcile_once import config_file

BETA = """
[projects.beta]
tracker_key = "BETA"
repositories = ["beta"]
enabled = false

[projects.beta.runner.profiles.work]
image = "agent-runner"

[projects.beta.runner.situations]
start_ticket = "work"
resume_ticket = "work"
address_review = "work"
publish_milestone = "work"
"""


async def never_applied(work: object) -> None:
    raise AssertionError("a reconcile request is not a command of the loop")


def operator(
    tmp_path: Path, minimal_toml: str, woken: list[str]
) -> tuple[OperatorActions, RequestStore]:
    config = load(config_file(tmp_path, minimal_toml, BETA))
    requests = RequestStore(10)
    actions = OperatorActions(
        store=FakeStore(),
        clock=ManualTime(),
        engine=FakeEngine,
        config=lambda: config,
        apply=never_applied,
        requests=requests,
        wake=lambda: woken.append("woken"),
    )
    return actions, requests


@pytest.mark.parametrize(
    ("project", "status", "code", "message"),
    [
        pytest.param("gamma", 404, "not_found", "no project gamma", id="unknown"),
        pytest.param("beta", 409, "conflict", "project beta is disabled", id="disabled"),
    ],
)
def test_a_refused_project_queues_nothing_and_wakes_nothing(
    tmp_path: Path, minimal_toml: str, project: str, status: int, code: str, message: str
) -> None:
    woken: list[str] = []
    actions, requests = operator(tmp_path, minimal_toml, woken)

    with pytest.raises(ActionRefused) as refused:
        actions.request_reconcile(project, dry_run=False)

    assert (refused.value.status, refused.value.code, refused.value.message) == (
        status,
        code,
        message,
    )
    assert (requests.queued(), woken) == ([], [])


def test_an_accepted_request_is_queued_and_wakes_the_loop(
    tmp_path: Path, minimal_toml: str
) -> None:
    woken: list[str] = []
    actions, requests = operator(tmp_path, minimal_toml, woken)

    request = actions.request_reconcile("alpha", dry_run=True)

    assert (request.project, request.dry_run) == ("alpha", True)
    assert (requests.queued(), woken) == ([request], ["woken"])
