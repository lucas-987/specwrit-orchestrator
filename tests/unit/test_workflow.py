import pytest

from orchestrator.core.workflow import (
    Fault,
    InvalidMapping,
    TrackerMapping,
    WorkflowState,
    build_mapping,
)

STATES = {
    "not_ready": ["Backlog"],
    "ready_to_pick": ["Ready"],
    "being_worked": ["In Progress"],
    "needs_human": ["Blocked"],
    "awaiting_review": ["In Review", "In QA"],
    "changes_to_address": ["Changes Requested"],
    "finished": ["Done"],
}
TRANSITIONS = {"finish": "Complete"}
MODEL = {
    "milestone_issue_type": "Epic",
    "ticket_issue_type": "Task",
    "dependency_link": "Blocks",
    "milestone_label": "M{n}",
}


def mapping(**states: list[str]) -> TrackerMapping:
    return build_mapping({**STATES, **states}, TRANSITIONS, MODEL)


def faults(
    states: dict[str, list[str]] | None = None,
    transitions: dict[str, str] | None = None,
    model: dict[str, str] | None = None,
) -> list[tuple[str, str]]:
    with pytest.raises(InvalidMapping) as caught:
        build_mapping(
            STATES if states is None else states,
            TRANSITIONS if transitions is None else transitions,
            MODEL if model is None else model,
        )
    return [(fault.path, fault.message) for fault in caught.value.faults]


@pytest.mark.scenario("M0-S13")
@pytest.mark.parametrize(
    ("status", "state"),
    [
        ("In Review", "awaiting_review"),
        ("in qa", "awaiting_review"),
        ("Ready", "ready_to_pick"),
        ("On Hold", "unknown"),
    ],
)
def test_tracker_statuses_translate_to_workflow_states(status: str, state: str) -> None:
    """Tracker statuses translate to workflow states."""
    assert mapping().translate(status) is WorkflowState(state)


@pytest.mark.parametrize("status", ["  in review", "IN REVIEW  ", "\tin review\n"])
def test_case_and_surrounding_spaces_are_ignored(status: str) -> None:
    assert mapping().translate(status) is WorkflowState.AWAITING_REVIEW


def test_inner_spaces_are_significant() -> None:
    assert mapping().translate("In  Review") is WorkflowState.UNKNOWN


def test_the_mapped_names_are_ignored_for_case_and_spaces_too() -> None:
    assert mapping(ready_to_pick=[" READY "]).translate("ready") is WorkflowState.READY_TO_PICK


def test_a_status_mapped_to_no_state_is_unknown() -> None:
    assert mapping().translate("") is WorkflowState.UNKNOWN


def test_a_missing_internal_state_is_refused() -> None:
    states = {name: value for name, value in STATES.items() if name != "needs_human"}

    assert [path for path, _ in faults(states=states)] == ["states.needs_human"]


def test_a_status_mapped_to_two_states_is_named_once_with_its_states() -> None:
    found = faults(states={**STATES, "finished": ["Done"], "awaiting_review": ["Done", "In QA"]})

    assert len(found) == 1
    path, message = found[0]
    assert path == "states"
    assert '"Done"' in message
    assert "awaiting_review" in message
    assert "finished" in message


def test_the_duplicate_check_ignores_case_and_spaces() -> None:
    found = faults(states={**STATES, "not_ready": [" done "]})

    assert [path for path, _ in found] == ["states"]


def test_a_status_repeated_inside_one_state_is_not_a_duplicate() -> None:
    assert mapping(finished=["Done", "done"]).translate("DONE") is WorkflowState.FINISHED


def test_a_missing_finish_transition_is_refused() -> None:
    assert [path for path, _ in faults(transitions={})] == ["transitions.finish"]


@pytest.mark.parametrize(
    "key", ["milestone_issue_type", "ticket_issue_type", "dependency_link", "milestone_label"]
)
def test_a_missing_model_entry_is_refused(key: str) -> None:
    model = {name: value for name, value in MODEL.items() if name != key}

    assert [path for path, _ in faults(model=model)] == [f"model.{key}"]


def test_every_problem_is_reported_together() -> None:
    found = faults(states={}, transitions={}, model={})

    assert len(found) == 7 + 1 + 4


def test_the_mapping_carries_what_it_was_built_from() -> None:
    built = mapping()

    assert built.finish == "Complete"
    assert built.milestone_issue_type == "Epic"
    assert built.ticket_issue_type == "Task"
    assert built.dependency_link == "Blocks"
    assert built.milestone_label == "M{n}"
    assert built.states[WorkflowState.AWAITING_REVIEW] == ("In Review", "In QA")


def test_a_missing_state_is_a_missing_fault_with_its_reason() -> None:
    states = {name: value for name, value in STATES.items() if name != "finished"}

    with pytest.raises(InvalidMapping) as caught:
        build_mapping(states, TRANSITIONS, MODEL)

    assert caught.value.faults == (
        Fault("states.finished", "missing", "no tracker status is mapped to this state"),
    )


def test_a_missing_finish_transition_is_a_missing_fault_with_its_reason() -> None:
    with pytest.raises(InvalidMapping) as caught:
        build_mapping(STATES, {}, MODEL)

    assert caught.value.faults == (
        Fault("transitions.finish", "missing", "the transition that finishes a ticket"),
    )


def test_a_missing_model_entry_is_a_missing_fault_with_its_reason() -> None:
    model = {name: value for name, value in MODEL.items() if name != "dependency_link"}

    with pytest.raises(InvalidMapping) as caught:
        build_mapping(STATES, TRANSITIONS, model)

    assert caught.value.faults == (
        Fault("model.dependency_link", "missing", "required by the mapping"),
    )


def test_a_status_mapped_twice_is_a_duplicate_fault_listing_every_such_status() -> None:
    states = {
        **STATES,
        "finished": ["Done", "Closed"],
        "awaiting_review": [" done ", "In QA", "closed"],
        "not_ready": ["Closed"],
    }

    with pytest.raises(InvalidMapping) as caught:
        build_mapping(states, TRANSITIONS, MODEL)

    assert caught.value.faults == (
        Fault(
            "states",
            "duplicate",
            'mapped twice: "Closed" (awaiting_review, finished, not_ready), '
            '"done" (awaiting_review, finished)',
        ),
    )


def test_the_exception_text_lists_every_fault_with_its_path() -> None:
    with pytest.raises(InvalidMapping) as caught:
        build_mapping(STATES, {}, {})

    assert str(caught.value) == (
        "transitions.finish: the transition that finishes a ticket; "
        "model.milestone_issue_type: required by the mapping; "
        "model.ticket_issue_type: required by the mapping; "
        "model.dependency_link: required by the mapping; "
        "model.milestone_label: required by the mapping"
    )
