"""How long to wait before trying a call again."""

from datetime import datetime
from email.utils import parsedate_to_datetime

MAX_JITTER = 0.5


def backoff_delay(attempt: int, *, base: float, jitter: float) -> float:
    """The wait before retry number `attempt` (from 1): `base` doubled per attempt, plus up to
    half of it. `jitter` is a draw in [0, 1]. The shortest wait of an attempt is longer than the
    longest of the one before, so the waits always grow.
    """
    return base * 2.0 ** (attempt - 1) * (1 + MAX_JITTER * jitter)


def retry_after_delay(header: str | None, now: datetime) -> float | None:
    """The seconds a `Retry-After` header asks for, in its delay-seconds or HTTP-date form;
    `None` when the header is absent or in neither form.
    """
    if header is None:
        return None
    if header.isascii() and header.isdigit():
        return float(header)
    try:
        return max(0.0, (parsedate_to_datetime(header) - now).total_seconds())
    except (ValueError, TypeError):
        return None
