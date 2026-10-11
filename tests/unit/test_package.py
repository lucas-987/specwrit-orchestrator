import orchestrator


def test_package_exposes_a_non_empty_version() -> None:
    assert isinstance(orchestrator.__version__, str)
    assert orchestrator.__version__
