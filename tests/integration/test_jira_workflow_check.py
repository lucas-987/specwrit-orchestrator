"""The M0 check of the tracker mapping, fed by the Jira adapter replaying exchanges: the project,
its statuses and the link types are recorded, the workflow is handwritten since only a Jira
administrator may read it."""

import copy
import dataclasses
from typing import Any, cast

from orchestrator.adapters.tracker_jira.tracker import open_tracker
from orchestrator.config import Problem, from_mapping
from orchestrator.config.errors import Kind
from orchestrator.config.tracker_check import read_workflows, validate_against_workflows
from orchestrator.core.ports.tracker import Tracker
from support.fakes.misc import FakeClock
from support.jira_replay import Exchange, JiraReplay

ENVIRON = {"SVC_EMAIL": "service@example.org", "SVC_TOKEN": "s3cret-token"}


def mapped_like_the_recorded_board(minimal_config: dict[str, Any]) -> dict[str, Any]:
    document = copy.deepcopy(minimal_config)
    document["tracker"]["email_env"] = "SVC_EMAIL"
    document["tracker"]["token_env"] = "SVC_TOKEN"
    document["tracker"]["states"]["not_ready"] = ["To Do Human"]
    document["projects"]["alpha"]["tracker_key"] = "TEST"
    return document


def workflows_without(transition: str) -> Exchange:
    """The recorded workflows with every transition named `transition` removed."""
    exchange = Exchange.recorded("workflows-test")
    for workflow in exchange.body["workflows"]:
        workflow["transitions"] = [t for t in workflow["transitions"] if t["name"] != transition]
    return exchange


async def problems_of_board(minimal_config: dict[str, Any], workflows: Exchange) -> list[Problem]:
    replay = JiraReplay(
        *(
            Exchange.recorded(name)
            for name in (
                "project-test",
                "project-test-statuses",
                "workflowscheme-project-test",
                "issuelinktype",
            )
        ),
        workflows,
    )
    await replay.start()
    try:
        config = from_mapping(mapped_like_the_recorded_board(minimal_config))
        site = dataclasses.replace(config.tracker, site=replay.url)
        async with open_tracker(site, ENVIRON, clock=FakeClock()) as tracker:
            # read_workflows only uses the four workflow reads, the ones the adapter has.
            read = await read_workflows(config, cast(Tracker, tracker))
    finally:
        await replay.stop()
    return validate_against_workflows(config, read)


async def test_the_recorded_board_of_the_mapping_reports_no_problem(
    minimal_config: dict[str, Any],
) -> None:
    assert await problems_of_board(minimal_config, Exchange.recorded("workflows-test")) == []


async def test_a_recorded_board_without_the_complete_transition_reports_it_at_finish(
    minimal_config: dict[str, Any],
) -> None:
    problems = await problems_of_board(minimal_config, workflows_without("Complete"))

    assert problems == [
        Problem(
            "tracker.transitions.finish",
            Kind.UNKNOWN_REFERENCE,
            '"Complete" does not exist in "TEST"',
        )
    ]
