"""The health of each project: its consecutive failed reconciles and the degraded overlay."""

from enum import StrEnum


class Reason(StrEnum):
    TRACKER_UNREACHABLE = "tracker_unreachable"
    CODEHOST_UNREACHABLE = "codehost_unreachable"
    MAPPING_INVALID = "mapping_invalid"
    RECONCILE_ABANDONED = "reconcile_abandoned"


class Health:
    """A failed reconcile counts whatever its cause; a good one resets the count and lifts the
    overlay. The overlay is entered at `threshold` consecutive failures and carries the reason
    of the latest one."""

    def __init__(self) -> None:
        self._failures: dict[str, int] = {}
        self._degraded: dict[str, Reason] = {}

    def reason(self, project: str) -> Reason | None:
        return self._degraded.get(project)

    def failed(self, project: str, reason: Reason, threshold: int) -> bool:
        """Counts a failed reconcile; True when the project enters the overlay with it."""
        count = self._failures.get(project, 0) + 1
        self._failures[project] = count
        if project in self._degraded:
            self._degraded[project] = reason
            return False
        if count < threshold:
            return False
        self._degraded[project] = reason
        return True

    def degrade(self, project: str, reason: Reason) -> bool:
        """Puts the project in the overlay whatever the count; True when it was not in it."""
        entered = project not in self._degraded
        self._degraded[project] = reason
        return entered

    def succeeded(self, project: str) -> Reason | None:
        """Resets the count; the reason of the overlay the project leaves, None if it had none."""
        self._failures.pop(project, None)
        return self._degraded.pop(project, None)
