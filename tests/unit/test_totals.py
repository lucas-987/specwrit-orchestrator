import pytest

from orchestrator.core.metrics.totals import Total, sum_known


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        pytest.param([120000, 50000], Total(170000, 0), id="every attempt reported"),
        pytest.param([120000, None, 50000], Total(170000, 1), id="one attempt did not report"),
        pytest.param([None, None], Total(None, 2), id="no attempt reported"),
        pytest.param([], Total(None, 0), id="no attempt"),
        pytest.param([0, None], Total(0, 1), id="a reported zero is a known figure"),
    ],
)
def test_total_sums_the_reported_figures_and_counts_the_others(
    values: list[int | None], expected: Total[int]
) -> None:
    assert sum_known(values) == expected


def test_total_of_costs_sums_floats() -> None:
    assert sum_known([1.20, 0.50]) == Total(1.70, 0)
