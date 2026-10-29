"""`GET /v1/projects`: what the store and the daemon say about each project."""

import asyncio
import time
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiohttp
import pytest

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.api.projects import project_states
from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.decision import Decision, MilestonePhase
from orchestrator.core.model.snapshot import Hold, HoldReason, Pause, PauseCause
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import WorkflowState
from orchestrator.core.ports.engine import Container, ContainerRole
from orchestrator.core.ports.store import DecisionEntry
from orchestrator.core.ports.tracker import TrackedMilestone
from support.daemon import HeldEngine, Rig, a_rig, until
from support.fakes import FakeTracker
from support.maintenance_api import response_errors
from support.reconcile_once import ALPHA, READY_SINCE, a_ticket, opened_store
from support.records import ALPHA_10, ALPHA_11, BETA, M1, NOW, SESSION, publishing, record

SINCE = datetime(2026, 10, 15, 11, 0, tzinfo=UTC)
RESET = datetime(2026, 10, 15, 17, 10, tzinfo=UTC)
M2 = Milestone("M2")


def quiet_project(project: str, **changes: Any) -> dict[str, Any]:
    """The state of a project that holds nothing back; `changes` replace its fields."""
    return {
        "project": project,
        "paused": None,
        "degraded": None,
        "kill_switch": False,
        "milestones": [],
        "held_tickets": [],
        "active_attempts": [],
    } | changes


def journal(store: SqliteStore, project: Any, id_: str, **phases: MilestonePhase) -> None:
    store.record_decision(
        DecisionEntry(
            id=id_,
            project=project,
            at=NOW,
            dry_run=False,
            snapshot_digest="digest",
            decision=Decision(
                actions=(), phases={Milestone(name): phase for name, phase in phases.items()}
            ),
        )
    )


@pytest.fixture
def store(tmp_path: Path) -> Any:
    with opened_store(tmp_path) as opened:
        yield opened


def test_a_project_never_reconciled_is_listed_with_no_phase(store: SqliteStore) -> None:
    assert project_states(["alpha"], store, lambda project: None) == [quiet_project("alpha")]


def test_the_phases_come_from_the_last_reconcile_in_the_order_of_its_decision(
    store: SqliteStore,
) -> None:
    journal(store, ALPHA, "d-1", M1=MilestonePhase.PLANNED)
    journal(store, ALPHA, "d-2", M2=MilestonePhase.IN_REVIEW, M1=MilestonePhase.IMPLEMENTING)

    assert project_states(["alpha"], store, lambda project: None) == [
        quiet_project(
            "alpha",
            milestones=[
                {"milestone": "M2", "phase": "in_review"},
                {"milestone": "M1", "phase": "implementing"},
            ],
        )
    ]


def test_a_usage_limit_pause_shows_its_cause_its_message_and_its_end(store: SqliteStore) -> None:
    store.set_pause(
        ALPHA,
        Pause(cause=PauseCause.USAGE_LIMIT, since=SINCE, until=RESET, reason="limit reached"),
    )

    assert project_states(["alpha"], store, lambda project: None) == [
        quiet_project(
            "alpha",
            paused={
                "cause": "usage_limit",
                "since": "2026-10-15T11:00:00Z",
                "until": "2026-10-15T17:10:00Z",
                "reason": "limit reached",
            },
        )
    ]


def test_a_manual_pause_shows_its_reason_and_no_end(store: SqliteStore) -> None:
    store.set_pause(ALPHA, Pause(cause=PauseCause.MANUAL, since=SINCE, reason="maintenance"))

    assert project_states(["alpha"], store, lambda project: None) == [
        quiet_project(
            "alpha",
            paused={
                "cause": "manual",
                "since": "2026-10-15T11:00:00Z",
                "until": None,
                "reason": "maintenance",
            },
        )
    ]


