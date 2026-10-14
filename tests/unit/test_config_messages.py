from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from orchestrator.config import ConfigError, Kind, Problem, load

type Refused = Callable[[dict[str, Any]], tuple[Problem, ...]]


def test_a_missing_key_says_it_is_required(refused: Refused) -> None:
    problems = refused({"codehost": {"owner": "o"}})

    assert Problem("codehost.token_env", Kind.MISSING, "the key is required") in problems


def test_an_unknown_key_says_it_is_not_known_here(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["reconcile"] = {"interval": "3m", "intervall": "3m"}

    assert refused(minimal_config) == (
        Problem("reconcile.intervall", Kind.UNKNOWN_KEY, "the key is not known here"),
    )


def test_a_wrong_type_says_what_was_expected_and_what_was_found(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["orchestrator"] = {"dry_run": "yes"}

    assert refused(minimal_config) == (
        Problem("orchestrator.dry_run", Kind.WRONG_TYPE, "expected boolean, got str"),
    )


def test_an_invalid_name_is_quoted_in_the_message(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"]["profiles"] = {"Bad Name": {"image": "x", "argv": ["a"]}}

    assert refused(minimal_config) == (
        Problem(
            "runner.profiles.Bad Name", Kind.INVALID_FORMAT, "the name 'Bad Name' is not valid"
        ),
    )


def test_a_malformed_duration_says_which_pattern_it_breaks(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["reconcile"] = {"interval": "3 m"}

    assert refused(minimal_config) == (
        Problem("reconcile.interval", Kind.INVALID_FORMAT, "'3 m' does not match '^[0-9]+[smhd]$'"),
    )


def test_a_duration_out_of_its_range_names_the_range(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["reconcile"] = {"interval": "10s"}

    assert refused(minimal_config) == (
        Problem("reconcile.interval", Kind.OUT_OF_RANGE, "10s is outside the range 30s to 1h"),
    )


def test_a_duration_too_large_to_represent_is_refused_with_its_value(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["reconcile"] = {"interval": "99999999999999d"}

    assert refused(minimal_config) == (
        Problem(
            "reconcile.interval", Kind.INVALID_FORMAT, "'99999999999999d' is too large a duration"
        ),
    )


def test_a_malformed_size_says_which_pattern_it_breaks(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["logs"] = {"session_max_total": "5"}

    assert refused(minimal_config) == (
        Problem(
            "logs.session_max_total",
            Kind.INVALID_FORMAT,
            "'5' does not match '^[0-9]+(B|KB|MB|GB|TB)$'",
        ),
    )


def test_a_syntax_error_names_the_file_and_the_position(
    write_config: Callable[[str], Path],
) -> None:
    path = write_config("a = [")

    with pytest.raises(ConfigError) as caught:
        load(path)

    assert caught.value.problems == (
        Problem("", Kind.SYNTAX_ERROR, f"{path}: Invalid value (at end of document)"),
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


def test_a_value_matching_no_accepted_type_says_what_it_found(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"]["situations"] = {"address_review": 3}

    assert refused(minimal_config) == (
        Problem(
            "runner.situations.address_review",
            Kind.WRONG_TYPE,
            "no accepted type matches, got int",
        ),
    )


def test_a_wrong_type_inside_an_alternative_is_reported_at_its_own_place(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"]["situations"] = {"address_review": {"profile": 3}}

    assert refused(minimal_config) == (
        Problem(
            "runner.situations.address_review.profile", Kind.WRONG_TYPE, "expected string, got int"
        ),
    )
