import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from orchestrator.cli import main

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "orchestrator", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_valid_file_prints_valid_and_exits_zero() -> None:
    result = run("config", "check", "--config", str(EXAMPLE))
    assert result.stdout == "valid\n"
    assert result.stderr == ""
    assert result.returncode == 0


def test_an_invalid_file_lists_every_problem_on_stderr_and_exits_one(
    minimal_toml: str, write_config: Callable[[str], Path]
) -> None:
    path = write_config(
        "unknown_top_level_key = 1\n" + minimal_toml + '\n[reconcile]\ninterval = "10s"\n'
    )

    result = run("config", "check", "--config", str(path))
    assert result.returncode == 1
    assert result.stdout == ""
    lines = result.stderr.splitlines()
    assert any(line.startswith("reconcile.interval:") for line in lines)
    assert any(line.startswith("unknown_top_level_key:") for line in lines)
    assert len(lines) == 2


def test_a_missing_file_exits_two(tmp_path: Path) -> None:
    result = run("config", "check", "--config", str(tmp_path / "absent.toml"))
    assert result.returncode == 2
    assert result.stdout == ""
    assert "absent.toml" in result.stderr


def test_wrong_usage_exits_two() -> None:
    for args in (["config", "check"], ["config"], ["reconcile-once"], ["bogus"], []):
        result = run(*args)
        assert result.returncode == 2, args
        assert result.stdout == ""


def test_main_prints_valid_for_a_valid_file_in_the_test_process(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(["config", "check", "--config", str(EXAMPLE)])

    assert (code, capsys.readouterr().out) == (0, "valid\n")


def test_main_lists_the_problems_of_an_invalid_file_in_the_test_process(
    minimal_toml: str, write_config: Callable[[str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_config(minimal_toml + '\n[reconcile]\ninterval = "10s"\n')

    code = main(["config", "check", "--config", str(path)])

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert captured.err == "reconcile.interval: out of range: 10s is outside the range 30s to 1h\n"


def test_main_exits_two_for_a_missing_file_in_the_test_process(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["config", "check", "--config", str(tmp_path / "absent.toml")])

    assert (code, capsys.readouterr().out) == (2, "")
