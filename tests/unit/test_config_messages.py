from pathlib import Path

import pytest

from orchestrator.config import ConfigError, Kind, Problem, load

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"


def refused(tmp_path: Path, text: str) -> tuple[Problem, ...]:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load(path)
    return caught.value.problems


def example_with(old: str, new: str, *, append: str = "") -> str:
    text = EXAMPLE.read_text(encoding="utf-8")
    assert old in text
    return text.replace(old, new, 1) + append


def test_a_missing_key_says_it_is_required(tmp_path: Path) -> None:
    problems = refused(tmp_path, '[codehost]\nowner = "o"\n')

    assert Problem("codehost.token_env", Kind.MISSING, "the key is required") in problems


def test_an_unknown_key_says_it_is_not_known_here(tmp_path: Path) -> None:
    problems = refused(
        tmp_path, example_with('interval = "3m"', 'interval = "3m"\nintervall = "3m"')
    )

    assert problems == (
        Problem("reconcile.intervall", Kind.UNKNOWN_KEY, "the key is not known here"),
    )


def test_a_wrong_type_says_what_was_expected_and_what_was_found(tmp_path: Path) -> None:
    problems = refused(tmp_path, example_with("", "", append='\n[orchestrator]\ndry_run = "yes"\n'))

    assert problems == (
        Problem("orchestrator.dry_run", Kind.WRONG_TYPE, "expected boolean, got str"),
    )


def test_an_invalid_name_is_quoted_in_the_message(tmp_path: Path) -> None:
    text = example_with(
        "", "", append='\n[runner.profiles."Bad Name"]\nimage = "x"\nargv = ["a"]\n'
    )

    assert refused(tmp_path, text) == (
        Problem(
            "runner.profiles.Bad Name", Kind.INVALID_FORMAT, "the name 'Bad Name' is not valid"
        ),
    )


def test_a_malformed_duration_says_which_pattern_it_breaks(tmp_path: Path) -> None:
    problems = refused(tmp_path, example_with('interval = "3m"', 'interval = "3 m"'))

    assert problems == (
        Problem("reconcile.interval", Kind.INVALID_FORMAT, "'3 m' does not match '^[0-9]+[smhd]$'"),
    )


def test_a_duration_out_of_its_range_names_the_range(tmp_path: Path) -> None:
    problems = refused(tmp_path, example_with('interval = "3m"', 'interval = "10s"'))

    assert problems == (
        Problem("reconcile.interval", Kind.OUT_OF_RANGE, "10s is outside the range 30s to 1h"),
    )


def test_a_duration_too_large_to_represent_is_refused_with_its_value(tmp_path: Path) -> None:
    problems = refused(tmp_path, example_with('interval = "3m"', 'interval = "99999999999999d"'))

    assert problems == (
        Problem(
            "reconcile.interval", Kind.INVALID_FORMAT, "'99999999999999d' is too large a duration"
        ),
    )


def test_a_malformed_size_says_which_pattern_it_breaks(tmp_path: Path) -> None:
    problems = refused(tmp_path, example_with("", "", append='\n[logs]\nsession_max_total = "5"\n'))

    assert problems == (
        Problem(
            "logs.session_max_total",
            Kind.INVALID_FORMAT,
            "'5' does not match '^[0-9]+(B|KB|MB|GB|TB)$'",
        ),
    )


def test_a_syntax_error_names_the_file_and_the_position(tmp_path: Path) -> None:
    problems = refused(tmp_path, "a = [")

    assert problems == (
        Problem(
            "", Kind.SYNTAX_ERROR, f"{tmp_path / 'config.toml'}: Invalid value (at end of document)"
        ),
    )


def test_a_file_that_is_not_utf8_is_a_syntax_error(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b"a = '\xff'\n")

    with pytest.raises(ConfigError) as caught:
        load(path)

    [problem] = caught.value.problems
    assert (problem.path, problem.kind) == ("", Kind.SYNTAX_ERROR)
    assert problem.message.startswith(f"{path}: ")


def test_an_unreadable_file_says_why(tmp_path: Path) -> None:
    missing = tmp_path / "missing.toml"

    with pytest.raises(ConfigError) as caught:
        load(missing)

    assert caught.value.problems == (
        Problem("", Kind.UNREADABLE, f"cannot read {missing}: No such file or directory"),
    )


def test_a_problem_is_printed_with_its_place_its_kind_and_its_message() -> None:
    assert str(Problem("a.b", Kind.MISSING, "the key is required")) == (
        "a.b: missing: the key is required"
    )
    assert str(Problem("", Kind.SYNTAX_ERROR, "bad")) == "(file): syntax error: bad"


def test_a_value_matching_no_accepted_type_says_what_it_found(tmp_path: Path) -> None:
    problems = refused(tmp_path, example_with('address_review = "address"', "address_review = 3"))

    assert problems == (
        Problem(
            "runner.situations.address_review",
            Kind.WRONG_TYPE,
            "no accepted type matches, got int",
        ),
    )


def test_a_wrong_type_inside_an_alternative_is_reported_at_its_own_place(tmp_path: Path) -> None:
    text = example_with('address_review = "address"', "address_review = { profile = 3 }")

    assert refused(tmp_path, text) == (
        Problem(
            "runner.situations.address_review.profile", Kind.WRONG_TYPE, "expected string, got int"
        ),
    )
