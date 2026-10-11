from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

PYPROJECT = Path(__file__).parents[2] / "pyproject.toml"


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makepyprojecttoml(PYPROJECT.read_text(encoding="utf-8"))
    return pytester


def test_registered_scenario_marker_is_collected_without_warning(
    project: pytest.Pytester,
) -> None:
    project.makepyfile(
        """
        import pytest

        @pytest.mark.scenario("M0-S99")
        def test_marked() -> None:
            pass
        """
    )

    result = project.runpytest_subprocess(".")

    result.assert_outcomes(passed=1)
    result.stdout.no_fnmatch_line("*Warning*")


def test_unregistered_marker_fails_collection(project: pytest.Pytester) -> None:
    project.makepyfile(
        """
        import pytest

        @pytest.mark.not_registered
        def test_marked() -> None:
            pass
        """
    )

    result = project.runpytest_subprocess(".")

    assert result.ret != 0
    result.stdout.fnmatch_lines(["*'not_registered' not found in `markers`*"])
