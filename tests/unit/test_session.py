import pytest

from orchestrator.core.model.attempt_outcome import (
    AgentStopped,
    Cancelled,
    Delivered,
    Failed,
    HandedToHuman,
    LinkedPullRequest,
    Outcome,
    TimedOut,
    UsageLimited,
)
from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice
from orchestrator.core.model.snapshot import PullRequest, PullRequestState
from orchestrator.core.model.values import TicketKey
from orchestrator.core.session.outcome import compute_outcome

OWN = TicketKey("ALPHA-10")
TICKET_SITUATIONS = [
    Situation.START_TICKET,
    Situation.RESUME_TICKET,
    Situation.ADDRESS_REVIEW,
]
DELIVERED = "DONE: ALPHA-10 In Review"
OPEN = PullRequestState.OPEN


def said(message: str | None) -> ParsedOutput:
    return ParsedOutput(final_message=message)


def url_of(index: int) -> str:
    return f"https://code.example/repo-{index}/pull/1"


def pull_requests(*states: PullRequestState) -> tuple[PullRequest, ...]:
    return tuple(
        PullRequest(
            repository=f"repo-{index}",
            state=state,
            url=None if state is PullRequestState.NONE else url_of(index),
        )
        for index, state in enumerate(states)
    )


def ticket_result(
    exit_code: int | None, message: str | None, situation: Situation = Situation.START_TICKET
) -> Outcome:
    return compute_outcome(
        situation=situation, ticket=OWN, exit_code=exit_code, output=said(message)
    )


def ticket_outcome(
    exit_code: int | None, message: str | None, situation: Situation = Situation.START_TICKET
) -> AttemptState:
    return ticket_result(exit_code, message, situation).state


@pytest.mark.scenario("M1-S26")
@pytest.mark.parametrize(
    ("exit_code", "message", "outcome"),
    [
        pytest.param(0, "DONE: ALPHA-10 In Review", AttemptState.DELIVERED, id="delivered"),
        pytest.param(
            0, "BLOCKED: Which rounding applies?", AttemptState.HANDED_TO_HUMAN, id="blocked"
        ),
        pytest.param(0, "STOPPED: the spec is ambiguous", AttemptState.AGENT_STOPPED, id="stopped"),
        pytest.param(0, "DONE: ALPHA-11 In Review", AttemptState.AGENT_STOPPED, id="other-key"),
        pytest.param(0, "DONE: 2 pull requests", AttemptState.AGENT_STOPPED, id="pull-requests"),
        pytest.param(0, "BLOCKED:", AttemptState.AGENT_STOPPED, id="blocked-without-question"),
        pytest.param(
            0, "ALPHA-10 is done and in review", AttemptState.AGENT_STOPPED, id="free-text"
        ),
        pytest.param(0, "", AttemptState.AGENT_STOPPED, id="empty"),
        pytest.param(1, "DONE: ALPHA-10 In Review", AttemptState.FAILED, id="exit-code-1"),
    ],
)
def test_only_an_exact_outcome_line_naming_the_sessions_own_ticket_delivers_it(
    exit_code: int, message: str, outcome: AttemptState
) -> None:
    """Only an exact outcome line naming the session's own ticket delivers it."""
    assert ticket_outcome(exit_code, message) == outcome


@pytest.mark.parametrize("situation", TICKET_SITUATIONS)
@pytest.mark.parametrize(
    ("message", "outcome"),
    [
        pytest.param(DELIVERED, AttemptState.DELIVERED, id="delivered"),
        pytest.param("BLOCKED: a question", AttemptState.HANDED_TO_HUMAN, id="handed-to-human"),
        pytest.param("STOPPED: a reason", AttemptState.AGENT_STOPPED, id="stopped"),
        pytest.param("DONE: ALPHA-11 In Review", AttemptState.AGENT_STOPPED, id="another-key"),
        pytest.param("DONE: 1 pull requests", AttemptState.AGENT_STOPPED, id="a-count"),
        pytest.param("done: ALPHA-10 In Review", AttemptState.AGENT_STOPPED, id="malformed"),
    ],
)
def test_a_ticket_situation_reads_the_line_for_a_ticket(
    situation: Situation, message: str, outcome: AttemptState
) -> None:
    assert ticket_outcome(0, message, situation) == outcome


def test_a_ticket_situation_without_a_ticket_delivers_nothing() -> None:
    outcome = compute_outcome(
        situation=Situation.START_TICKET, ticket=None, exit_code=0, output=said(DELIVERED)
    ).state

    assert outcome == AttemptState.AGENT_STOPPED


@pytest.mark.parametrize(
    "output",
    [
        pytest.param(None, id="no-parsed-output"),
        pytest.param(ParsedOutput(), id="no-final-message"),
    ],
)
@pytest.mark.parametrize("situation", [*TICKET_SITUATIONS, Situation.PUBLISH_MILESTONE])
def test_an_output_without_a_final_message_is_agent_stopped(
    situation: Situation, output: ParsedOutput | None
) -> None:
    outcome = compute_outcome(
        situation=situation,
        ticket=OWN,
        exit_code=0,
        output=output,
        pull_requests=pull_requests(OPEN),
    ).state

    assert outcome == AttemptState.AGENT_STOPPED


