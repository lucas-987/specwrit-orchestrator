import importlib.util
import json
from collections.abc import Sequence
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_mutation_floors.py"
_spec = importlib.util.spec_from_file_location("check_mutation_floors", SCRIPT)
assert _spec is not None and _spec.loader is not None
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
floor_failures = _module.floor_failures
read_verdicts = _module.read_verdicts

KILLED, SURVIVED, NO_TESTS, TIMEOUT, TYPE_CHECK, SKIPPED = 1, 0, 33, 36, 37, 34

VERDICTS: dict[str, Sequence[int | None]] = {
    "src/p/core/a.py": [KILLED] * 9 + [SURVIVED],
    "src/p/core/b.py": [KILLED] * 10,
    "src/p/config/c.py": [KILLED] * 5 + [SURVIVED] * 5,
}


def test_a_prefix_at_or_above_its_floor_passes() -> None:
    assert floor_failures(VERDICTS, {"src/p/core/": 95}) == []


def test_a_prefix_under_its_floor_is_reported_with_its_aggregate() -> None:
    assert floor_failures(VERDICTS, {"src/p/config/": 90}) == [
        "src/p/config/: 50.0% is under the floor of 90%"
    ]


def test_the_score_of_a_prefix_aggregates_its_files() -> None:
    assert floor_failures(VERDICTS, {"src/p/core/": 96}) == [
        "src/p/core/: 95.0% is under the floor of 96%"
    ]


def test_a_prefix_exactly_at_its_floor_passes() -> None:
    assert floor_failures(VERDICTS, {"src/p/config/": 50}) == []


def test_a_prefix_matching_no_mutant_is_reported() -> None:
    assert floor_failures(VERDICTS, {"src/p/other/": 10}) == [
        "src/p/other/: no mutant matches this prefix"
    ]


def test_a_mutant_that_is_not_killed_counts_against_the_score() -> None:
    for code in (SURVIVED, NO_TESTS, TIMEOUT, None):
        verdicts: dict[str, Sequence[int | None]] = {"src/p/a.py": [KILLED, code]}

        assert floor_failures(verdicts, {"src/p/": 60}) == [
            "src/p/: 50.0% is under the floor of 60%"
        ]


def test_an_internal_error_of_the_test_run_counts_as_a_kill() -> None:
    assert floor_failures({"src/p/a.py": [3, 3]}, {"src/p/": 100}) == []


def test_a_mutant_the_type_checker_caught_or_that_was_skipped_is_left_out() -> None:
    verdicts: dict[str, Sequence[int | None]] = {"src/p/a.py": [KILLED, TYPE_CHECK, SKIPPED]}

    assert floor_failures(verdicts, {"src/p/": 100}) == []


def test_a_prefix_whose_mutants_are_all_left_out_is_reported() -> None:
    assert floor_failures({"src/p/a.py": [TYPE_CHECK]}, {"src/p/": 10}) == [
        "src/p/: no mutant matches this prefix"
    ]


def test_the_verdicts_are_read_from_the_files_mutmut_keeps_next_to_the_sources(
    tmp_path: Path,
) -> None:
    meta = tmp_path / "src" / "p" / "a.py.meta"
    meta.parent.mkdir(parents=True)
    meta.write_text(
        json.dumps({"exit_code_by_key": {"p.a.x_f__mutmut_1": 1, "p.a.x_f__mutmut_2": 0}}),
        encoding="utf-8",
    )
    (tmp_path / "mutmut-stats.json").write_text("{}", encoding="utf-8")

    assert read_verdicts(tmp_path) == {"src/p/a.py": [1, 0]}
