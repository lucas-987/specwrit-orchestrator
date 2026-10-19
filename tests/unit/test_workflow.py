import pytest

from orchestrator.core.model.workflow import (
    MOVES,
    Fault,
    InvalidMapping,
    TrackerMapping,
    TransitionKey,
    WorkflowState,
    build_mapping,
)

STATES = {
    WorkflowState.NOT_READY: ["Backlog"],
    WorkflowState.READY_TO_PICK: ["Ready"],
    WorkflowState.BEING_WORKED: ["In Progress"],
    WorkflowState.NEEDS_HUMAN: ["Blocked"],
    WorkflowState.AWAITING_REVIEW: ["In Review", "In QA"],
    WorkflowState.CHANGES_TO_ADDRESS: ["Changes Requested"],
    WorkflowState.FINISHED: ["Done"],
}
TRANSITIONS = {
    TransitionKey.START: "Start",
    TransitionKey.RESUME: "Resume",
    TransitionKey.SUBMIT: "Submit for review",
    TransitionKey.BLOCK: "Block",
    TransitionKey.FINISH: "Complete",
}
REASONS = {
    TransitionKey.START: "the transition that starts a ticket",
    TransitionKey.RESUME: "the transition that resumes a ticket",
    TransitionKey.SUBMIT: "the transition that submits a ticket for review",
    TransitionKey.BLOCK: "the transition that blocks a ticket",
    TransitionKey.FINISH: "the transition that finishes a ticket",
}
MODEL = {
    "milestone_issue_type": "Epic",
    "ticket_issue_type": "Task",
    "dependency_link": "Blocks",
    "milestone_label": "M{n}",
}


def mapping(**states: list[str]) -> TrackerMapping:
    named = {WorkflowState(name): statuses for name, statuses in states.items()}
    return build_mapping({**STATES, **named}, TRANSITIONS, MODEL)


def faults(
    states: dict[WorkflowState, list[str]] | None = None,
    transitions: dict[TransitionKey, str] | None = None,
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
    states: dict[WorkflowState, list[str]] = {
        name: value for name, value in STATES.items() if name != WorkflowState.NEEDS_HUMAN
    }

    assert [path for path, _ in faults(states=states)] == ["states.needs_human"]


def test_a_status_mapped_to_two_states_is_named_once_with_its_states() -> None:
    found = faults(
        states={
            **STATES,
            WorkflowState.FINISHED: ["Done"],
            WorkflowState.AWAITING_REVIEW: ["Done", "In QA"],
        }
    )

    assert len(found) == 1
    path, message = found[0]
    assert path == "states"
    assert '"Done"' in message
    assert "awaiting_review" in message
    assert "finished" in message


def test_the_duplicate_check_ignores_case_and_spaces() -> None:
    found = faults(states={**STATES, WorkflowState.NOT_READY: [" done "]})

    assert [path for path, _ in found] == ["states"]


def test_a_status_repeated_inside_one_state_is_not_a_duplicate() -> None:
    assert mapping(finished=["Done", "done"]).translate("DONE") is WorkflowState.FINISHED


@pytest.mark.parametrize("name", list(TRANSITIONS), ids=str)
def test_a_missing_transition_is_refused(name: TransitionKey) -> None:
    transitions = {key: value for key, value in TRANSITIONS.items() if key != name}

    assert [path for path, _ in faults(transitions=transitions)] == [f"transitions.{name.value}"]


@pytest.mark.parametrize(
    "key", ["milestone_issue_type", "ticket_issue_type", "dependency_link", "milestone_label"]
)
def test_a_missing_model_entry_is_refused(key: str) -> None:
    model = {name: value for name, value in MODEL.items() if name != key}

    assert [path for path, _ in faults(model=model)] == [f"model.{key}"]


def test_every_problem_is_reported_together() -> None:
    found = faults(states={}, transitions={}, model={})

    assert len(found) == 7 + 5 + 4


def test_the_mapping_carries_what_it_was_built_from() -> None:
    built = mapping()

    assert built.transitions == {
        TransitionKey.START: "Start",
        TransitionKey.RESUME: "Resume",
        TransitionKey.SUBMIT: "Submit for review",
        TransitionKey.BLOCK: "Block",
        TransitionKey.FINISH: "Complete",
    }
    assert built.milestone_issue_type == "Epic"
    assert built.ticket_issue_type == "Task"
    assert built.dependency_link == "Blocks"
    assert built.milestone_label == "M{n}"
    assert built.states[WorkflowState.AWAITING_REVIEW] == ("In Review", "In QA")


def test_a_missing_state_is_a_missing_fault_with_its_reason() -> None:
    states: dict[WorkflowState, list[str]] = {
        name: value for name, value in STATES.items() if name != WorkflowState.FINISHED
    }

    with pytest.raises(InvalidMapping) as caught:
        build_mapping(states, TRANSITIONS, MODEL)

    assert caught.value.faults == (
        Fault("states.finished", "missing", "no tracker status is mapped to this state"),
    )


@pytest.mark.parametrize("name", list(TRANSITIONS), ids=str)
def test_a_missing_transition_is_a_missing_fault_with_its_reason(name: TransitionKey) -> None:
    transitions = {key: value for key, value in TRANSITIONS.items() if key != name}

    with pytest.raises(InvalidMapping) as caught:
        build_mapping(STATES, transitions, MODEL)

    assert caught.value.faults == (Fault(f"transitions.{name.value}", "missing", REASONS[name]),)


def test_every_missing_transition_is_reported_in_the_order_of_the_moves() -> None:
    with pytest.raises(InvalidMapping) as caught:
        build_mapping(STATES, {}, MODEL)

    assert caught.value.faults == tuple(
        Fault(f"transitions.{name.value}", "missing", reason) for name, reason in REASONS.items()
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
        WorkflowState.FINISHED: ["Done", "Closed"],
        WorkflowState.AWAITING_REVIEW: [" done ", "In QA", "closed"],
        WorkflowState.NOT_READY: ["Closed"],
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
        "transitions.start: the transition that starts a ticket; "
        "transitions.resume: the transition that resumes a ticket; "
        "transitions.submit: the transition that submits a ticket for review; "
        "transitions.block: the transition that blocks a ticket; "
        "transitions.finish: the transition that finishes a ticket; "
        "model.milestone_issue_type: required by the mapping; "
        "model.ticket_issue_type: required by the mapping; "
        "model.dependency_link: required by the mapping; "
        "model.milestone_label: required by the mapping"
    )


def test_the_moves_are_the_five_transitions_with_their_source_and_target_states() -> None:
    assert [(move.name.value, move.source.value, move.target.value) for move in MOVES] == [
        ("start", "ready_to_pick", "being_worked"),
        ("resume", "changes_to_address", "being_worked"),
        ("submit", "being_worked", "awaiting_review"),
        ("block", "being_worked", "needs_human"),
        ("finish", "awaiting_review", "finished"),
    ]
