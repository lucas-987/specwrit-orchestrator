import subprocess
import sys
from pathlib import Path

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


def test_an_invalid_file_lists_every_problem_on_stderr_and_exits_one(tmp_path: Path) -> None:
    text = EXAMPLE.read_text(encoding="utf-8")
    text = text.replace('[reconcile]\ninterval = "3m"', '[reconcile]\ninterval = "10s"', 1)
    text = "unknown_top_level_key = 1\n" + text
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    result = run("config", "check", "--config", str(path))
    assert result.returncode == 1
    assert result.stdout == ""
    lines = result.stderr.splitlines()
    assert any(line.startswith("reconcile.interval:") for line in lines)
    assert any(line.startswith("unknown_top_level_key:") for line in lines)
    assert len(lines) == 2


def test_a_syntax_error_is_an_invalid_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("this is = = not toml", encoding="utf-8")
    result = run("config", "check", "--config", str(path))
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.strip() != ""


def test_a_missing_file_exits_two(tmp_path: Path) -> None:
    result = run("config", "check", "--config", str(tmp_path / "absent.toml"))
    assert result.returncode == 2
    assert result.stdout == ""
    assert "absent.toml" in result.stderr


def test_wrong_usage_exits_two() -> None:
    for args in (["config", "check"], ["config"], ["bogus"], []):
        result = run(*args)
        assert result.returncode == 2, args
        assert result.stdout == ""
