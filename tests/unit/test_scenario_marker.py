from pathlib import Path

import pytest

UNREGISTERED_MARKER = "not_registered"
PYPROJECT = Path(__file__).parents[2] / "pyproject.toml"


@pytest.fixture
def project(pytester: pytest.Pytester) -> pytest.Pytester:
    pytester.makepyprojecttoml(PYPROJECT.read_text(encoding="utf-8"))
    return pytester


def test_registered_scenario_marker_is_collected_without_warning(
    project: pytest.Pytester,
) -> None:
    # Built from parts so that the scenario-claim check does not count this fake id.
    scenario_id = "-".join(["M0", "S99"])
    project.makepyfile(
        f"""
        import pytest

        @pytest.mark.scenario({scenario_id!r})
        def test_marked() -> None:
            pass
        """
    )

    result = project.runpytest_subprocess(".")

    result.assert_outcomes(passed=1, warnings=0)


def test_unregistered_marker_fails_collection(project: pytest.Pytester) -> None:
    project.makepyfile(
        f"""
        import pytest

        @pytest.mark.{UNREGISTERED_MARKER}
        def test_marked() -> None:
            pass
        """
    )

    result = project.runpytest_subprocess(".")

    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines([f"*'{UNREGISTERED_MARKER}' not found in `markers`*"])
