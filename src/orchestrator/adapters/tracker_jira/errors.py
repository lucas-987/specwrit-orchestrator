"""What Jira answers that the workflow reads cannot use, other than a peer that does not answer."""

from collections.abc import Sequence


class JiraError(Exception):
    """The common base of what the adapter reports, for a caller that handles them all."""


class TransitionUnconfirmed(JiraError):
    def __init__(self, key: str, transition: str) -> None:
        super().__init__(f'the transition "{transition}" of "{key}" is not yet visible in Jira')


class UnknownProject(JiraError):
    def __init__(self, key: str, messages: Sequence[str]) -> None:
        detail = f" ({'; '.join(messages)})" if messages else ""
        super().__init__(
            f'project "{key}" is unknown to the tracker or not visible to the service account'
            f"{detail}"
        )
        self.key = key


class NoWorkflowScheme(JiraError):
    def __init__(self, key: str) -> None:
        super().__init__(f'project "{key}" has no workflow scheme')
        self.key = key


class UnexpectedAnswer(JiraError):
    def __init__(self, status: int, messages: Sequence[str]) -> None:
        detail = f": {'; '.join(messages)}" if messages else ""
        super().__init__(f"Jira answered {status}{detail}")
        self.status = status
        self.messages = tuple(messages)


class UnrecognisedAnswer(JiraError):
    def __init__(self, read: str, detail: str) -> None:
        super().__init__(f"Jira's answer to {read} was not recognised: {detail}")


class UnconfiguredProject(JiraError):
    def __init__(self, key: str) -> None:
        super().__init__(f'project "{key}" is not in the configuration, or is disabled')
        self.key = key


class BlockerWithoutMilestone(JiraError):
    """A ticket is blocked by an issue whose milestone cannot be told: starting it would risk
    starting before its blocker."""

    def __init__(self, key: str) -> None:
        super().__init__(
            f'blocker "{key}" is in no milestone the tracker lists, or is not visible to the '
            "service account"
        )
        self.key = key


class AnswerLost(JiraError):
    """A write got no answer (a timeout or a dropped connection): Jira may or may not have applied
    it. The caller reads the issue again before it decides anything; the write is never sent a
    second time here."""

    def __init__(self, call: str, reason: str) -> None:
        super().__init__(
            f"the answer of Jira to {call} was lost ({reason}): it may have been applied"
        )
        self.call = call
        self.reason = reason


class ConflictingUpdate(JiraError):
    """Jira answered 409 to a write: the issue was updated at the same time. It is neither a
    refusal nor a failure of the peer; the caller keeps the write to make it again."""

    def __init__(self, call: str) -> None:
        super().__init__(f"Jira answered 409 to {call}: the update conflicts with another")
        self.call = call


class Unusable(Exception):
    """An answer that cannot be used; the reading turns it into `UnrecognisedAnswer`, naming the
    read. Internal to the adapter: it never reaches a caller."""