@pytest.mark.parametrize("field", ["since", "until"])
def test_pause_times_are_written_in_utc_whatever_their_offset_or_the_host_zone(
    store: SqliteStore, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        elsewhere = datetime(2026, 10, 15, 13, 0, tzinfo=timezone(timedelta(hours=2)))
        store.set_pause(
            ALPHA,
            Pause(
                cause=PauseCause.USAGE_LIMIT,
                since=elsewhere if field == "since" else SINCE,
                until=elsewhere if field == "until" else RESET,
            ),
        )

        paused = project_states(["alpha"], store, lambda project: None)[0]["paused"]
    finally:
        monkeypatch.undo()
        time.tzset()

    assert paused[field] == "2026-10-15T11:00:00Z"


def test_the_hold_time_is_written_in_utc_whatever_its_offset(store: SqliteStore) -> None:
    store.put_hold(
        ALPHA,
        Hold(
            ticket=ALPHA_11,
            reason=HoldReason.ORPHAN,
            held_at=datetime(2026, 10, 15, 13, 0, tzinfo=timezone(timedelta(hours=2))),
            held_state_entered_at=READY_SINCE,
        ),
    )

    held = project_states(["alpha"], store, lambda project: None)[0]["held_tickets"]

    assert held == [{"ticket": "ALPHA-11", "reason": "orphan", "held_at": "2026-10-15T11:00:00Z"}]


def test_a_manual_pause_without_a_note_shows_a_null_reason(store: SqliteStore) -> None:
    store.set_pause(ALPHA, Pause(cause=PauseCause.MANUAL, since=SINCE))

    assert project_states(["alpha"], store, lambda project: None)[0]["paused"] == {
        "cause": "manual",
        "since": "2026-10-15T11:00:00Z",
        "until": None,
        "reason": None,
    }


def test_a_degraded_project_shows_its_reason_and_the_others_do_not(store: SqliteStore) -> None:
    states = project_states(
        ["alpha", "beta"],
        store,
        lambda project: "tracker_unreachable" if project == "alpha" else None,
    )

    assert states == [
        quiet_project("alpha", degraded={"reason": "tracker_unreachable"}),
        quiet_project("beta"),
    ]


def test_the_kill_switch_shows_on_every_project(store: SqliteStore) -> None:
    store.set_kill_switch(True)

    assert project_states(["alpha", "beta"], store, lambda project: None) == [
        quiet_project("alpha", kill_switch=True),
        quiet_project("beta", kill_switch=True),
    ]


@pytest.mark.parametrize("reason", list(HoldReason), ids=lambda reason: reason.value)
def test_a_held_ticket_shows_its_reason(store: SqliteStore, reason: HoldReason) -> None:
    store.put_hold(
        ALPHA,
        Hold(ticket=ALPHA_11, reason=reason, held_at=SINCE, held_state_entered_at=READY_SINCE),
    )

    assert project_states(["alpha"], store, lambda project: None) == [
        quiet_project(
            "alpha",
            held_tickets=[
                {"ticket": "ALPHA-11", "reason": reason.value, "held_at": "2026-10-15T11:00:00Z"}
            ],
        )
    ]


def test_the_holds_of_another_project_are_not_listed(store: SqliteStore) -> None:
    store.put_hold(
        BETA,
        Hold(
            ticket=TicketKey("BETA-1"),
            reason=HoldReason.ORPHAN,
            held_at=SINCE,
            held_state_entered_at=READY_SINCE,
        ),
    )

    assert project_states(["alpha"], store, lambda project: None) == [quiet_project("alpha")]


ACTIVE = [
    AttemptState.REQUESTED,
    AttemptState.PREPARING,
    AttemptState.STARTING,
    AttemptState.RUNNING,
    AttemptState.COLLECTING,
]


@pytest.mark.parametrize("state", ACTIVE, ids=lambda state: state.value)
def test_an_attempt_that_has_not_ended_is_listed_as_active(
    store: SqliteStore, state: AttemptState
) -> None:
    store.save_attempt(ALPHA, record(1, state=state, situation=Situation.RESUME_TICKET))

    assert project_states(["alpha"], store, lambda project: None) == [
        quiet_project(
            "alpha",
            active_attempts=[
                {
                    "attempt": "ALPHA-10-a1",
                    "ticket": "ALPHA-10",
                    "milestone": "M1",
                    "situation": "resume_ticket",
                    "state": state.value,
                }
            ],
        )
    ]


@pytest.mark.parametrize(
    "state", [state for state in AttemptState if state not in ACTIVE], ids=lambda s: s.value
)
def test_a_terminal_attempt_is_not_listed_as_active(
    store: SqliteStore, state: AttemptState
) -> None:
    store.save_attempt(ALPHA, record(1, state=state))

    assert project_states(["alpha"], store, lambda project: None) == [quiet_project("alpha")]


def test_the_publication_of_a_milestone_is_active_with_no_ticket(store: SqliteStore) -> None:
    store.save_attempt(ALPHA, publishing())

    assert project_states(["alpha"], store, lambda project: None)[0]["active_attempts"] == [
        {
            "attempt": "alpha-m1-publish-a1",
            "ticket": None,
            "milestone": "M1",
            "situation": "publish_milestone",
            "state": "running",
        }
    ]


def test_holds_and_active_attempts_keep_their_order_and_the_terminal_attempt_is_left_out(
    store: SqliteStore,
) -> None:
    for ticket in (ALPHA_11, ALPHA_10):
        store.put_hold(
            ALPHA,
            Hold(
                ticket=ticket,
                reason=HoldReason.ORPHAN,
                held_at=SINCE,
                held_state_entered_at=READY_SINCE,
            ),
        )
    store.save_attempt(ALPHA, record(1, state=AttemptState.TIMED_OUT))
    store.save_attempt(ALPHA, record(2, state=AttemptState.RUNNING))
    store.save_attempt(
        ALPHA,
        record(
            1,
            session=SessionId("ALPHA-11"),
            state=AttemptState.STARTING,
            ticket=ALPHA_11,
            milestone=M2,
        ),
    )

    state = project_states(["alpha"], store, lambda project: None)[0]

    assert (
        [hold["ticket"] for hold in state["held_tickets"]],
        [attempt["attempt"] for attempt in state["active_attempts"]],
    ) == (["ALPHA-11", "ALPHA-10"], ["ALPHA-10-a2", "ALPHA-11-a1"])


def test_every_name_given_is_listed_in_its_order(store: SqliteStore) -> None:
    assert [p["project"] for p in project_states(["beta", "alpha"], store, lambda p: None)] == [
        "beta",
        "alpha",
    ]


# --- through the daemon


@dataclass
class GatedTracker(FakeTracker):
    """A tracker whose milestones are not answered until `open` is set."""

    open: asyncio.Event = field(default_factory=asyncio.Event)

    async def milestones(self, project_key: str) -> list[TrackedMilestone]:
        await self.open.wait()
        return list(await super().milestones(project_key))


@dataclass
class DownTracker(FakeTracker):
    """A tracker that does not answer once `down`."""

    down: bool = False

    async def milestones(self, project_key: str) -> list[TrackedMilestone]:
        if self.down:
            raise PeerUnavailable("jira", "timeout")
        return list(await super().milestones(project_key))


BETA_TOML = """
[projects.beta]
tracker_key = "BETA"
repositories = ["beta"]
enabled = false

[projects.beta.runner.profiles.work]
image = "agent-runner"

[projects.beta.runner.situations]
start_ticket = "work"
resume_ticket = "work"
address_review = "work"
publish_milestone = "work"
"""


async def get_projects(tmp_path: Path) -> tuple[int, Any]:
    async with (
        aiohttp.ClientSession(
            connector=aiohttp.UnixConnector(path=str(tmp_path / "api.sock"))
        ) as client,
        client.get("http://localhost/v1/projects") as response,
    ):
        return response.status, await response.json()


def checked(body: Any) -> Any:
    assert response_errors("get", "/v1/projects", 200, body) == []
    return body


async def test_a_project_not_reconciled_yet_is_listed_with_no_phase(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = GatedTracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    try:
        await until(lambda: "READY=1" in rig.service.calls)
        status, body = await get_projects(tmp_path)
    finally:
        tracker.open.set()
        await rig.stop()

    assert (status, checked(body)) == (200, {"projects": [quiet_project("alpha")]})


async def test_a_disabled_project_is_listed_with_no_phase(
    tmp_path: Path, minimal_toml: str
) -> None:
    """A disabled project is listed, not hidden."""
    rig = a_rig(tmp_path, minimal_toml, extra=BETA_TOML)
    rig.run()
    try:
        await until(lambda: rig.decided(ALPHA) == 1)
        status, body = await get_projects(tmp_path)
    finally:
        await rig.stop()

    assert (status, checked(body)) == (
        200,
        {
            "projects": [
                quiet_project("alpha"),
                quiet_project("beta"),
            ]
        },
    )


async def test_a_project_down_is_listed_as_degraded_with_its_reason(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = DownTracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, extra="[health]\ndegraded_after = 1\n")
    rig.run()
    try:
        await until(lambda: rig.decided(ALPHA) == 1)
        tracker.down = True
        rig.clock.advance(timedelta(minutes=3))
        status, body = 0, None

        async def degraded() -> bool:
            nonlocal status, body
            status, body = await get_projects(tmp_path)
            return body["projects"][0]["degraded"] is not None

        async with asyncio.timeout(3):
            while not await degraded():
                await asyncio.sleep(0.001)
    finally:
        await rig.stop()

    assert (status, checked(body)) == (
        200,
        {
            "projects": [
                quiet_project(
                    "alpha",
                    degraded={"reason": "tracker_unreachable"},
                )
            ]
        },
    )


def worked_tracker() -> FakeTracker:
    tracker = FakeTracker()
    tracker.add_issue(ALPHA_10, "In Progress", READY_SINCE)
    tracker.add_issue(ALPHA_11, "Ready", READY_SINCE)
    tracker.milestones_of = {
        "ALPHA": [
            TrackedMilestone(
                key=M1,
                issue=TicketKey("ALPHA-900"),
                tickets=(
                    a_ticket("ALPHA-10", WorkflowState.BEING_WORKED, "In Progress"),
                    a_ticket("ALPHA-11", WorkflowState.READY_TO_PICK, "Ready"),
                ),
            )
        ]
    }
    return tracker


def seed(rig: Rig) -> None:
    with rig.store() as store:
        store.set_pause(
            ALPHA,
            Pause(cause=PauseCause.USAGE_LIMIT, since=SINCE, until=RESET, reason="limit reached"),
        )
        store.put_hold(
            ALPHA,
            Hold(
                ticket=ALPHA_11,
                reason=HoldReason.BUDGET_EXHAUSTED,
                held_at=SINCE,
                held_state_entered_at=READY_SINCE,
            ),
        )
        first = replace(record(1, state=AttemptState.TIMED_OUT), request_state_entered_at=NOW)
        store.save_attempt(ALPHA, first)
        store.save_attempt(
            ALPHA,
            replace(
                record(2, state=AttemptState.RUNNING),
                request_state_entered_at=NOW,
                moved_state_entered_at=READY_SINCE,
            ),
        )


@pytest.mark.scenario("M3-S35")
async def test_the_state_of_every_project_shows_what_holds_it_back(
    tmp_path: Path, minimal_toml: str
) -> None:
    """The state of every project shows what holds it back."""
    engine = HeldEngine()
    engine.leave(
        Container(
            session=SessionId(str(SESSION)),
            attempt=Attempt(2),
            project=ALPHA,
            situation=Situation.START_TICKET,
            role=ContainerRole.RUNNER,
        )
    )
    rig = a_rig(tmp_path, minimal_toml, tracker=worked_tracker(), engine=engine)
    seed(rig)
    rig.run()
    try:
        await until(lambda: rig.decided(ALPHA) == 1)
        status, body = await get_projects(tmp_path)
    finally:
        engine.release.set()
        await rig.stop()

    assert (status, checked(body)) == (
        200,
        {
            "projects": [
                quiet_project(
                    "alpha",
                    paused={
                        "cause": "usage_limit",
                        "since": "2026-10-15T11:00:00Z",
                        "until": "2026-10-15T17:10:00Z",
                        "reason": "limit reached",
                    },
                    milestones=[{"milestone": "M1", "phase": "implementing"}],
                    held_tickets=[
                        {
                            "ticket": "ALPHA-11",
                            "reason": "budget_exhausted",
                            "held_at": "2026-10-15T11:00:00Z",
                        }
                    ],
                    active_attempts=[
                        {
                            "attempt": "ALPHA-10-a2",
                            "ticket": "ALPHA-10",
                            "milestone": "M1",
                            "situation": "start_ticket",
                            "state": "running",
                        }
                    ],
                )
            ]
        },
    )
