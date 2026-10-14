from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from orchestrator.config import Config, Kind, Problem, from_mapping
from orchestrator.config.effective import effective
from orchestrator.config.tracker_check import validate_against_tracker
from orchestrator.core.tracker import Transition
from orchestrator.core.workflow import TransitionKey, WorkflowState, build_mapping

type ProblemsOf = Callable[[dict[str, Any]], list[tuple[str, Kind]]]
type Refused = Callable[[dict[str, Any]], tuple[Problem, ...]]

TRANSITIONS = {
    "start": "Start",
    "resume": "Resume",
    "submit": "Submit for review",
    "block": "Block",
    "finish": "Complete",
}
STATUSES = (
    "Backlog",
    "Ready",
    "In Progress",
    "Blocked",
    "In Review",
    "Changes Requested",
    "Done",
)

BOARD = (
    Transition("Start", "Ready", "In Progress"),
    Transition("Resume", "Changes Requested", "In Progress"),
    Transition("Submit for review", "In Progress", "In Review"),
    Transition("Block", "In Progress", "Blocked"),
    Transition("Complete", "In Review", "Done"),
)


@dataclass
class FakeProject:
    statuses: Sequence[str] = STATUSES
    transitions: Sequence[Transition] = BOARD
    issue_types: Sequence[str] = ("Epic", "Task")
    link_types: Sequence[str] = ("Blocks",)


@dataclass
class FakeTracker:
    projects: dict[str, FakeProject] = field(default_factory=lambda: {"ALPHA": FakeProject()})

    def statuses(self, project_key: str) -> Sequence[str]:
        return self.projects[project_key].statuses

    def transitions(self, project_key: str) -> Sequence[Transition]:
        return self.projects[project_key].transitions

    def issue_types(self, project_key: str) -> Sequence[str]:
        return self.projects[project_key].issue_types

    def link_types(self, project_key: str) -> Sequence[str]:
        return self.projects[project_key].link_types


def with_beta(document: dict[str, Any]) -> dict[str, Any]:
    alpha = document["projects"]["alpha"]
    document["projects"]["beta"] = {**alpha, "tracker_key": "BETA", "repositories": ["beta"]}
    return document


def test_a_consistent_mapping_matching_the_tracker_has_no_problem(
    minimal_config: dict[str, Any],
) -> None:
    assert validate_against_tracker(from_mapping(minimal_config), FakeTracker()) == []


@pytest.mark.scenario("M0-S11")
def test_a_mapped_status_missing_from_the_tracker_refuses_the_configuration(
    minimal_config: dict[str, Any],
) -> None:
    """A mapped status missing from the tracker refuses the configuration."""
    minimal_config["tracker"]["states"]["ready_to_pick"] = ["Ready to start"]

    problems = validate_against_tracker(from_mapping(minimal_config), FakeTracker())

    assert [(p.path, p.kind) for p in problems] == [
        ("tracker.states.ready_to_pick", Kind.UNKNOWN_REFERENCE),
        ("tracker.transitions.start", Kind.MISDIRECTED),
    ]
    assert '"Ready to start" does not exist in "ALPHA"' in problems[0].message


