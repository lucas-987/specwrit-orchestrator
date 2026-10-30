"""Every field the adapters read is shown by at least one recording, and the fields no recording
shows are the ones the specification reports as unconfirmed."""

import inspect
import json
import types
import typing
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from orchestrator.adapters.codehost_github.pulls import _Pull
from orchestrator.adapters.tracker_jira import wire
from support.jira_replay import FIXTURES

GITHUB = FIXTURES.parent / "github"

# The recorded answer each model is read from, by fixture; the type is the shape the adapter
# validates.
JIRA_READS: dict[str, Any] = {
    "project-test": wire.ProjectWithIssueTypes,
    "project-test-statuses": list[wire.IssueTypeStatuses],
    "issuelinktype": wire.LinkTypes,
    "field-rank": list[wire.SiteField],
    "search-epics-test": wire.EpicPage,
    "search-epics-test-first-page": wire.EpicPage,
    "search-tickets-test": wire.TaskPage,
    "search-blockers-test": wire.BlockerPage,
    "issue-test-2-in-review": wire.StateIssue,
    "transitions-test-2-in-review": wire.OfferedTransitions,
    "changelog-test-2-from-the-second-entry": wire.ChangelogPage,
    # Handwritten: the service account may not read them (Jira administrators only).
    "workflowscheme-project-test": wire.SchemesOfProject,
    "workflows-test": wire.Workflows,
}
GITHUB_READS: dict[str, Any] = {
    "pulls-merged-and-open": list[_Pull],
}
# The models whose fields only a handwritten fixture shows: the workflow scheme and the workflow
# definition, which the service account cannot read.
UNCONFIRMED_MODELS = {
    "SchemeOfProject",
    "SchemesOfProject",
    "Workflow",
    "WorkflowLink",
    "WorkflowScheme",
    "WorkflowStatus",
    "WorkflowTransition",
    "Workflows",
    "NamedWorkflowStatus",
}


def _models_in(annotation: Any) -> list[type[BaseModel]]:
    origin = typing.get_origin(annotation)
    if origin is typing.Annotated:
        return _models_in(typing.get_args(annotation)[0])
    if origin in (list, dict, typing.Union, types.UnionType):
        return [model for arg in typing.get_args(annotation) for model in _models_in(arg)]
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    return []


def _name_of(model: type[BaseModel], field: str, alias: str) -> str:
    """`Owner.alias`, the owner being the class that declares the field: a field of a base model
    is one field, whichever page or answer inherits it."""
    owner = next(cls for cls in model.__mro__ if field in inspect.get_annotations(cls))
    return f"{owner.__name__}.{alias}"


def declared(annotation: Any) -> set[str]:
    """`Model.alias` of every field of the models reachable from `annotation`."""
    found: set[str] = set()
    pending = _models_in(annotation)
    while pending:
        model = pending.pop()
        for name, info in model.model_fields.items():
            key = _name_of(model, name, info.alias or name)
            if key not in found:
                found.add(key)
                pending.extend(_models_in(info.annotation))
    return found


def shown(annotation: Any, data: Any) -> set[str]:
    """`Model.alias` of every field of the models of `annotation` that `data` holds with a
    value."""
    found: set[str] = set()
    origin = typing.get_origin(annotation)
    if origin is typing.Annotated:
        return shown(typing.get_args(annotation)[0], data)
    if origin is list and isinstance(data, list):
        for item in data:
            found |= shown(typing.get_args(annotation)[0], item)
    elif origin in (typing.Union, types.UnionType):
        for arg in typing.get_args(annotation):
            found |= shown(arg, data)
    elif (
        isinstance(annotation, type)
        and issubclass(annotation, BaseModel)
        and isinstance(data, dict)
    ):
        for name, info in annotation.model_fields.items():
            alias = info.alias or name
            if data.get(alias) is not None:
                found.add(_name_of(annotation, name, alias))
                found |= shown(info.annotation, data[alias])
    return found


def recorded_body(folder: Path, name: str) -> Any:
    document = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
    return document["response"]["body"] if document["origin"] == "recorded" else None


def unshown(folder: Path, reads: dict[str, Any]) -> set[str]:
    every: set[str] = set()
    seen: set[str] = set()
    for name, annotation in reads.items():
        every |= declared(annotation)
        body = recorded_body(folder, name)
        if body is not None:
            seen |= shown(annotation, body)
    return every - seen


def test_every_field_the_jira_adapter_reads_is_shown_by_a_recording_but_the_workflow_ones() -> None:
    missing = {
        field
        for field in unshown(FIXTURES, JIRA_READS)
        if field.split(".")[0] not in UNCONFIRMED_MODELS
    }

    assert missing == set()


def test_the_jira_fields_no_recording_shows_are_those_of_the_workflow_answers() -> None:
    assert {field.split(".")[0] for field in unshown(FIXTURES, JIRA_READS)} == UNCONFIRMED_MODELS


def test_every_field_the_code_host_adapter_reads_is_shown_by_a_recording() -> None:
    assert unshown(GITHUB, GITHUB_READS) == set()


def test_the_rank_field_the_adapter_looks_up_is_the_one_the_task_search_answers_with() -> None:
    fields = recorded_body(FIXTURES, "field-rank")
    tasks = recorded_body(FIXTURES, "search-tickets-test")

    rank_ids = [
        item["id"]
        for item in fields
        if (item.get("schema") or {}).get("custom") == "com.pyxis.greenhopper.jira:gh-lexo-rank"
    ]

    assert [
        all(isinstance(issue["fields"][rank], str) for issue in tasks["issues"])
        for rank in rank_ids
    ] == [True]
