"""What Jira answers that the workflow reads cannot use, other than a peer that does not answer."""

from collections.abc import Sequence


class JiraError(Exception):
    pass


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
