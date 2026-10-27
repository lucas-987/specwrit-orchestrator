"""The container timestamp the engine puts in front of each line of a session's output."""

from datetime import UTC, datetime


def split_timestamp(line: str) -> tuple[datetime, str] | None:
    """The instant (in UTC) and the content of a line written as `<RFC 3339 time> <content>`;
    None when the line does not start with a time that carries its zone."""
    prefix, separator, content = line.partition(" ")
    if not separator:
        return None
    try:
        moment = datetime.fromisoformat(prefix)
        if moment.tzinfo is None:
            return None
        return moment.astimezone(UTC), content
    except (ValueError, OverflowError):
        return None
