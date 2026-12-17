"""Reconcile now or plan one without acting, through the API: the request is accepted at once
and its result read afterwards."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from yarl import URL

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.api.reconciles import RequestFailure, RequestStatus
from orchestrator.core.model.snapshot import PullRequest
from orchestrator.core.model.tracker_actions import Moved, Refused
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.daemon import daemon as daemon_module
from orchestrator.daemon.daemon import Wait
from support.daemon import HeldEngine, Rig, a_rig, until, with_degraded_after, with_max_duration
from support.fakes import FakeCodeHost, FakeTracker
from support.fakes.tracker import workflow
from support.maintenance_api import response_errors
from support.reconcile_once import (
    ALPHA,
    READY_SINCE,
    a_ticket,
    config_file,
    with_ready_ticket,
)


def a_beta(*, enabled: bool) -> str:
    """The tables of a second project, merged into the minimal configuration."""
    return f"""
[projects.beta]
tracker_key = "BETA"
repositories = ["beta"]
enabled = {str(enabled).lower()}

[projects.beta.runner.profiles.work]
image = "agent-runner"

[projects.beta.runner.situations]
start_ticket = "work"
resume_ticket = "work"
address_review = "work"
publish_milestone = "work"
"""


UNKNOWN_ID = "6f1c1c1e-2d0b-4a52-9b76-3d6e9a1f2b10"
NOTHING_DECIDED = {"id": "d-2", "dry_run": False, "milestones": [], "actions": []}


@dataclass
class HeldTracker(FakeTracker):
    """Each observation fails while `down` or when `crash` is set, else waits for `gate` when
    there is one (only for the project `gated_key` when it is set), and records how many were
    in progress at once."""

    gate: asyncio.Event | None = None
    gated_key: str | None = None
    down: bool = False
    crash: Exception | None = None
    move_gate: asyncio.Event | None = None
    move_entered: asyncio.Event = field(default_factory=asyncio.Event)
    observations: int = 0
    active: int = 0
    most_active: int = 0

    async def milestones(self, project_key: str) -> Sequence[TrackedMilestone]:
        self.observations += 1
        self.active += 1
        self.most_active = max(self.most_active, self.active)
        try:
            if self.crash is not None:
                raise self.crash
            if self.down:
                raise PeerUnavailable("jira", "timeout")
            if self.gate is not None and self.gated_key in (None, project_key):
                await self.gate.wait()
            return await super().milestones(project_key)
        finally:
            self.active -= 1

    async def move(self, ticket: TicketKey, transition: TransitionKey) -> Moved | Refused:
        self.move_entered.set()
        if self.move_gate is not None:
            await self.move_gate.wait()
        return await super().move(ticket, transition)


@dataclass
class SilentCodeHost(FakeCodeHost):
    async def pull_request(self, repository: str, branch: str) -> PullRequest:
        raise PeerUnavailable("github", "network error")


def only_when_woken(waits: list[timedelta]) -> Wait:
    """A loop that turns again only when something wakes it."""

    async def wait(timeout: timedelta, wake: asyncio.Event) -> None:
        waits.append(timeout)
        async with asyncio.timeout(3):
            await wake.wait()

    return wait


@asynccontextmanager
async def serving(rig: Rig, decisions: int = 1) -> AsyncIterator[Rig]:
    rig.run()
    try:
        await until(lambda: rig.decided(ALPHA) == decisions)
        yield rig
    finally:
        await rig.stop()


async def call(rig: Rig, method: str, path: str, **kwargs: Any) -> tuple[int, Any, dict[str, str]]:
    socket = rig.state.parent / "api.sock"
    async with (
        aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(socket))) as client,
        client.request(method, URL(f"http://localhost{path}", encoded=True), **kwargs) as response,
    ):
        return response.status, await response.json(), dict(response.headers)


async def reconcile(rig: Rig, project: str = "alpha", *, dry_run: bool = False) -> tuple[Any, str]:
    """The body and the address of an accepted request."""
    query = "?dry_run=true" if dry_run else ""
    status, body, headers = await call(
        rig, "POST", f"/v1/reconcile{query}", json={"project": project}
    )
    assert status == 202
    assert response_errors("post", "/v1/reconcile", 202, body, headers=headers) == []
    return body, headers["Location"]


async def result(rig: Rig, address: str) -> tuple[int, Any]:
    status, body, _ = await call(rig, "GET", address)
    assert response_errors("get", "/v1/reconciles/{id}", status, body) == []
    return status, body


async def ended(rig: Rig, address: str) -> Any:
    """The result at `address` once its request is no longer queued or running."""
    body: Any = None

    async def done() -> bool:
        nonlocal body
        _, body = await result(rig, address)
        return bool(body["status"] not in ("queued", "running"))

    await settle(done)
    return body


def request_of(rig: Rig, request_id: str) -> Any:
    """A request as the daemon holds it: read in memory, since the API is closed by then."""
    return rig.daemon._requests.get(request_id)


def queued_requests(rig: Rig) -> list[Any]:
    """The requests waiting to start: the API lists none, so the daemon's store is read."""
    return rig.daemon._requests.queued()


