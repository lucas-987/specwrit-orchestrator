"""What GitHub answers that the pull request read cannot use, other than a peer that does not
answer."""


class GithubError(Exception):
    """The common base of what the adapter reports, for a caller that handles them all."""


class RepositoryNotFound(GithubError):
    def __init__(self, repository: str) -> None:
        super().__init__(
            f'repository "{repository}" is unknown to the code host or not visible to the token'
        )
        self.repository = repository


class UnexpectedAnswer(GithubError):
    def __init__(self, status: int, message: str | None) -> None:
        super().__init__(f"the code host answered {status}" + (f": {message}" if message else ""))
        self.status = status


class UnrecognisedAnswer(GithubError):
    def __init__(self, read: str, detail: str) -> None:
        super().__init__(f"the answer of the code host to {read} was not recognised: {detail}")
