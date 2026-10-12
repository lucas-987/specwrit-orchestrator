"""Fails when a part of the code kills fewer mutants than the floor the project set for it.

mutmut reports a single score. The floors per path prefix live in `[tool.mutation_floors]` of
pyproject.toml and are checked against the verdicts mutmut keeps next to each mutated file.
"""

import json
import sys
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path

SECTION = "mutation_floors"
RESULTS = Path("mutants")
# mutmut counts an internal error of the test run as a kill, like a failing test.
KILLED = frozenset({1, 3})
# A mutant the type checker already refuses was never run, so it says nothing about the tests.
OUT_OF_SCOPE = frozenset({34, 37})


def floor_failures(
    verdicts: Mapping[str, Sequence[int | None]], floors: Mapping[str, float]
) -> list[str]:
    """One message per prefix that is under its floor or matches no mutated file.

    A mutant that is not killed counts against the score, whether it survived, had no test,
    timed out or was never run.
    """
    failures: list[str] = []
    for prefix, floor in sorted(floors.items()):
        codes = [
            code
            for path, codes in verdicts.items()
            if path.startswith(prefix)
            for code in codes
            if code not in OUT_OF_SCOPE
        ]
        if not codes:
            failures.append(f"{prefix}: no mutant matches this prefix")
            continue
        percent = 100.0 * sum(code in KILLED for code in codes) / len(codes)
        if percent < floor:
            failures.append(f"{prefix}: {percent:.1f}% is under the floor of {floor:g}%")
    return failures


def read_verdicts(results: Path) -> dict[str, list[int | None]]:
    """The exit code of each mutant by the path of the file it mutates."""
    return {
        str(meta.relative_to(results).with_suffix("")): list(
            json.loads(meta.read_text("utf-8"))["exit_code_by_key"].values()
        )
        for meta in sorted(results.rglob("*.py.meta"))
    }


def main() -> int:
    if not RESULTS.is_dir():
        print("mutants/ is missing: run `mutmut run` first", file=sys.stderr)
        return 2
    with open("pyproject.toml", "rb") as handle:
        floors = tomllib.load(handle).get("tool", {}).get(SECTION, {})
    failures = floor_failures(read_verdicts(RESULTS), floors)
    for failure in failures:
        print(failure, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
