from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from orchestrator.config import Config, ConfigError, Kind, Problem, load
from orchestrator.config.effective import effective
from orchestrator.config.tracker_check import validate_against_tracker
from orchestrator.core.tracker import Transition
from orchestrator.core.workflow import build_mapping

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


@dataclass
class FakeProject:
    statuses: Sequence[str] = STATUSES
    transitions: Sequence[Transition] = (Transition("Complete", "In Review", "Done"),)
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
        ("tracker.states.ready_to_pick", Kind.UNKNOWN_REFERENCE)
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

    built = build_mapping(tracker.states, tracker.transitions, tracker.model)

    assert (built.start, built.resume, built.submit, built.block, built.finish) == (
        "Start",
        "Resume",
        "Submit for review",
        "Block",
        "Complete",
    )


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
    tracker = FakeTracker({"ALPHA": FakeProject(statuses=(*STATUSES, "To Do"))})

    assert validate_against_tracker(config, tracker) == []


def test_a_project_value_is_checked_against_its_own_tracker_project(tmp_path: Path) -> None:
    append = '\n[projects.alpha.tracker.states]\nready_to_pick = ["To Do"]\n'
    config = load_example(tmp_path, append=append)

    problems = validate_against_tracker(config, FakeTracker())

    assert [(p.path, p.kind) for p in problems] == [
        ("projects.alpha.tracker.states.ready_to_pick", Kind.UNKNOWN_REFERENCE)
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
    tracker = FakeTracker({"ALPHA": FakeProject(transitions=())})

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
    tracker = FakeTracker({"ALPHA": FakeProject(transitions=(transition,))})

    problems = validate_against_tracker(load_example(tmp_path), tracker)

    assert [(p.path, p.kind) for p in problems] == [
        ("tracker.transitions.finish", Kind.MISDIRECTED)
    ]
    assert "awaiting_review" in problems[0].message
    assert "finished" in problems[0].message


def test_the_finish_transition_is_found_ignoring_case_and_spaces(tmp_path: Path) -> None:
    tracker = FakeTracker(
        {"ALPHA": FakeProject(transitions=(Transition(" complete ", "in review", "DONE"),))}
    )

    assert validate_against_tracker(load_example(tmp_path), tracker) == []


def test_one_qualifying_finish_transition_is_enough(tmp_path: Path) -> None:
    tracker = FakeTracker(
        {
            "ALPHA": FakeProject(
                transitions=(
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
