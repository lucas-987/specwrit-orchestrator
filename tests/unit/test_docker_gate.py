import pytest

from support.docker_engine import REQUIRE_VARIABLE, unreachable_engine


def test_without_an_engine_the_slow_tests_are_skipped_with_the_reason() -> None:
    with pytest.raises(pytest.skip.Exception) as caught:
        unreachable_engine({})

    assert caught.value.msg == "no container engine is reachable"


def test_when_ci_requires_the_slow_tests_a_missing_engine_fails_the_run() -> None:
    with pytest.raises(pytest.fail.Exception) as caught:
        unreachable_engine({REQUIRE_VARIABLE: "1"})

    assert caught.value.msg == (
        "no container engine is reachable, and REQUIRE_SLOW_TESTS forbids skipping the slow tests"
    )
