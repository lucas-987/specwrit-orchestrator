from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from orchestrator.config import Config, ConfigError, Kind, Problem, load
from orchestrator.config.effective import effective
from orchestrator.config.tracker_check import validate_against_tracker
from orchestrator.core.tracker import Transition
from orchestrator.core.workflow import TransitionKey, WorkflowState, build_mapping

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"
TRANSITIONS = (
    'transitions = { start = "Start", resume = "Resume", submit = "Submit for review", '
    'block = "Block", finish = "Complete" }'
)
BETA = '\n[projects.beta]\ntracker_key = "BETA"\nrepositories = ["beta"]\n'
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


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def load_example(tmp_path: Path, *changes: tuple[str, str], append: str = "") -> Config:
    return load(example_with(tmp_path, *changes, append=append))


def example_with(tmp_path: Path, *changes: tuple[str, str], append: str = "") -> Path:
    text = EXAMPLE.read_text(encoding="utf-8")
    for old, new in changes:
        assert old in text
        text = text.replace(old, new, 1)
    return write(tmp_path, text + append)


def refused(path: Path) -> tuple[Problem, ...]:
    with pytest.raises(ConfigError) as caught:
        load(path)
    return caught.value.problems


def problems_of(config: Config, tracker: FakeTracker) -> list[tuple[str, Kind]]:
    return [(p.path, p.kind) for p in validate_against_tracker(config, tracker)]


def test_a_consistent_mapping_matching_the_tracker_has_no_problem(tmp_path: Path) -> None:
    assert validate_against_tracker(load_example(tmp_path), FakeTracker()) == []


@pytest.mark.scenario("M0-S11")
def test_a_mapped_status_missing_from_the_tracker_refuses_the_configuration(
    tmp_path: Path,
) -> None:
    """A mapped status missing from the tracker refuses the configuration."""
    config = load_example(
        tmp_path, ('ready_to_pick = ["Ready"]', 'ready_to_pick = ["Ready to start"]')
    )

    problems = validate_against_tracker(config, FakeTracker())

    assert [(p.path, p.kind) for p in problems] == [
        ("tracker.states.ready_to_pick", Kind.UNKNOWN_REFERENCE),
        ("tracker.transitions.start", Kind.MISDIRECTED),
    ]
    assert '"Ready to start" does not exist in "ALPHA"' in problems[0].message


@pytest.mark.scenario("M0-S12")
def test_one_tracker_status_cannot_mean_two_things(tmp_path: Path) -> None:
    """One tracker status cannot mean two things."""
    path = example_with(tmp_path, ('awaiting_review = ["In Review"]', 'awaiting_review = ["Done"]'))

    problems = refused(path)

    assert [(p.path, p.kind) for p in problems] == [("tracker.states", Kind.DUPLICATE)]
    assert '"Done" (awaiting_review, finished)' in problems[0].message
    assert "twice" in problems[0].message


def test_status_comparison_for_duplicates_ignores_case_and_spaces(tmp_path: Path) -> None:
    path = example_with(
        tmp_path, ('awaiting_review = ["In Review"]', 'awaiting_review = [" done "]')
    )

    assert [(p.path, p.kind) for p in refused(path)] == [("tracker.states", Kind.DUPLICATE)]


def test_a_missing_internal_state_is_refused(tmp_path: Path) -> None:
    path = example_with(tmp_path, ('needs_human = ["Blocked"], ', ""))

    assert [(p.path, p.kind) for p in refused(path)] == [
        ("tracker.states.needs_human", Kind.MISSING)
    ]


def test_a_missing_finish_transition_is_refused(tmp_path: Path) -> None:
    path = example_with(tmp_path, (TRANSITIONS, TRANSITIONS.replace(', finish = "Complete"', "")))

    assert [(p.path, p.kind) for p in refused(path)] == [
        ("tracker.transitions.finish", Kind.MISSING)
    ]


