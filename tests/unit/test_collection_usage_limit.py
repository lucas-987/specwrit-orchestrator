"""A session collected, then judged by the next reconcile: what the collection reads from the
output decides the outcome and the pause."""

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from orchestrator.config.model import Profile
from orchestrator.core.model.attempts import AttemptRecord, AttemptState
from orchestrator.core.model.decision import (
    Action,
    Notify,
    PauseProject,
    RecordOutcome,
    Severity,
    StartSession,
)
from orchestrator.core.model.output import ParsedOutput, UsageLimitNotice, UsageWindow
from orchestrator.core.model.snapshot import Pause, PauseCause, Snapshot
from orchestrator.core.model.tracker_actions import MoveTicket
from orchestrator.core.model.values import Attempt, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey
from orchestrator.core.rules.decide import decide
from orchestrator.parsers import ParserSettings
from support.collecting import PLAIN, STREAM_JSON, Setup, a_session
from support.configs import a_project_config
from support.fakes import FakeEngine
from support.histories import session_of_alpha_10
from support.stream_lines import rate_limit, result, stamped

ALPHA_10 = TicketKey("ALPHA-10")
COLLECTED_AT = datetime(2026, 10, 15, 10, 0, tzinfo=UTC)
RESET = datetime(2026, 10, 15, 17, 10, tzinfo=UTC)
RESET_UNIX = int(RESET.timestamp())
DEFAULT_PAUSE = timedelta(hours=1)
BACKOFF = timedelta(minutes=10)


def outcome_of(
    state: AttemptState, *, tracker_actions: tuple[MoveTicket, ...] = ()
) -> RecordOutcome:
    return RecordOutcome(
        rule="attempt.collect",
        reason=f"ALPHA-10-a1 ended {state.value}",
        ticket=ALPHA_10,
        session=SessionId("ALPHA-10"),
        attempt=Attempt(1),
        outcome=state,
        tracker_actions=tracker_actions,
    )


def pause_until(until: datetime) -> tuple[PauseProject, Notify]:
    return (
        PauseProject(
            rule="project.pause",
            reason=f"ALPHA-10-a1 ended usage_limited: paused until {until.isoformat()}",
            until=until,
        ),
        Notify(
            rule="project.paused",
            reason="ALPHA-10-a1 ended usage_limited",
            event="project.paused",
            severity=Severity.WARNING,
            subject="alpha:usage_limit",
            one_time=False,
            message=f"alpha is paused until {until.isoformat()}: usage limit reached",
        ),
    )


def being_worked() -> Snapshot:
    """The reconcile that follows a collection: the ticket is worked by its attempt 1."""
    return session_of_alpha_10().ran_for(timedelta(hours=1)).collecting().build()


def running_of(snapshot: Snapshot) -> AttemptRecord:
    return dataclasses.replace(
        snapshot.attempts[0],
        state=AttemptState.RUNNING,
        exit_code=None,
        started_at=COLLECTED_AT - timedelta(hours=1),
        ended_at=None,
    )


@dataclass
class Judged:
    session: Setup
    collected: AttemptRecord
    snapshot: Snapshot
    actions: tuple[Action, ...]


async def judged(
    tmp_path: Path,
    lines: list[str],
    profiles: Mapping[str, Profile],
    *,
    exit_code: int,
    parser_settings: ParserSettings | None = None,
) -> Judged:
    """The attempt collected at 10:00, then the actions decided from the record the store holds."""
    snapshot = being_worked()
    session = await a_session(
        tmp_path,
        FakeEngine(output=lines, exit_code=exit_code),
        profiles=profiles,
        parser_settings=parser_settings,
        attempt=running_of(snapshot),
        collected_at=COLLECTED_AT,
    )
    await session.collect()
    [stored] = session.store.attempts(snapshot.project)
    later = dataclasses.replace(snapshot, now=COLLECTED_AT, attempts=(stored,))
    config = a_project_config(default_pause=DEFAULT_PAUSE, retry_backoff=BACKOFF)
    return Judged(session, stored, later, decide(later, config).actions)


