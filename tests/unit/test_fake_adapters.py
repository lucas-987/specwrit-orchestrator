from datetime import UTC, datetime, timedelta

from orchestrator.core.model.snapshot import PullRequest, PullRequestState
from orchestrator.core.ports.codehost import CodeHost
from orchestrator.core.ports.runtime import Clock, Heartbeat, Notifier
from support.fakes import FakeClock, FakeCodeHost, FakeHeartbeat, FakeNotifier, ManualTime

BRANCH = "milestone-m1"
OPEN = PullRequest(
    repository="alpha-api", state=PullRequestState.OPEN, url="https://host.example/api/pull/4"
)
MERGED = PullRequest(
    repository="alpha-web", state=PullRequestState.MERGED, url="https://host.example/web/pull/9"
)


def test_the_fakes_are_accepted_where_the_protocols_are_expected() -> None:
    code_host: CodeHost = FakeCodeHost()
    notifier: Notifier = FakeNotifier()
    heartbeat: Heartbeat = FakeHeartbeat()
    clock: Clock = FakeClock()

    assert [code_host, notifier, heartbeat, clock].count(None) == 0


async def test_one_open_and_one_merged_pull_request_on_the_same_branch_in_two_repositories() -> (
    None
):
    host = FakeCodeHost()
    host.put(BRANCH, OPEN)
    host.put(BRANCH, MERGED)

    assert await host.pull_request("alpha-api", BRANCH) == OPEN
    assert await host.pull_request("alpha-web", BRANCH) == MERGED


async def test_a_branch_without_a_pull_request_answers_none_without_a_link() -> None:
    host = FakeCodeHost()
    host.put(BRANCH, OPEN)

    assert await host.pull_request("alpha-api", "milestone-m2") == PullRequest(
        repository="alpha-api", state=PullRequestState.NONE
    )
    assert await host.pull_request("alpha-web", BRANCH) == PullRequest(
        repository="alpha-web", state=PullRequestState.NONE
    )


async def test_the_messages_sent_are_kept_in_order() -> None:
    notifier = FakeNotifier()

    await notifier.send("first")
    await notifier.send("second")

    assert notifier.sent == ["first", "second"]


async def test_the_pings_are_counted() -> None:
    heartbeat = FakeHeartbeat()

    assert heartbeat.pings == 0
    await heartbeat.ping()
    await heartbeat.ping()

    assert heartbeat.pings == 2


def test_the_clock_reads_the_time_the_test_set() -> None:
    clock = FakeClock(datetime(2026, 10, 15, 12, 0, tzinfo=UTC))

    assert clock.now() == datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
    clock.advance(timedelta(minutes=5))
    assert clock.now() == datetime(2026, 10, 15, 12, 5, tzinfo=UTC)
    clock.set(datetime(2027, 1, 1, tzinfo=UTC))
    assert clock.now() == datetime(2027, 1, 1, tzinfo=UTC)


async def test_a_sleep_moves_the_clock_by_what_was_asked_and_is_remembered() -> None:
    time = ManualTime(datetime(2026, 10, 15, 12, 0, tzinfo=UTC))

    await time.sleep(timedelta(seconds=1))
    await time.sleep(timedelta(seconds=2))

    assert time.now() == datetime(2026, 10, 15, 12, 0, 3, tzinfo=UTC)
    assert time.slept == [timedelta(seconds=1), timedelta(seconds=2)]