@pytest.mark.scenario("M0-S15")
@pytest.mark.parametrize("transition", ["start", "resume", "submit", "block"], ids=str)
def test_every_transition_the_orchestrator_makes_must_be_configured(
    tmp_path: Path, transition: str
) -> None:
    """Every transition the orchestrator makes must be configured."""
    names = {
        "start": "Start",
        "resume": "Resume",
        "submit": "Submit for review",
        "block": "Block",
        "finish": "Complete",
    }
    del names[transition]
    table = ", ".join(f'{key} = "{name}"' for key, name in names.items())
    path = example_with(tmp_path, (TRANSITIONS, f"transitions = {{ {table} }}"))

    assert [(p.path, p.kind) for p in refused(path)] == [
        (f"tracker.transitions.{transition}", Kind.MISSING)
    ]


def test_the_mapping_built_from_the_example_names_the_five_transitions(tmp_path: Path) -> None:
    tracker = load_example(tmp_path).tracker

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
    tmp_path: Path,
) -> None:
    path = example_with(tmp_path, (TRANSITIONS, "transitions = {}"))

    assert [(p.path, p.kind) for p in refused(path)] == [
        ("tracker.transitions.block", Kind.MISSING),
        ("tracker.transitions.finish", Kind.MISSING),
        ("tracker.transitions.resume", Kind.MISSING),
        ("tracker.transitions.start", Kind.MISSING),
        ("tracker.transitions.submit", Kind.MISSING),
    ]


def test_a_project_overriding_only_start_inherits_the_four_other_transitions(
    tmp_path: Path,
) -> None:
    append = '\n[projects.alpha.tracker.transitions]\nstart = "Begin"\n'

    settings = effective(load_example(tmp_path, append=append), "alpha").settings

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


def test_a_missing_model_entry_is_refused(tmp_path: Path) -> None:
    path = example_with(tmp_path, ('dependency_link = "Blocks", ', ""))

    assert [(p.path, p.kind) for p in refused(path)] == [
        ("tracker.model.dependency_link", Kind.MISSING)
    ]


def test_a_project_table_that_breaks_the_merged_mapping_is_refused_with_the_project_path(
    tmp_path: Path,
) -> None:
    append = '\n[projects.alpha.tracker.states]\nfinished = ["In Review"]\n'

    path = example_with(tmp_path, append=append)

    assert [(p.path, p.kind) for p in refused(path)] == [
        ("projects.alpha.tracker.states", Kind.DUPLICATE)
    ]


def test_a_project_overriding_one_state_keeps_the_other_global_states(tmp_path: Path) -> None:
    append = '\n[projects.alpha.tracker.states]\nready_to_pick = ["To Do"]\n'
    config = load_example(tmp_path, append=append)
    tracker = FakeTracker(
        {
            "ALPHA": FakeProject(
                statuses=(*STATUSES, "To Do"),
                transitions=(*BOARD[1:], Transition("Start", "To Do", "In Progress")),
            )
        }
    )

    assert validate_against_tracker(config, tracker) == []


def test_a_project_value_is_checked_against_its_own_tracker_project(tmp_path: Path) -> None:
    append = '\n[projects.alpha.tracker.states]\nready_to_pick = ["To Do"]\n'
    config = load_example(tmp_path, append=append)

    problems = validate_against_tracker(config, FakeTracker())

    assert [(p.path, p.kind) for p in problems] == [
        ("projects.alpha.tracker.states.ready_to_pick", Kind.UNKNOWN_REFERENCE),
        ("tracker.transitions.start", Kind.MISDIRECTED),
    ]
    assert '"To Do" does not exist in "ALPHA"' in problems[0].message


def test_the_status_comparison_against_the_tracker_ignores_case_and_spaces(
    tmp_path: Path,
) -> None:
    config = load_example(tmp_path, ('ready_to_pick = ["Ready"]', 'ready_to_pick = [" ready "]'))
    tracker = FakeTracker({"ALPHA": FakeProject(statuses=("READY", *STATUSES[2:], "Backlog"))})

    assert [p.path for p in validate_against_tracker(config, tracker)] == []


def test_every_problem_across_projects_is_returned(tmp_path: Path) -> None:
    config = load_example(tmp_path, append=BETA)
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


def test_a_disabled_project_is_not_validated(tmp_path: Path) -> None:
    config = load_example(
        tmp_path, ('tracker_key = "ALPHA"', 'tracker_key = "ALPHA"\nenabled = false')
    )

    assert validate_against_tracker(config, FakeTracker({})) == []