@pytest.mark.scenario("M3-S31")
async def test_a_rejected_rate_limit_event_pauses_the_project_until_the_window_resets(
    tmp_path: Path,
) -> None:
    """A rejected rate-limit event pauses the project until the window resets."""
    lines = [rate_limit("rejected", RESET_UNIX, limit_type="five_hour")]

    found = await judged(tmp_path, lines, STREAM_JSON, exit_code=1)

    assert found.actions == (outcome_of(AttemptState.USAGE_LIMITED), *pause_until(RESET))
    ended = dataclasses.replace(found.collected, state=AttemptState.USAGE_LIMITED)
    at_the_reset = dataclasses.replace(
        found.snapshot,
        now=RESET,
        attempts=(ended,),
        pause=Pause(cause=PauseCause.USAGE_LIMIT, since=COLLECTED_AT, until=RESET),
    )
    resumed = decide(at_the_reset, a_project_config(retry_backoff=BACKOFF)).actions
    assert [a.counts_against_budget for a in resumed if isinstance(a, StartSession)] == [False]


@pytest.mark.scenario("M3-S32")
async def test_a_usage_limit_without_a_readable_reset_time_pauses_for_the_default_pause(
    tmp_path: Path,
) -> None:
    """A usage limit without a readable reset time pauses for the default pause."""
    lines = [result(result="You've hit your session limit", api_error="usage_limit_reached")]

    found = await judged(tmp_path, lines, STREAM_JSON, exit_code=1)

    assert found.collected.output == ParsedOutput(
        final_message="You've hit your session limit",
        usage_limit=UsageLimitNotice(message="You've hit your session limit"),
    )
    assert found.actions == (
        outcome_of(AttemptState.USAGE_LIMITED),
        *pause_until(COLLECTED_AT + DEFAULT_PAUSE),
    )


@pytest.mark.scenario("M3-S33")
async def test_an_approaching_limit_is_recorded_without_pausing(tmp_path: Path) -> None:
    """An approaching limit is recorded without pausing."""
    lines = [
        rate_limit(
            "allowed_warning", windows={"seven_day": {"utilization": 0.8, "resetsAt": RESET_UNIX}}
        ),
        result(result="DONE: ALPHA-10 In Review"),
    ]

    found = await judged(tmp_path, lines, STREAM_JSON, exit_code=0)

    submit = MoveTicket(ticket=ALPHA_10, transition=TransitionKey.SUBMIT)
    assert found.actions == (
        outcome_of(AttemptState.DELIVERED, tracker_actions=(submit,)),
        Notify(
            rule="ticket.delivered",
            reason="ALPHA-10-a1 ended delivered",
            event="ticket.delivered",
            severity=Severity.INFO,
            subject="alpha:ALPHA-10-a1",
            one_time=True,
            message="ALPHA-10 is in review (wall time 1:00:00)",
        ),
    )
    [stored] = found.session.store.metrics_of_ticket(ALPHA_10)
    assert stored.metrics.usage_windows == {
        "seven_day": UsageWindow(utilization=0.8, resets_at=RESET)
    }


@pytest.mark.scenario("M3-S34")
async def test_an_extra_pattern_recognises_a_usage_limit_in_a_plain_output(
    tmp_path: Path,
) -> None:
    """An extra pattern recognises a usage limit in a plain output."""
    lines = [stamped("working"), stamped("quota exhausted, try again later")]

    found = await judged(
        tmp_path,
        lines,
        PLAIN,
        exit_code=1,
        parser_settings=ParserSettings(usage_limit_patterns=("quota exhausted",)),
    )

    assert found.actions == (
        outcome_of(AttemptState.USAGE_LIMITED),
        *pause_until(COLLECTED_AT + DEFAULT_PAUSE),
    )