ALL_SITUATIONS = [*TICKET_SITUATIONS, Situation.PUBLISH_MILESTONE]
LIMITED_NOTICE = UsageLimitNotice(message="usage limit reached")
LIMITED = ParsedOutput(final_message=DELIVERED, usage_limit=LIMITED_NOTICE)


def delivering(situation: Situation) -> ParsedOutput:
    return said("DONE: 1 pull requests" if situation is Situation.PUBLISH_MILESTONE else DELIVERED)


@pytest.mark.parametrize("situation", ALL_SITUATIONS)
@pytest.mark.parametrize("exit_code", [0, 1, None], ids=["exit-0", "exit-1", "no-exit-code"])
@pytest.mark.parametrize(
    ("cancelled", "timed_out", "outcome"),
    [
        pytest.param(True, False, AttemptState.CANCELLED, id="cancelled"),
        pytest.param(False, True, AttemptState.TIMED_OUT, id="timed-out"),
        pytest.param(True, True, AttemptState.CANCELLED, id="cancelled-before-timed-out"),
    ],
)
def test_a_stop_by_the_operator_or_the_timeout_wins_whatever_the_line(
    situation: Situation,
    exit_code: int | None,
    cancelled: bool,
    timed_out: bool,
    outcome: AttemptState,
) -> None:
    result = compute_outcome(
        situation=situation,
        ticket=OWN,
        exit_code=exit_code,
        output=delivering(situation),
        pull_requests=pull_requests(OPEN),
        cancelled=cancelled,
        timed_out=timed_out,
    ).state

    assert result == outcome


@pytest.mark.parametrize(
    ("cancelled", "timed_out", "outcome"),
    [
        pytest.param(True, False, AttemptState.CANCELLED, id="cancelled"),
        pytest.param(False, True, AttemptState.TIMED_OUT, id="timed-out"),
        pytest.param(False, False, AttemptState.USAGE_LIMITED, id="neither"),
    ],
)
def test_a_usage_limit_message_comes_after_a_stop_and_before_the_rest(
    cancelled: bool, timed_out: bool, outcome: AttemptState
) -> None:
    result = compute_outcome(
        situation=Situation.START_TICKET,
        ticket=OWN,
        exit_code=1,
        output=LIMITED,
        start_failed=True,
        cancelled=cancelled,
        timed_out=timed_out,
    ).state

    assert result == outcome


@pytest.mark.parametrize("exit_code", [0, 1, 64, 137], ids=str)
def test_a_usage_limit_message_wins_over_a_delivery_line_and_any_exit_code(
    exit_code: int,
) -> None:
    result = compute_outcome(
        situation=Situation.START_TICKET, ticket=OWN, exit_code=exit_code, output=LIMITED
    ).state

    assert result == AttemptState.USAGE_LIMITED


@pytest.mark.parametrize("exit_code", [1, 2, 64, 137], ids=str)
@pytest.mark.parametrize("situation", ALL_SITUATIONS)
def test_a_non_zero_exit_code_fails_the_attempt_whatever_the_line(
    situation: Situation, exit_code: int
) -> None:
    result = compute_outcome(
        situation=situation,
        ticket=OWN,
        exit_code=exit_code,
        output=delivering(situation),
        pull_requests=pull_requests(OPEN),
    ).state

    assert result == AttemptState.FAILED


@pytest.mark.parametrize("exit_code", [None, 0], ids=["no-exit-code", "exit-0"])
def test_a_preparation_or_start_failure_fails_the_attempt(exit_code: int | None) -> None:
    result = compute_outcome(
        situation=Situation.START_TICKET,
        ticket=OWN,
        exit_code=exit_code,
        output=said(DELIVERED),
        start_failed=True,
    ).state

    assert result == AttemptState.FAILED


def test_an_attempt_with_no_exit_code_and_no_known_failure_is_failed() -> None:
    assert ticket_outcome(None, DELIVERED) == AttemptState.FAILED


def publish_outcome(message: str | None, *states: PullRequestState) -> AttemptState:
    return compute_outcome(
        situation=Situation.PUBLISH_MILESTONE,
        ticket=None,
        exit_code=0,
        output=said(message),
        pull_requests=pull_requests(*states),
    ).state


@pytest.mark.parametrize(
    "states",
    [
        pytest.param((OPEN,), id="one-repository"),
        pytest.param((OPEN, OPEN), id="two-repositories"),
    ],
)
def test_publishing_is_delivered_when_every_pull_request_is_open(
    states: tuple[PullRequestState, ...],
) -> None:
    assert publish_outcome("DONE: 2 pull requests", *states) == AttemptState.DELIVERED