@pytest.mark.scenario("M0-S12")
def test_one_tracker_status_cannot_mean_two_things(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    """One tracker status cannot mean two things."""
    minimal_config["tracker"]["states"]["awaiting_review"] = ["Done"]

    problems = refused(minimal_config)

    assert [(p.path, p.kind) for p in problems] == [("tracker.states", Kind.DUPLICATE)]
    assert '"Done" (awaiting_review, finished)' in problems[0].message
    assert "twice" in problems[0].message


def test_status_comparison_for_duplicates_ignores_case_and_spaces(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["tracker"]["states"]["awaiting_review"] = [" done "]

    assert problems_of(minimal_config) == [("tracker.states", Kind.DUPLICATE)]


def test_a_missing_internal_state_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    del minimal_config["tracker"]["states"]["needs_human"]

    assert problems_of(minimal_config) == [("tracker.states.needs_human", Kind.MISSING)]


def test_a_missing_finish_transition_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    del minimal_config["tracker"]["transitions"]["finish"]

    assert problems_of(minimal_config) == [("tracker.transitions.finish", Kind.MISSING)]


@pytest.mark.scenario("M0-S15")
@pytest.mark.parametrize("transition", ["start", "resume", "submit", "block"], ids=str)
def test_every_transition_the_orchestrator_makes_must_be_configured(
    minimal_config: dict[str, Any], problems_of: ProblemsOf, transition: str
) -> None:
    """Every transition the orchestrator makes must be configured."""
    del minimal_config["tracker"]["transitions"][transition]

    assert problems_of(minimal_config) == [(f"tracker.transitions.{transition}", Kind.MISSING)]


def test_the_mapping_built_from_the_configuration_names_the_five_transitions(
    minimal_config: dict[str, Any],
) -> None:
    tracker = from_mapping(minimal_config).tracker

    built = build_mapping(
        {WorkflowState(key): names for key, names in tracker.states.items()},
        {TransitionKey(key): name for key, name in tracker.transitions.items()},
        tracker.model,
    )

    assert built.transitions == {
        TransitionKey.START: "Start",
        TransitionKey.RESUME: "Resume",
        TransitionKey.SUBMIT: "Submit for review",
        TransitionKey.BLOCK: "Block",
        TransitionKey.FINISH: "Complete",
    }


def test_a_file_with_no_transition_reports_the_five_missing_keys_in_one_error(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["tracker"]["transitions"] = {}

    assert problems_of(minimal_config) == [
        ("tracker.transitions.block", Kind.MISSING),
        ("tracker.transitions.finish", Kind.MISSING),
        ("tracker.transitions.resume", Kind.MISSING),
        ("tracker.transitions.start", Kind.MISSING),
        ("tracker.transitions.submit", Kind.MISSING),
    ]


def test_a_project_overriding_only_start_inherits_the_four_other_transitions(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["projects"]["alpha"]["tracker"] = {"transitions": {"start": "Begin"}}

    settings = effective(from_mapping(minimal_config), "alpha").settings

    assert {
        name: settings[("tracker", "transitions", name)].value
        for name in ("start", "resume", "submit", "block", "finish")
    } == {
        "start": "Begin",
        "resume": "Resume",
        "submit": "Submit for review",
        "block": "Block",
        "finish": "Complete",
    }


def test_a_missing_model_entry_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    del minimal_config["tracker"]["model"]["dependency_link"]

    assert problems_of(minimal_config) == [("tracker.model.dependency_link", Kind.MISSING)]


def test_a_project_table_that_breaks_the_merged_mapping_is_refused_with_the_project_path(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["projects"]["alpha"]["tracker"] = {"states": {"finished": ["In Review"]}}

    assert problems_of(minimal_config) == [("projects.alpha.tracker.states", Kind.DUPLICATE)]


def test_a_project_overriding_one_state_keeps_the_other_global_states(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["projects"]["alpha"]["tracker"] = {"states": {"ready_to_pick": ["To Do"]}}
    config = from_mapping(minimal_config)
    tracker = FakeTracker(
        {
            "ALPHA": FakeProject(
                statuses=(*STATUSES, "To Do"),
                transitions=(*BOARD[1:], Transition("Start", "To Do", "In Progress")),
            )
        }
    )

    assert validate_against_tracker(config, tracker) == []


def test_a_project_value_is_checked_against_its_own_tracker_project(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["projects"]["alpha"]["tracker"] = {"states": {"ready_to_pick": ["To Do"]}}

    problems = validate_against_tracker(from_mapping(minimal_config), FakeTracker())

    assert [(p.path, p.kind) for p in problems] == [
        ("projects.alpha.tracker.states.ready_to_pick", Kind.UNKNOWN_REFERENCE),
        ("tracker.transitions.start", Kind.MISDIRECTED),
    ]
    assert '"To Do" does not exist in "ALPHA"' in problems[0].message


def test_the_status_comparison_against_the_tracker_ignores_case_and_spaces(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["tracker"]["states"]["ready_to_pick"] = [" ready "]
    tracker = FakeTracker({"ALPHA": FakeProject(statuses=("READY", *STATUSES[2:], "Backlog"))})

    assert [p.path for p in validate_against_tracker(from_mapping(minimal_config), tracker)] == []


def test_every_problem_across_projects_is_returned(minimal_config: dict[str, Any]) -> None:
    config = from_mapping(with_beta(minimal_config))
    tracker = FakeTracker(
        {
            "ALPHA": FakeProject(statuses=("Backlog",)),
            "BETA": FakeProject(issue_types=("Epic",)),
        }
    )

    problems = validate_against_tracker(config, tracker)

    assert {
        p.message.rsplit(" in ", 1)[-1] for p in problems if "does not exist in" in p.message
    } == {
        '"ALPHA"',
        '"BETA"',
    }
    assert any("Task" in p.message and '"BETA"' in p.message for p in problems)


def test_a_disabled_project_is_not_validated(minimal_config: dict[str, Any]) -> None:
    minimal_config["projects"]["alpha"]["enabled"] = False

    assert validate_against_tracker(from_mapping(minimal_config), FakeTracker({})) == []


def test_a_finish_transition_missing_from_the_tracker_is_refused(
    minimal_config: dict[str, Any],
) -> None:
    tracker = FakeTracker({"ALPHA": FakeProject(transitions=BOARD[:4])})

    problems = validate_against_tracker(from_mapping(minimal_config), tracker)

    assert [(p.path, p.kind) for p in problems] == [
        ("tracker.transitions.finish", Kind.UNKNOWN_REFERENCE)
    ]
    assert '"Complete" does not exist in "ALPHA"' in problems[0].message


@pytest.mark.parametrize(
    "transition",
    [
        Transition("Complete", "In Progress", "Done"),
        Transition("Complete", "In Review", "Backlog"),
        Transition("Complete", "Done", "In Review"),
    ],
)
def test_a_misdirected_finish_transition_is_refused(
    minimal_config: dict[str, Any], transition: Transition
) -> None:
    tracker = FakeTracker({"ALPHA": FakeProject(transitions=(*BOARD[:4], transition))})

    problems = validate_against_tracker(from_mapping(minimal_config), tracker)

    assert [(p.path, p.kind) for p in problems] == [
        ("tracker.transitions.finish", Kind.MISDIRECTED)
    ]
    assert problems[0].message == '"Complete" does not lead from awaiting review to finished'


def test_the_finish_transition_is_found_ignoring_case_and_spaces(
    minimal_config: dict[str, Any],
) -> None:
    tracker = FakeTracker(
        {
            "ALPHA": FakeProject(
                transitions=(*BOARD[:4], Transition(" complete ", "in review", "DONE"))
            )
        }
    )

    assert validate_against_tracker(from_mapping(minimal_config), tracker) == []


def test_one_qualifying_finish_transition_is_enough(minimal_config: dict[str, Any]) -> None:
    tracker = FakeTracker(
        {
            "ALPHA": FakeProject(
                transitions=(
                    *BOARD[:4],
                    Transition("Complete", "In Progress", "Done"),
                    Transition("Complete", "In Review", "Done"),
                )
            )
        }
    )

    assert validate_against_tracker(from_mapping(minimal_config), tracker) == []


@pytest.mark.parametrize(
    ("project", "name", "path"),
    [
        (FakeProject(issue_types=("Task",)), "Epic", "tracker.model.milestone_issue_type"),
        (FakeProject(issue_types=("Epic",)), "Task", "tracker.model.ticket_issue_type"),
        (FakeProject(link_types=()), "Blocks", "tracker.model.dependency_link"),
    ],
)
def test_a_missing_issue_type_or_link_type_is_refused(
    minimal_config: dict[str, Any], project: FakeProject, name: str, path: str
) -> None:
    problems = validate_against_tracker(
        from_mapping(minimal_config), FakeTracker({"ALPHA": project})
    )

    assert [(p.path, p.kind) for p in problems] == [(path, Kind.UNKNOWN_REFERENCE)]
    assert f'"{name}" does not exist in "ALPHA"' in problems[0].message


def test_the_global_and_the_project_problems_are_both_returned(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["tracker"]["states"]["awaiting_review"] = ["Done"]
    minimal_config["projects"]["alpha"]["tracker"] = {"transitions": {"finish": "Complete"}}

    assert problems_of(minimal_config) == [
        ("projects.alpha.tracker.states", Kind.DUPLICATE),
        ("tracker.states", Kind.DUPLICATE),
    ]


def test_a_project_without_its_own_tracker_table_adds_no_problem_of_its_own(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["tracker"]["states"]["awaiting_review"] = ["Done"]

    assert problems_of(minimal_config) == [("tracker.states", Kind.DUPLICATE)]


def test_a_project_overriding_every_table_is_checked_on_its_own(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["projects"]["alpha"]["tracker"] = {
        "states": {"finished": ["In Review"]},
        "transitions": TRANSITIONS,
        "model": {"milestone_label": "M{n}"},
    }

    assert problems_of(minimal_config) == [("projects.alpha.tracker.states", Kind.DUPLICATE)]


SCENARIO_STATUSES = ("Ready", "In Progress", "Blocked", "In Review", "Changes Requested", "Done")


def transition_problems(config: Config, tracker: FakeTracker) -> list[Problem]:
    return [p for p in validate_against_tracker(config, tracker) if ".transitions." in p.path]


@pytest.mark.scenario("M0-S16")
@pytest.mark.parametrize(
    ("transition", "name", "kind", "message"),
    [
        ("start", "Begin", Kind.UNKNOWN_REFERENCE, '"Begin" does not exist in "ALPHA"'),
        (
            "submit",
            "Complete",
            Kind.MISDIRECTED,
            '"Complete" does not lead from being worked to awaiting review',
        ),
        (
            "block",
            "Submit for review",
            Kind.MISDIRECTED,
            '"Submit for review" does not lead from being worked to needs human',
        ),
        (
            "resume",
            "Start",
            Kind.MISDIRECTED,
            '"Start" does not lead from changes to address to being worked',
        ),
    ],
    ids=["start-absent", "submit-complete", "block-submit", "resume-start"],
)
def test_a_configured_transition_must_exist_on_the_board_and_lead_where_it_should(
    minimal_config: dict[str, Any], transition: str, name: str, kind: Kind, message: str
) -> None:
    """A configured transition must exist on the board and lead where it should."""
    minimal_config["tracker"]["transitions"][transition] = name
    tracker = FakeTracker({"ALPHA": FakeProject(statuses=SCENARIO_STATUSES)})

    assert transition_problems(from_mapping(minimal_config), tracker) == [
        Problem(f"tracker.transitions.{transition}", kind, message)
    ]


MOVES = {
    "start": ("start", "Ready", "In Progress", "Start", "ready to pick", "being worked"),
    "resume": (
        "resume",
        "Changes Requested",
        "In Progress",
        "Resume",
        "changes to address",
        "being worked",
    ),
    "submit": (
        "submit",
        "In Progress",
        "In Review",
        "Submit for review",
        "being worked",
        "awaiting review",
    ),
    "block": ("block", "In Progress", "Blocked", "Block", "being worked", "needs human"),
    "finish": ("finish", "In Review", "Done", "Complete", "awaiting review", "finished"),
}


def board_without(name: str, *replacement: Transition) -> tuple[Transition, ...]:
    return (*(t for t in BOARD if t.name != name), *replacement)


def test_the_boards_five_transitions_give_no_problem(minimal_config: dict[str, Any]) -> None:
    assert transition_problems(from_mapping(minimal_config), FakeTracker()) == []


@pytest.mark.parametrize("transition", list(MOVES), ids=str)
def test_a_transition_absent_from_the_board_is_unknown(
    minimal_config: dict[str, Any], transition: str
) -> None:
    _, _, _, name, _, _ = MOVES[transition]
    tracker = FakeTracker({"ALPHA": FakeProject(transitions=board_without(name))})

    assert transition_problems(from_mapping(minimal_config), tracker) == [
        Problem(
            f"tracker.transitions.{transition}",
            Kind.UNKNOWN_REFERENCE,
            f'"{name}" does not exist in "ALPHA"',
        )
    ]


@pytest.mark.parametrize("fault", ["source", "target"], ids=str)
@pytest.mark.parametrize("transition", list(MOVES), ids=str)
def test_a_transition_with_the_wrong_source_or_target_is_misdirected(
    minimal_config: dict[str, Any], transition: str, fault: str
) -> None:
    _, source, target, name, source_words, target_words = MOVES[transition]
    wrong = Transition(
        name,
        "Backlog" if fault == "source" else source,
        "Backlog" if fault == "target" else target,
    )
    tracker = FakeTracker({"ALPHA": FakeProject(transitions=board_without(name, wrong))})

    assert transition_problems(from_mapping(minimal_config), tracker) == [
        Problem(
            f"tracker.transitions.{transition}",
            Kind.MISDIRECTED,
            f'"{name}" does not lead from {source_words} to {target_words}',
        )
    ]


def test_every_transition_is_matched_ignoring_case_and_spaces(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["tracker"]["transitions"] |= {
        "start": " start ",
        "submit": " SUBMIT for review ",
    }
    board = (
        Transition("START", "ready", " In Progress "),
        Transition("Resume", "changes requested", "in progress"),
        Transition("submit FOR review", "IN PROGRESS", "in review"),
        Transition("Block", "In Progress", "Blocked"),
        Transition("Complete", "In Review", "Done"),
    )

    tracker = FakeTracker({"ALPHA": FakeProject(transitions=board)})
    assert transition_problems(from_mapping(minimal_config), tracker) == []


def test_one_qualifying_transition_among_several_of_the_same_name_is_enough(
    minimal_config: dict[str, Any],
) -> None:
    board = (
        Transition("Start", "Backlog", "Done"),
        *BOARD,
        Transition("Start", "Blocked", "Done"),
    )

    tracker = FakeTracker({"ALPHA": FakeProject(transitions=board)})
    assert transition_problems(from_mapping(minimal_config), tracker) == []


def test_a_project_overriding_a_transition_is_reported_at_its_own_path(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["projects"]["alpha"]["tracker"] = {"transitions": {"start": "Begin"}}

    assert transition_problems(from_mapping(minimal_config), FakeTracker()) == [
        Problem(
            "projects.alpha.tracker.transitions.start",
            Kind.UNKNOWN_REFERENCE,
            '"Begin" does not exist in "ALPHA"',
        )
    ]


def test_every_faulty_transition_is_reported_not_only_the_first(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["tracker"]["transitions"] |= {"start": "Begin", "block": "Start"}
    config = from_mapping(minimal_config)

    assert [(p.path, p.kind) for p in transition_problems(config, FakeTracker())] == [
        ("tracker.transitions.start", Kind.UNKNOWN_REFERENCE),
        ("tracker.transitions.block", Kind.MISDIRECTED),
    ]


def test_the_same_fault_in_two_projects_is_reported_for_each(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["tracker"]["transitions"]["start"] = "Begin"
    config = from_mapping(with_beta(minimal_config))

    problems = transition_problems(
        config, FakeTracker({"ALPHA": FakeProject(), "BETA": FakeProject()})
    )

    assert [(p.path, p.message) for p in problems] == [
        ("tracker.transitions.start", '"Begin" does not exist in "ALPHA"'),
        ("tracker.transitions.start", '"Begin" does not exist in "BETA"'),
    ]
