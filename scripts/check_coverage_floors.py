"""Fails when a part of the code is covered below the floor the project set for it.

coverage.py has a single project-wide threshold. The floors per path prefix live in
`[tool.coverage_floors]` of pyproject.toml and are checked against the JSON report.
"""

import json
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SECTION = "coverage_floors"


def floor_failures(files: Mapping[str, Any], floors: Mapping[str, float]) -> list[str]:
    """One message per prefix that is under its floor or matches no measured file."""
    failures: list[str] = []
    for prefix, floor in sorted(floors.items()):
        summaries = [data["summary"] for path, data in files.items() if path.startswith(prefix)]
        if not summaries:
            failures.append(f"{prefix}: no measured file matches this prefix")
            continue
        # Lines and branches together, the way coverage.py computes its own total.
        covered = sum(s["covered_lines"] + s.get("covered_branches", 0) for s in summaries)
        total = sum(s["num_statements"] + s.get("num_branches", 0) for s in summaries)
        percent = 100.0 if total == 0 else 100.0 * covered / total
        if percent < floor:
            failures.append(f"{prefix}: {percent:.1f}% is under the floor of {floor:g}%")
    return failures


def main() -> int:
    report = Path("coverage.json")
    if not report.is_file():
        print("coverage.json is missing: run `coverage json` first", file=sys.stderr)
        return 2
    with open("pyproject.toml", "rb") as handle:
        floors = tomllib.load(handle).get("tool", {}).get(SECTION, {})
    failures = floor_failures(json.loads(report.read_text("utf-8"))["files"], floors)
    for failure in failures:
        print(failure, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