@pytest.mark.parametrize(
    "states",
    [
        pytest.param((), id="no-required-repository"),
        pytest.param((PullRequestState.NONE,), id="none-open"),
        pytest.param((PullRequestState.NONE, PullRequestState.NONE), id="none-open-of-two"),
        pytest.param((OPEN, PullRequestState.NONE), id="one-missing"),
        pytest.param((PullRequestState.NONE, OPEN), id="first-missing"),
        pytest.param((PullRequestState.MERGED,), id="merged"),
        pytest.param((OPEN, PullRequestState.MERGED), id="one-merged"),
    ],
)
def test_publishing_is_agent_stopped_when_a_pull_request_is_not_open(
    states: tuple[PullRequestState, ...],
) -> None:
    assert publish_outcome("DONE: 2 pull requests", *states) == AttemptState.AGENT_STOPPED


@pytest.mark.parametrize(
    "message",
    [
        pytest.param(DELIVERED, id="ticket-line"),
        pytest.param("BLOCKED: a question", id="blocked"),
        pytest.param("STOPPED: a reason", id="stopped"),
        pytest.param("DONE: two pull requests", id="malformed-count"),
        pytest.param("", id="empty"),
        pytest.param(None, id="no-final-message"),
    ],
)
def test_publishing_is_agent_stopped_on_a_line_that_is_not_a_count(message: str | None) -> None:
    assert publish_outcome(message, OPEN) == AttemptState.AGENT_STOPPED


def test_publishing_failure_and_a_non_zero_exit_code_are_failed() -> None:
    result = compute_outcome(
        situation=Situation.PUBLISH_MILESTONE,
        ticket=None,
        exit_code=1,
        output=said("DONE: 1 pull requests"),
        pull_requests=pull_requests(OPEN),
    ).state

    assert result == AttemptState.FAILED


def test_the_pull_requests_do_not_matter_to_a_ticket_session() -> None:
    result = compute_outcome(
        situation=Situation.START_TICKET,
        ticket=OWN,
        exit_code=0,
        output=said(DELIVERED),
        pull_requests=pull_requests(PullRequestState.NONE),
    ).state

    assert result == AttemptState.DELIVERED


@pytest.mark.parametrize(
    ("outcome", "state"),
    [
        pytest.param(Delivered(said(DELIVERED)), AttemptState.DELIVERED, id="delivered"),
        pytest.param(HandedToHuman("BLOCKED: q"), AttemptState.HANDED_TO_HUMAN, id="handed"),
        pytest.param(UsageLimited(LIMITED_NOTICE), AttemptState.USAGE_LIMITED, id="limited"),
        pytest.param(AgentStopped(), AttemptState.AGENT_STOPPED, id="stopped"),
        pytest.param(Failed(), AttemptState.FAILED, id="failed"),
        pytest.param(TimedOut(), AttemptState.TIMED_OUT, id="timed-out"),
        pytest.param(Cancelled(), AttemptState.CANCELLED, id="cancelled"),
    ],
)
def test_every_outcome_stands_for_one_attempt_state(outcome: Outcome, state: AttemptState) -> None:
    assert outcome.state is state


def test_a_delivery_carries_the_output_it_was_read_from() -> None:
    output = said(DELIVERED)

    result = compute_outcome(
        situation=Situation.START_TICKET, ticket=OWN, exit_code=0, output=output
    )

    assert result == Delivered(output)


def test_a_publication_delivery_carries_the_output_it_was_read_from() -> None:
    output = said("DONE: 1 pull requests")

    result = compute_outcome(
        situation=Situation.PUBLISH_MILESTONE,
        ticket=None,
        exit_code=0,
        output=output,
        pull_requests=pull_requests(OPEN),
    )

    assert result == Delivered(output, (LinkedPullRequest("repo-0", url_of(0)),))


def test_a_publication_delivery_carries_every_pull_request_with_its_link() -> None:
    output = said("DONE: 2 pull requests")

    result = compute_outcome(
        situation=Situation.PUBLISH_MILESTONE,
        ticket=None,
        exit_code=0,
        output=output,
        pull_requests=pull_requests(OPEN, OPEN),
    )

    assert result == Delivered(
        output, (LinkedPullRequest("repo-0", url_of(0)), LinkedPullRequest("repo-1", url_of(1)))
    )


def test_a_ticket_delivery_carries_no_pull_request() -> None:
    result = compute_outcome(
        situation=Situation.START_TICKET,
        ticket=OWN,
        exit_code=0,
        output=said(DELIVERED),
        pull_requests=pull_requests(OPEN),
    )

    assert isinstance(result, Delivered)
    assert result.pull_requests == ()


def test_publishing_is_agent_stopped_when_an_open_pull_request_has_no_link() -> None:
    result = compute_outcome(
        situation=Situation.PUBLISH_MILESTONE,
        ticket=None,
        exit_code=0,
        output=said("DONE: 1 pull requests"),
        pull_requests=(PullRequest(repository="repo-0", state=OPEN),),
    )

    assert result == AgentStopped()


def test_a_hand_over_carries_the_final_message_for_the_human() -> None:
    assert ticket_result(0, "BLOCKED: Which rounding applies?") == HandedToHuman(
        "BLOCKED: Which rounding applies?"
    )


def test_a_usage_limit_carries_the_notice_it_was_read_from() -> None:
    result = compute_outcome(
        situation=Situation.START_TICKET, ticket=OWN, exit_code=1, output=LIMITED
    )

    assert result == UsageLimited(LIMITED_NOTICE)
