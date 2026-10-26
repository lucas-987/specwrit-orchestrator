"""The code host, notifier, heartbeat and clock, in memory."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from orchestrator.core.model.snapshot import PullRequest, PullRequestState


@dataclass
class FakeCodeHost:
    """`put` registers a pull request on a branch; any other branch has none."""

    _pulls: dict[tuple[str, str], PullRequest] = field(default_factory=dict)

    def put(self, branch: str, pull_request: PullRequest) -> None:
        self._pulls[(pull_request.repository, branch)] = pull_request

    async def pull_request(self, repository: str, branch: str) -> PullRequest:
        return self._pulls.get(
            (repository, branch), PullRequest(repository=repository, state=PullRequestState.NONE)
        )


@dataclass
class FakeNotifier:
    sent: list[str] = field(default_factory=list)

    async def send(self, message: str) -> None:
        self.sent.append(message)


@dataclass
class FakeHeartbeat:
    pings: int = 0

    async def ping(self) -> None:
        self.pings += 1


@dataclass
class FakeClock:
    """Reads the time the test set; it never moves by itself."""

    current: datetime = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self.current

    def set(self, moment: datetime) -> None:
        self.current = moment

    def advance(self, by: timedelta) -> None:
        self.current += by


@dataclass
class ManualTime(FakeClock):
    """A clock that moves only when the code sleeps: `slept` lists the sleeps in order."""

    slept: list[timedelta] = field(default_factory=list)

    async def sleep(self, by: timedelta) -> None:
        self.slept.append(by)
        self.advance(by)
