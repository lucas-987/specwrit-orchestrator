from typing import Any

from orchestrator.config import from_mapping
from orchestrator.config.tracker_check import read_workflows
from orchestrator.core.ports.tracker import Transition
from support.fakes import FakeTracker, workflow


def with_beta(document: dict[str, Any]) -> dict[str, Any]:
    alpha = document["projects"]["alpha"]
    document["projects"]["beta"] = {**alpha, "tracker_key": "BETA", "repositories": ["beta"]}
    return document


async def test_the_workflow_of_every_enabled_project_is_read(
    minimal_config: dict[str, Any],
) -> None:
    alpha = workflow(statuses=("Backlog",), link_types=("Relates",))
    beta = workflow(
        transitions=(Transition("Go", "A", "B"),),
        issue_types=("Epic",),
    )
    tracker = FakeTracker({"ALPHA": alpha, "BETA": beta})

    workflows = await read_workflows(from_mapping(with_beta(minimal_config)), tracker)

    assert workflows == {"alpha": alpha, "beta": beta}


async def test_the_workflow_of_a_disabled_project_is_not_read(
    minimal_config: dict[str, Any],
) -> None:
    document = with_beta(minimal_config)
    document["projects"]["beta"]["enabled"] = False
    tracker = FakeTracker()

    workflows = await read_workflows(from_mapping(document), tracker)

    assert workflows == {"alpha": workflow()}
    assert tracker.read == ["ALPHA"]


async def test_no_enabled_project_reads_nothing(minimal_config: dict[str, Any]) -> None:
    minimal_config["projects"]["alpha"]["enabled"] = False
    tracker = FakeTracker()

    assert await read_workflows(from_mapping(minimal_config), tracker) == {}
    assert tracker.read == []
