"""The outcome line: the first line of the agent's final message, parsed strictly."""

import re
from dataclasses import dataclass

from orchestrator.core.model.values import InvalidValue, TicketKey


@dataclass(frozen=True)
class DoneForTicket:
    key: TicketKey


@dataclass(frozen=True)
class DoneWithPullRequests:
    count: int


@dataclass(frozen=True)
class Blocked:
    question: str


@dataclass(frozen=True)
class Stopped:
    reason: str


@dataclass(frozen=True)
class Unparsable:
    """The first line fits no form of the grammar; it counts as `STOPPED:`."""


type OutcomeLine = DoneForTicket | DoneWithPullRequests | Blocked | Stopped | Unparsable

_DONE_TICKET = re.compile(r"DONE: ([^ ]+) In Review")
_DONE_PULL_REQUESTS = re.compile(r"DONE: ([1-9][0-9]{0,8}) pull requests")
_BLOCKED = re.compile(r"BLOCKED: (.*)")
_STOPPED = re.compile(r"STOPPED: (.*)")


def parse_outcome_line(text: str) -> OutcomeLine:
    """Parse the first line of `text`; never raises."""
    line = text.partition("\n")[0]
    if "\r" in line:
        return Unparsable()
    if (match := _DONE_TICKET.fullmatch(line)) is not None:
        try:
            return DoneForTicket(TicketKey(match.group(1)))
        except InvalidValue:
            return Unparsable()
    if (match := _DONE_PULL_REQUESTS.fullmatch(line)) is not None:
        return DoneWithPullRequests(int(match.group(1)))
    if (match := _BLOCKED.fullmatch(line)) is not None and match.group(1).strip():
        return Blocked(match.group(1))
    if (match := _STOPPED.fullmatch(line)) is not None and match.group(1).strip():
        return Stopped(match.group(1))
    return Unparsable()
