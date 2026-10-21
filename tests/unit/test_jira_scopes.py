from typing import Any

from orchestrator.adapters.tracker_jira.scopes import project_scopes
from orchestrator.config import from_mapping
from orchestrator.core.model.workflow import WorkflowState


def with_beta(document: dict[str, Any], **own: Any) -> dict[str, Any]:
    alpha = document["projects"]["alpha"]
    document["projects"]["beta"] = {**alpha, "tracker_key": "BETA", "repositories": ["beta"], **own}
    return document


def test_a_project_is_scoped_by_its_tracker_key_with_the_global_mapping_and_auto_milestones(
    minimal_config: dict[str, Any],
) -> None:
    scopes = project_scopes(from_mapping(minimal_config))

    scope = scopes["ALPHA"]
    assert (
        list(scopes),
        scope.milestones,
        scope.mapping.translate("In Progress"),
        scope.mapping.milestone_label,
    ) == (["ALPHA"], "auto", WorkflowState.BEING_WORKED, "M{n}")


def test_the_listed_milestones_of_a_project_are_kept(minimal_config: dict[str, Any]) -> None:
    minimal_config["projects"]["alpha"]["milestones"] = ["M2", "M4"]

    scopes = project_scopes(from_mapping(minimal_config))

    assert scopes["ALPHA"].milestones == frozenset({"M2", "M4"})


def test_the_tables_of_a_project_replace_the_global_ones_key_by_key(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["projects"]["alpha"]["tracker"] = {
        "states": {"being_worked": ["Doing"]},
        "model": {"milestone_label": "ms-{n}"},
    }

    scope = project_scopes(from_mapping(minimal_config))["ALPHA"]

    assert (
        scope.mapping.translate("Doing"),
        scope.mapping.translate("In Progress"),
        scope.mapping.translate("Ready"),
        scope.mapping.milestone_label,
    ) == (WorkflowState.BEING_WORKED, WorkflowState.UNKNOWN, WorkflowState.READY_TO_PICK, "ms-{n}")


def test_a_disabled_project_has_no_scope(minimal_config: dict[str, Any]) -> None:
    document = with_beta(minimal_config, enabled=False)

    scopes = project_scopes(from_mapping(document))

    assert list(scopes) == ["ALPHA"]
