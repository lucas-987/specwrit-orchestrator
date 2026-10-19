"""How a session attempt ended, with what each ending says.

An ending that is read from the output of the session carries what it was read from, so
whoever reacts to it needs no check that it is there.
"""

from dataclasses import dataclass
from typing import ClassVar

from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice


@dataclass(frozen=True)
class LinkedPullRequest:
    """An open pull request of a milestone, with its link."""

    repository: str
    url: str


@dataclass(frozen=True)
class Delivered:
    """The agent reported the work of the session as done.

    `pull_requests` are those of a delivered milestone, one per required repository; a
    ticket delivers none."""

    output: ParsedOutput
    pull_requests: tuple[LinkedPullRequest, ...] = ()
    state: ClassVar[AttemptState] = AttemptState.DELIVERED


@dataclass(frozen=True)
class HandedToHuman:
    """The agent is blocked and `message`, its final message, is addressed to the human."""

    message: str
    state: ClassVar[AttemptState] = AttemptState.HANDED_TO_HUMAN


@dataclass(frozen=True)
class UsageLimited:
    """The session met a usage limit."""

    notice: UsageLimitNotice
    state: ClassVar[AttemptState] = AttemptState.USAGE_LIMITED


@dataclass(frozen=True)
class AgentStopped:
    """The agent ended without delivering and without a question."""

    state: ClassVar[AttemptState] = AttemptState.AGENT_STOPPED


@dataclass(frozen=True)
class Failed:
    """The session could not start, or ended with an error."""

    state: ClassVar[AttemptState] = AttemptState.FAILED


@dataclass(frozen=True)
class TimedOut:
    """The orchestrator stopped the session at its timeout."""

    state: ClassVar[AttemptState] = AttemptState.TIMED_OUT


@dataclass(frozen=True)
class Cancelled:
    """The operator stopped the session."""

    state: ClassVar[AttemptState] = AttemptState.CANCELLED


type Outcome = (
    Delivered | HandedToHuman | UsageLimited | AgentStopped | Failed | TimedOut | Cancelled
)