async def settle(condition: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(3):
        while not await condition():
            await asyncio.sleep(0.001)


@pytest.mark.scenario("M3-S11")
async def test_a_reconcile_can_be_triggered_now(tmp_path: Path, minimal_toml: str) -> None:
    """A reconcile can be triggered now."""
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        rig.clock.advance(timedelta(minutes=1))
        accepted, address = await reconcile(rig)
        final = await ended(rig, address)
        decided = rig.decided(ALPHA)

    assert accepted == {"id": address.removeprefix("/v1/reconciles/"), "status": "queued"}
    assert decided == 2
    assert final == {
        "id": accepted["id"],
        "project": "alpha",
        "dry_run": False,
        "status": "succeeded",
        "decision": NOTHING_DECIDED,
    }


@pytest.mark.scenario("M3-S12")
async def test_a_dry_run_shows_the_plan_without_acting(tmp_path: Path, minimal_toml: str) -> None:
    """A dry run shows the plan without acting."""
    tracker = HeldTracker()
    async with serving(a_rig(tmp_path, minimal_toml, tracker=tracker)) as rig:
        with_ready_ticket(tracker)
        _, address = await reconcile(rig, dry_run=True)
        final = await ended(rig, address)
        [_, entry] = rig.journal()

    assert final == {
        "id": final["id"],
        "project": "alpha",
        "dry_run": True,
        "status": "succeeded",
        "decision": {
            "id": "d-2",
            "dry_run": True,
            "milestones": [{"milestone": "M1", "phase": "implementing"}],
            "actions": [
                {"rule": "ticket.start", "reason": "ALPHA-10 is the first eligible ticket of M1"},
                {"rule": "milestone.started", "reason": "first session of M1"},
            ],
        },
    }
    assert (entry.id, entry.dry_run) == ("d-2", True)
    assert (rig.engine.started, tracker.written) == ([], [])


async def test_a_dry_run_while_the_kill_switch_is_on_shows_no_start_and_journals_a_dry_run(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = HeldTracker()
    async with serving(a_rig(tmp_path, minimal_toml, tracker=tracker)) as rig:
        with_ready_ticket(tracker)
        with rig.store() as store:
            store.set_kill_switch(True)
        _, address = await reconcile(rig, dry_run=True)
        final = await ended(rig, address)
        [_, entry] = rig.journal()

    assert final["decision"] == {
        "id": "d-2",
        "dry_run": True,
        "milestones": [{"milestone": "M1", "phase": "implementing"}],
        "actions": [],
    }
    assert (entry.dry_run, rig.engine.started) == (True, [])


@pytest.mark.scenario("M3-S43")
@pytest.mark.parametrize(
    ("project", "status", "error", "message"),
    [
        pytest.param("gamma", 404, "not_found", "no project gamma", id="unknown project"),
        pytest.param("beta", 409, "conflict", "project beta is disabled", id="disabled project"),
    ],
)
async def test_a_reconcile_is_refused_for_a_project_that_cannot_be_reconciled(
    tmp_path: Path, minimal_toml: str, project: str, status: int, error: str, message: str
) -> None:
    """A reconcile is refused for a project that cannot be reconciled."""
    async with serving(a_rig(tmp_path, minimal_toml, extra=a_beta(enabled=False))) as rig:
        answered, body, _ = await call(rig, "POST", "/v1/reconcile", json={"project": project})
        valid = response_errors("post", "/v1/reconcile", answered, body)
        waiting = queued_requests(rig)

    assert (answered, body, valid, waiting) == (
        status,
        {"error": error, "message": message, "details": {}},
        [],
        [],
    )


@pytest.mark.parametrize(
    ("path", "body", "error"),
    [
        pytest.param("/v1/reconcile", {}, "invalid_body", id="no project"),
        pytest.param("/v1/reconcile", {"project": "alpha", "x": 1}, "invalid_body", id="extra"),
        pytest.param(
            "/v1/reconcile?dry_run=maybe", {"project": "alpha"}, "invalid_parameter", id="dry_run"
        ),
        pytest.param("/v1/reconcile", None, "invalid_body", id="no body"),
    ],
)
async def test_a_malformed_reconcile_request_is_refused(
    tmp_path: Path, minimal_toml: str, path: str, body: Any, error: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        kwargs = {} if body is None else {"json": body}
        status, answer, _ = await call(rig, "POST", path, **kwargs)

    assert (status, answer) == (
        400,
        {"error": error, "message": "Request is invalid", "details": {}},
    )


@pytest.mark.scenario("M3-S39")
async def test_a_request_that_is_not_known_is_refused(tmp_path: Path, minimal_toml: str) -> None:
    """A request that is not known is refused."""
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body, _ = await call(rig, "GET", f"/v1/reconciles/{UNKNOWN_ID}")
        valid = response_errors("get", "/v1/reconciles/{id}", status, body)

    assert (status, body, valid) == (
        404,
        {"error": "not_found", "message": f"no reconcile request {UNKNOWN_ID}", "details": {}},
        [],
    )


async def test_a_malformed_request_id_is_refused(tmp_path: Path, minimal_toml: str) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, body, _ = await call(rig, "GET", "/v1/reconciles/nope")

    assert (status, body) == (
        400,
        {"error": "invalid_parameter", "message": "Request is invalid", "details": {}},
    )


async def test_the_post_is_answered_while_a_reconcile_of_the_project_is_held_open(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = HeldTracker(gate=asyncio.Event())
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    try:
        await until(lambda: tracker.active == 1)
        accepted, address = await reconcile(rig)
        status, waiting = await result(rig, address)
    finally:
        assert tracker.gate is not None
        tracker.gate.set()
        await rig.stop()

    assert (status, waiting) == (
        200,
        {"id": accepted["id"], "project": "alpha", "dry_run": False, "status": "queued"},
    )


@pytest.mark.scenario("M3-S36")
async def test_a_reconcile_requested_while_one_is_running_waits_for_it(
    tmp_path: Path, minimal_toml: str
) -> None:
    """A reconcile requested while one is running waits for it."""
    gate = asyncio.Event()
    tracker = HeldTracker(gate=gate)
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    try:
        await until(lambda: tracker.active == 1)
        accepted, address = await reconcile(rig)
        queued = await result(rig, address)
        gate.set()
        final = await ended(rig, address)
        most_active = tracker.most_active
        observations = tracker.observations
    finally:
        gate.set()
        await rig.stop()

    assert accepted == {"id": accepted["id"], "status": "queued"}
    assert queued == (
        200,
        {"id": accepted["id"], "project": "alpha", "dry_run": False, "status": "queued"},
    )
    assert (most_active, observations) == (1, 2)
    assert final == {
        "id": accepted["id"],
        "project": "alpha",
        "dry_run": False,
        "status": "succeeded",
        "decision": NOTHING_DECIDED,
    }


@pytest.mark.scenario("M3-S37")
async def test_a_request_already_waiting_is_not_queued_twice(
    tmp_path: Path, minimal_toml: str
) -> None:
    """A request already waiting is not queued twice."""
    gate = asyncio.Event()
    tracker = HeldTracker(gate=gate)
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    try:
        await until(lambda: tracker.active == 1)
        first, address = await reconcile(rig)
        second, same = await reconcile(rig)
        gate.set()
        final = await ended(rig, address)
        await until(lambda: rig.decided() == 2)
        observations = tracker.observations
        journal = [entry.id for entry in rig.journal()]
    finally:
        gate.set()
        await rig.stop()

    assert (second, same) == (first, address)
    assert (observations, journal) == (2, ["d-1", "d-2"])
    assert final == {
        "id": first["id"],
        "project": "alpha",
        "dry_run": False,
        "status": "succeeded",
        "decision": NOTHING_DECIDED,
    }


async def test_a_request_wakes_the_loop(tmp_path: Path, minimal_toml: str) -> None:
    rig = a_rig(tmp_path, minimal_toml, wait=only_when_woken)
    async with serving(rig) as rig:
        _, address = await reconcile(rig)
        final = await ended(rig, address)

    assert final["status"] == "succeeded"


PEER_DOWN = "observation of alpha failed: jira did not answer: timeout"


async def degraded(rig: Rig) -> Any:
    status, body, _ = await call(rig, "GET", "/v1/projects")
    assert status == 200
    return body["projects"][0]["degraded"]


@pytest.mark.scenario("M3-S38")
@pytest.mark.parametrize(
    ("cause", "dry_run", "error", "message", "after_two"),
    [
        pytest.param(
            "down",
            False,
            "peer_unavailable",
            PEER_DOWN,
            {"reason": "tracker_unreachable"},
            id="tracker down, reconcile",
        ),
        pytest.param("down", True, "peer_unavailable", PEER_DOWN, None, id="tracker down, dry run"),
        pytest.param(
            "outlasts",
            False,
            "reconcile_abandoned",
            "abandoned while observing",
            {"reason": "reconcile_abandoned"},
            id="outlasts its maximum duration, reconcile",
        ),
        pytest.param(
            "outlasts",
            True,
            "reconcile_abandoned",
            "abandoned while observing",
            None,
            id="outlasts its maximum duration, dry run",
        ),
    ],
)
async def test_a_reconcile_that_fails_says_so_in_its_result(
    tmp_path: Path,
    minimal_toml: str,
    advance_deadline: Callable[[], None],
    cause: str,
    dry_run: bool,
    error: str,
    message: str,
    after_two: Any,
) -> None:
    """A reconcile that fails says so in its result.

    Two requests of each kind are made with `degraded_after = 2`: the threshold is crossed by the
    second failure of a real reconcile and never by a dry run."""
    tracker = HeldTracker()
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        configure=lambda config: with_max_duration(timedelta(seconds=50))(
            with_degraded_after(2)(config)
        ),
    )
    async with serving(rig):
        tracker.down = cause == "down"
        tracker.gate = asyncio.Event() if cause == "outlasts" else None
        finals = []
        overlays = []
        for _ in range(2):
            _, address = await reconcile(rig, dry_run=dry_run)
            if cause == "outlasts":
                await until(lambda: tracker.active == 1)
                advance_deadline()
            finals.append(await ended(rig, address))
            overlays.append(await degraded(rig))

    assert finals == [
        {
            "id": final["id"],
            "project": "alpha",
            "dry_run": dry_run,
            "status": "failed",
            "error": {"error": error, "message": message, "details": {}},
        }
        for final in finals
    ]
    assert overlays == [None, after_two]
    assert rig.decided() == 1


async def test_a_reconcile_that_overruns_while_acting_is_a_failed_request(
    tmp_path: Path, minimal_toml: str, advance_deadline: Callable[[], None]
) -> None:
    tracker = HeldTracker()
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        engine=HeldEngine(),
        configure=with_max_duration(timedelta(seconds=50)),
    )
    async with serving(rig):
        with_ready_ticket(tracker)
        tracker.move_gate = asyncio.Event()
        _, address = await reconcile(rig)
        await until(tracker.move_entered.is_set)
        advance_deadline()
        tracker.move_gate.set()
        final = await ended(rig, address)

    assert final == {
        "id": final["id"],
        "project": "alpha",
        "dry_run": False,
        "status": "failed",
        "error": {
            "error": "reconcile_abandoned",
            "message": "abandoned while acting",
            "details": {},
        },
    }


async def test_a_reconcile_whose_code_host_does_not_answer_is_a_failed_request(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = HeldTracker()
    tracker.add_issue(TicketKey("ALPHA-10"), "In Review", READY_SINCE)
    tracker.milestones_of = {
        "ALPHA": [
            TrackedMilestone(
                key=Milestone("M3"),
                issue=TicketKey("ALPHA-903"),
                tickets=(a_ticket("ALPHA-10", WorkflowState.AWAITING_REVIEW, "In Review"),),
            )
        ]
    }
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, code_host=SilentCodeHost())
    async with serving(rig):
        _, address = await reconcile(rig)
        final = await ended(rig, address)

    assert final == {
        "id": final["id"],
        "project": "alpha",
        "dry_run": False,
        "status": "failed",
        "error": {
            "error": "peer_unavailable",
            "message": "the code host did not answer",
            "details": {},
        },
    }


async def test_a_reconcile_whose_tracker_mapping_is_refused_is_a_failed_request(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = HeldTracker()
    tracker.projects["ALPHA"] = workflow(
        statuses=("Backlog", "In Progress", "Blocked", "In Review", "Done")
    )
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker)
    rig.run()
    try:
        await until((rig.state.parent / "api.sock").exists)
        _, address = await reconcile(rig)
        final = await ended(rig, address)
    finally:
        await rig.stop()

    assert final["error"] == {
        "error": "peer_unavailable",
        "message": (
            'tracker.states.ready_to_pick: unknown reference: "Ready" does not exist in "ALPHA"; '
            'tracker.states.changes_to_address: unknown reference: "Changes Requested" does not '
            'exist in "ALPHA"'
        ),
        "details": {},
    }
    assert (final["status"], rig.decided()) == ("failed", 0)


async def test_only_a_real_reconcile_that_succeeds_lifts_the_degradation(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = HeldTracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, configure=with_degraded_after(1))
    async with serving(rig):
        tracker.down = True
        _, address = await reconcile(rig)
        await ended(rig, address)
        degraded_by_failure = await degraded(rig)
        tracker.down = False
        _, address = await reconcile(rig, dry_run=True)
        planned = await ended(rig, address)
        degraded_after_dry_run = await degraded(rig)
        _, address = await reconcile(rig)
        done = await ended(rig, address)
        degraded_after_real = await degraded(rig)

    assert (planned["status"], done["status"]) == ("succeeded", "succeeded")
    assert [degraded_by_failure, degraded_after_dry_run, degraded_after_real] == [
        {"reason": "tracker_unreachable"},
        {"reason": "tracker_unreachable"},
        None,
    ]


@pytest.mark.scenario("M3-S44")
async def test_a_dry_run_does_not_lift_a_degradation(tmp_path: Path, minimal_toml: str) -> None:
    """A dry run does not lift a degradation.

    The failed reconciles in a row are unchanged: a count that was reset would also lift the
    degradation, so a project still shown degraded kept its count."""
    tracker = HeldTracker()
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, configure=with_degraded_after(2))
    async with serving(rig):
        tracker.down = True
        for _ in range(2):
            _, address = await reconcile(rig)
            await ended(rig, address)
        degraded_before = await degraded(rig)
        tracker.down = False
        _, address = await reconcile(rig, dry_run=True)
        planned = await ended(rig, address)
        degraded_after = await degraded(rig)

    assert planned == {
        "id": planned["id"],
        "project": "alpha",
        "dry_run": True,
        "status": "succeeded",
        "decision": {"id": "d-2", "dry_run": True, "milestones": [], "actions": []},
    }
    assert [degraded_before, degraded_after] == [
        {"reason": "tracker_unreachable"},
        {"reason": "tracker_unreachable"},
    ]


@pytest.mark.scenario("M3-S45")
async def test_a_dry_run_does_not_move_the_next_scheduled_reconcile(
    tmp_path: Path, minimal_toml: str
) -> None:
    """A dry run does not move the next scheduled reconcile."""
    rig = a_rig(tmp_path, minimal_toml, watchdog_interval=timedelta(hours=1))
    async with serving(rig) as rig:
        rig.clock.advance(timedelta(minutes=1))
        _, address = await reconcile(rig, dry_run=True)
        await ended(rig, address)
        # The reconcile has released its project by the time its result is read: the next
        # turn of the loop sleeps until the next scheduled one.
        turns = len(rig.waits)
        await until(lambda: len(rig.waits) > turns)
        next_sleep = rig.waits[turns]

    assert next_sleep == timedelta(minutes=2)


async def test_a_request_being_served_is_running_and_a_new_one_waits_apart(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = HeldTracker()
    async with serving(a_rig(tmp_path, minimal_toml, tracker=tracker)) as rig:
        gate = tracker.gate = asyncio.Event()
        first, address = await reconcile(rig)
        await until(lambda: tracker.active == 1)
        running = await result(rig, address)
        second, other = await reconcile(rig)
        gate.set()
        await ended(rig, other)

    assert running == (
        200,
        {"id": first["id"], "project": "alpha", "dry_run": False, "status": "running"},
    )
    assert second == {"id": second["id"], "status": "queued"}
    assert second["id"] != first["id"]


async def test_a_request_queued_for_a_project_disabled_meanwhile_stays_queued(
    tmp_path: Path, minimal_toml: str
) -> None:
    gate = asyncio.Event()
    tracker = HeldTracker(gate=gate, gated_key="ALPHA")
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, extra=a_beta(enabled=True))
    rig.run()
    try:
        await until(lambda: tracker.active >= 1)
        accepted, address = await reconcile(rig)
        config_file(
            tmp_path,
            minimal_toml,
            "[projects.alpha]\nenabled = false\n" + a_beta(enabled=True),
            at=rig.config_path,
            socket=tmp_path / "api.sock",
        )
        rig.daemon.reload()
        gate.set()
        await until(lambda: not rig.daemon.config.projects["alpha"].enabled)
        turns = len(rig.waits)
        # Each wait is one loop turn: several turns after the disable leave the loop time to
        # pick the queued request, were it going to, before its status is read.
        extra_turns = 3
        await until(lambda: len(rig.waits) > turns + extra_turns)
        queued = await result(rig, address)
    finally:
        gate.set()
        await rig.stop()

    assert queued == (
        200,
        {"id": accepted["id"], "project": "alpha", "dry_run": False, "status": "queued"},
    )


async def test_a_project_held_by_a_reconcile_does_not_hold_back_the_request_of_another(
    tmp_path: Path, minimal_toml: str
) -> None:
    gate = asyncio.Event()
    tracker = HeldTracker(gate=gate, gated_key="ALPHA")
    rig = a_rig(tmp_path, minimal_toml, tracker=tracker, extra=a_beta(enabled=True))
    rig.run()
    try:
        await until(lambda: tracker.active >= 1)
        _, address = await reconcile(rig, "beta")
        final = await ended(rig, address)
        held = tracker.active
    finally:
        gate.set()
        await rig.stop()

    assert (final["project"], final["status"], held) == ("beta", "succeeded", 1)


async def test_the_requests_of_a_project_run_one_after_the_other_oldest_first(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = HeldTracker()
    async with serving(a_rig(tmp_path, minimal_toml, tracker=tracker)) as rig:
        gate = tracker.gate = asyncio.Event()
        _, running = await reconcile(rig)
        await until(lambda: tracker.active == 1)
        _, real = await reconcile(rig)
        _, dry = await reconcile(rig, dry_run=True)
        gate.set()
        done_real = await ended(rig, real)
        done_dry = await ended(rig, dry)
        await ended(rig, running)

    assert (done_real["decision"]["id"], done_dry["decision"]["id"]) == ("d-3", "d-4")
    assert (done_real["decision"]["dry_run"], done_dry["decision"]["dry_run"]) == (False, True)


async def test_the_oldest_finished_requests_are_forgotten_past_the_bound_of_the_daemon(
    tmp_path: Path, minimal_toml: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daemon_module, "REQUESTS_KEPT", 2)
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        addresses = []
        for _ in range(3):
            _, address = await reconcile(rig, dry_run=True)
            await ended(rig, address)
            addresses.append(address)
        statuses = [(await call(rig, "GET", address))[0] for address in addresses]

    assert statuses == [404, 200, 200]


async def test_a_dry_run_that_is_explicitly_false_is_a_real_reconcile(
    tmp_path: Path, minimal_toml: str
) -> None:
    async with serving(a_rig(tmp_path, minimal_toml)) as rig:
        status, accepted, headers = await call(
            rig, "POST", "/v1/reconcile?dry_run=false", json={"project": "alpha"}
        )
        final = await ended(rig, headers["Location"])

    assert (status, final) == (
        202,
        {
            "id": accepted["id"],
            "project": "alpha",
            "dry_run": False,
            "status": "succeeded",
            "decision": NOTHING_DECIDED,
        },
    )


async def test_a_reconcile_that_raises_unexpectedly_is_a_failed_request(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = HeldTracker()
    async with serving(a_rig(tmp_path, minimal_toml, tracker=tracker)) as rig:
        tracker.crash = RuntimeError("unexpected state")
        _, address = await reconcile(rig)
        final = await ended(rig, address)

    assert final == {
        "id": final["id"],
        "project": "alpha",
        "dry_run": False,
        "status": "failed",
        "error": {
            "error": "peer_unavailable",
            "message": "RuntimeError: unexpected state",
            "details": {},
        },
    }


async def test_the_error_message_of_a_failed_request_is_redacted(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = HeldTracker()
    rig = a_rig(
        tmp_path,
        minimal_toml,
        tracker=tracker,
        extra='[logs]\nredact_patterns = ["secret-[0-9]+"]\n',
    )
    async with serving(rig):
        tracker.crash = RuntimeError("rejected the token secret-42")
        _, address = await reconcile(rig)
        final = await ended(rig, address)

    assert final["error"] == {
        "error": "peer_unavailable",
        "message": "RuntimeError: rejected the token [redacted]",
        "details": {},
    }


async def test_a_request_running_when_the_daemon_stops_fails_with_the_daemon_stopped(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = HeldTracker()
    async with serving(a_rig(tmp_path, minimal_toml, tracker=tracker)) as rig:
        tracker.gate = asyncio.Event()
        accepted, _ = await reconcile(rig)
        await until(lambda: tracker.active == 1)

    request = request_of(rig, accepted["id"])
    assert (request.status, request.failure) == (
        RequestStatus.FAILED,
        RequestFailure("peer_unavailable", "the daemon stopped"),
    )
