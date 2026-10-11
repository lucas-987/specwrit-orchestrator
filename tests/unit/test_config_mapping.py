from pathlib import Path

import pytest

from orchestrator.config import ConfigError, Kind, Problem, load

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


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
    path = example_with(tmp_path, ('transitions = { finish = "Complete" }', "transitions = {}"))

    assert [(p.path, p.kind) for p in refused(path)] == [
        ("tracker.transitions.finish", Kind.MISSING)
    ]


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
