"""A sum over figures that some attempts did not report."""

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Total[T: (int, float)]:
    """The sum of the figures that were reported, and how many were not.

    `value` is None when no figure was reported: an unknown total, never zero."""

    value: T | None
    unreported: int


def sum_known[T: (int, float)](figures: Iterable[T | None]) -> Total[T]:
    figures = list(figures)
    reported = [figure for figure in figures if figure is not None]
    if not reported:
        return Total(None, len(figures))
    total = reported[0]
    for figure in reported[1:]:
        total += figure
    return Total(total, len(figures) - len(reported))