def test_a_finish_transition_missing_from_the_tracker_is_refused(tmp_path: Path) -> None:
    tracker = FakeTracker({"ALPHA": FakeProject(transitions=BOARD[:4])})

    problems = validate_against_tracker(load_example(tmp_path), tracker)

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
def test_a_misdirected_finish_transition_is_refused(tmp_path: Path, transition: Transition) -> None:
    tracker = FakeTracker({"ALPHA": FakeProject(transitions=(*BOARD[:4], transition))})

    problems = validate_against_tracker(load_example(tmp_path), tracker)

    assert [(p.path, p.kind) for p in problems] == [
        ("tracker.transitions.finish", Kind.MISDIRECTED)
    ]
    assert problems[0].message == '"Complete" does not lead from awaiting review to finished'


def test_the_finish_transition_is_found_ignoring_case_and_spaces(tmp_path: Path) -> None:
    tracker = FakeTracker(
        {
            "ALPHA": FakeProject(
                transitions=(*BOARD[:4], Transition(" complete ", "in review", "DONE"))
            )
        }
    )

    assert validate_against_tracker(load_example(tmp_path), tracker) == []


def test_one_qualifying_finish_transition_is_enough(tmp_path: Path) -> None:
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

    assert validate_against_tracker(load_example(tmp_path), tracker) == []


@pytest.mark.parametrize(
    ("project", "name", "path"),
    [
        (FakeProject(issue_types=("Task",)), "Epic", "tracker.model.milestone_issue_type"),
        (FakeProject(issue_types=("Epic",)), "Task", "tracker.model.ticket_issue_type"),
        (FakeProject(link_types=()), "Blocks", "tracker.model.dependency_link"),
    ],
)
def test_a_missing_issue_type_or_link_type_is_refused(
    tmp_path: Path, project: FakeProject, name: str, path: str
) -> None:
    problems = validate_against_tracker(load_example(tmp_path), FakeTracker({"ALPHA": project}))

    assert [(p.path, p.kind) for p in problems] == [(path, Kind.UNKNOWN_REFERENCE)]
    assert f'"{name}" does not exist in "ALPHA"' in problems[0].message


def test_the_global_and_the_project_problems_are_both_returned(tmp_path: Path) -> None:
    path = example_with(
        tmp_path,
        ('awaiting_review = ["In Review"]', 'awaiting_review = ["Done"]'),
        append='\n[projects.alpha.tracker.transitions]\nfinish = "Complete"\n',
    )

    assert [(p.path, p.kind) for p in refused(path)] == [
        ("projects.alpha.tracker.states", Kind.DUPLICATE),
        ("tracker.states", Kind.DUPLICATE),
    ]


def test_a_project_without_its_own_tracker_table_adds_no_problem_of_its_own(
    tmp_path: Path,
) -> None:
    path = example_with(tmp_path, ('awaiting_review = ["In Review"]', 'awaiting_review = ["Done"]'))

    assert [(p.path, p.kind) for p in refused(path)] == [("tracker.states", Kind.DUPLICATE)]


