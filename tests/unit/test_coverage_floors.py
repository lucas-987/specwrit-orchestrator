import importlib.util
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_coverage_floors.py"
_spec = importlib.util.spec_from_file_location("check_coverage_floors", SCRIPT)
assert _spec is not None and _spec.loader is not None
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
floor_failures = _module.floor_failures


def measured(covered: int, statements: int, branches: int = 0, taken: int = 0) -> dict[str, Any]:
    return {
        "summary": {
            "covered_lines": covered,
            "num_statements": statements,
            "covered_branches": taken,
            "num_branches": branches,
        }
    }


FILES = {
    "src/p/core/a.py": measured(9, 10),
    "src/p/core/b.py": measured(10, 10),
    "src/p/config/c.py": measured(5, 10),
}


def test_a_prefix_at_or_above_its_floor_passes() -> None:
    assert floor_failures(FILES, {"src/p/core/": 95}) == []


def test_a_prefix_under_its_floor_is_reported_with_its_aggregate() -> None:
    assert floor_failures(FILES, {"src/p/config/": 90}) == [
        "src/p/config/: 50.0% is under the floor of 90%"
    ]


def test_the_floor_applies_to_the_prefix_as_a_whole_not_to_each_file() -> None:
    assert floor_failures(FILES, {"src/p/core/": 95}) == []
    assert floor_failures(FILES, {"src/p/core/": 96}) != []


def test_branches_count_with_lines() -> None:
    files = {"src/p/x.py": measured(10, 10, branches=10, taken=0)}
    assert floor_failures(files, {"src/p/": 60}) == ["src/p/: 50.0% is under the floor of 60%"]


def test_a_prefix_matching_no_file_is_reported() -> None:
    assert floor_failures(FILES, {"src/p/typo/": 10}) == [
        "src/p/typo/: no measured file matches this prefix"
    ]


def test_a_prefix_without_any_statement_counts_as_fully_covered() -> None:
    assert floor_failures({"src/p/e.py": measured(0, 0)}, {"src/p/": 100}) == []


def test_every_failing_prefix_is_reported() -> None:
    assert len(floor_failures(FILES, {"src/p/core/": 100, "src/p/config/": 100})) == 2