def test_a_project_overriding_every_table_is_checked_on_its_own(tmp_path: Path) -> None:
    append = (
        "\n[projects.alpha.tracker]\n"
        'states = { finished = ["In Review"] }\n' + TRANSITIONS + "\n"
        'model = { milestone_label = "M{n}" }\n'
    )

    path = example_with(tmp_path, append=append)

    assert [(p.path, p.kind) for p in refused(path)] == [
        ("projects.alpha.tracker.states", Kind.DUPLICATE)
    ]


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
    tmp_path: Path, transition: str, name: str, kind: Kind, message: str
) -> None:
    """A configured transition must exist on the board and lead where it should."""
    default = {
        "start": "Start",
        "resume": "Resume",
        "submit": "Submit for review",
        "block": "Block",
    }
    config = load_example(
        tmp_path, (f'{transition} = "{default[transition]}"', f'{transition} = "{name}"')
    )
    tracker = FakeTracker({"ALPHA": FakeProject(statuses=SCENARIO_STATUSES)})

    assert transition_problems(config, tracker) == [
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


def test_the_documented_boards_five_transitions_give_no_problem(tmp_path: Path) -> None:
    assert transition_problems(load_example(tmp_path), FakeTracker()) == []


@pytest.mark.parametrize("transition", list(MOVES), ids=str)
def test_a_transition_absent_from_the_board_is_unknown(tmp_path: Path, transition: str) -> None:
    _, _, _, name, _, _ = MOVES[transition]
    tracker = FakeTracker({"ALPHA": FakeProject(transitions=board_without(name))})

    assert transition_problems(load_example(tmp_path), tracker) == [
        Problem(
            f"tracker.transitions.{transition}",
            Kind.UNKNOWN_REFERENCE,
            f'"{name}" does not exist in "ALPHA"',
        )
    ]


@pytest.mark.parametrize("fault", ["source", "target"], ids=str)
@pytest.mark.parametrize("transition", list(MOVES), ids=str)
def test_a_transition_with_the_wrong_source_or_target_is_misdirected(
    tmp_path: Path, transition: str, fault: str
) -> None:
    _, source, target, name, source_words, target_words = MOVES[transition]
    wrong = Transition(
        name,
        "Backlog" if fault == "source" else source,
        "Backlog" if fault == "target" else target,
    )
    tracker = FakeTracker({"ALPHA": FakeProject(transitions=board_without(name, wrong))})

    assert transition_problems(load_example(tmp_path), tracker) == [
        Problem(
            f"tracker.transitions.{transition}",
            Kind.MISDIRECTED,
            f'"{name}" does not lead from {source_words} to {target_words}',
        )
    ]


def test_every_transition_is_matched_ignoring_case_and_spaces(tmp_path: Path) -> None:
    config = load_example(
        tmp_path,
        ('start = "Start"', 'start = " start "'),
        ('submit = "Submit for review"', 'submit = " SUBMIT for review "'),
    )
    board = (
        Transition("START", "ready", " In Progress "),
        Transition("Resume", "changes requested", "in progress"),
        Transition("submit FOR review", "IN PROGRESS", "in review"),
        Transition("Block", "In Progress", "Blocked"),
        Transition("Complete", "In Review", "Done"),
    )

    assert transition_problems(config, FakeTracker({"ALPHA": FakeProject(transitions=board)})) == []


def test_one_qualifying_transition_among_several_of_the_same_name_is_enough(
    tmp_path: Path,
) -> None:
    board = (
        Transition("Start", "Backlog", "Done"),
        *BOARD,
        Transition("Start", "Blocked", "Done"),
    )

    assert (
        transition_problems(
            load_example(tmp_path), FakeTracker({"ALPHA": FakeProject(transitions=board)})
        )
        == []
    )


def test_a_project_overriding_a_transition_is_reported_at_its_own_path(tmp_path: Path) -> None:
    config = load_example(
        tmp_path, append='\n[projects.alpha.tracker.transitions]\nstart = "Begin"\n'
    )

    assert transition_problems(config, FakeTracker()) == [
        Problem(
            "projects.alpha.tracker.transitions.start",
            Kind.UNKNOWN_REFERENCE,
            '"Begin" does not exist in "ALPHA"',
        )
    ]


def test_every_faulty_transition_is_reported_not_only_the_first(tmp_path: Path) -> None:
    config = load_example(
        tmp_path, ('start = "Start"', 'start = "Begin"'), ('block = "Block"', 'block = "Start"')
    )

    assert [(p.path, p.kind) for p in transition_problems(config, FakeTracker())] == [
        ("tracker.transitions.start", Kind.UNKNOWN_REFERENCE),
        ("tracker.transitions.block", Kind.MISDIRECTED),
    ]


def test_the_same_fault_in_two_projects_is_reported_for_each(tmp_path: Path) -> None:
    config = load_example(
        tmp_path,
        ('start = "Start"', 'start = "Begin"'),
        append=BETA,
    )

    problems = transition_problems(
        config, FakeTracker({"ALPHA": FakeProject(), "BETA": FakeProject()})
    )

    assert [(p.path, p.message) for p in problems] == [
        ("tracker.transitions.start", '"Begin" does not exist in "ALPHA"'),
        ("tracker.transitions.start", '"Begin" does not exist in "BETA"'),
    ]
