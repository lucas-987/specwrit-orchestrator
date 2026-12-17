import itertools
from datetime import UTC, datetime

import pytest

from orchestrator.api.reconciles import (
    ReconcileRequest,
    RequestFailure,
    RequestStatus,
    RequestStore,
    request_view,
)
from orchestrator.core.model.decision import Decision
from orchestrator.core.model.values import ProjectId
from orchestrator.core.ports.store import DecisionEntry

T0 = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)


def a_store(limit: int = 10) -> RequestStore:
    numbers = itertools.count(1)
    return RequestStore(limit, lambda: f"r-{next(numbers)}")


def an_entry() -> DecisionEntry:
    return DecisionEntry(
        id="d-1",
        project=ProjectId("alpha"),
        at=T0,
        dry_run=False,
        snapshot_digest="digest",
        decision=Decision(actions=(), phases={}),
    )


def test_a_new_request_is_queued_with_its_project_and_kind() -> None:
    request = a_store().submit("alpha", dry_run=True)

    assert request == ReconcileRequest(
        id="r-1", project="alpha", dry_run=True, status=RequestStatus.QUEUED
    )


def test_a_request_is_found_by_its_id_and_an_unknown_one_is_not() -> None:
    requests = a_store()
    request = requests.submit("alpha", dry_run=False)

    assert (requests.get("r-1"), requests.get("r-2")) == (request, None)


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry run"])
def test_a_second_request_of_the_same_kind_for_the_project_is_the_waiting_one(
    dry_run: bool,
) -> None:
    requests = a_store()
    first = requests.submit("alpha", dry_run=dry_run)

    assert requests.submit("alpha", dry_run=dry_run) is first
    assert requests.queued() == [first]


def test_a_request_of_the_other_kind_is_queued_apart() -> None:
    requests = a_store()
    real = requests.submit("alpha", dry_run=False)
    dry = requests.submit("alpha", dry_run=True)

    assert (real.id, dry.id, requests.queued()) == ("r-1", "r-2", [real, dry])


def test_a_request_for_another_project_is_queued_apart() -> None:
    requests = a_store()
    alpha = requests.submit("alpha", dry_run=False)
    beta = requests.submit("beta", dry_run=False)

    assert (alpha.id, beta.id, requests.queued()) == ("r-1", "r-2", [alpha, beta])


@pytest.mark.parametrize("started", [True, False], ids=["running", "ended"])
def test_a_request_that_is_no_longer_waiting_is_not_merged_into(started: bool) -> None:
    requests = a_store()
    first = requests.submit("alpha", dry_run=False)
    requests.start(first)
    if not started:
        requests.fail(first, RequestFailure("peer_unavailable", "down"))

    second = requests.submit("alpha", dry_run=False)

    assert (second.id, requests.queued()) == ("r-2", [second])


def test_a_started_request_is_running_and_leaves_the_queue() -> None:
    requests = a_store()
    request = requests.submit("alpha", dry_run=False)

    requests.start(request)

    assert (request.status, requests.queued()) == (RequestStatus.RUNNING, [])


def test_a_request_that_succeeded_holds_its_decision() -> None:
    requests = a_store()
    request = requests.submit("alpha", dry_run=False)
    requests.start(request)

    requests.succeed(request, an_entry())

    assert (request.status, request.decision, request.failure) == (
        RequestStatus.SUCCEEDED,
        an_entry(),
        None,
    )


def test_a_request_that_failed_holds_its_error() -> None:
    requests = a_store()
    request = requests.submit("alpha", dry_run=False)
    requests.start(request)

    requests.fail(request, RequestFailure("reconcile_abandoned", "cut"))

    assert (request.status, request.decision, request.failure) == (
        RequestStatus.FAILED,
        None,
        RequestFailure("reconcile_abandoned", "cut"),
    )


def test_the_oldest_finished_request_is_dropped_past_the_limit() -> None:
    requests = a_store(limit=2)
    first = requests.submit("a", dry_run=False)
    second = requests.submit("b", dry_run=False)
    for request in (first, second):
        requests.start(request)
        requests.succeed(request, an_entry())

    third = requests.submit("c", dry_run=False)

    assert [requests.get(f"r-{n}") for n in (1, 2, 3)] == [None, second, third]


def test_an_unfinished_request_is_never_dropped() -> None:
    requests = a_store(limit=2)
    waiting = requests.submit("a", dry_run=False)
    running = requests.submit("b", dry_run=False)
    requests.start(running)
    done = requests.submit("c", dry_run=False)
    requests.start(done)
    requests.succeed(done, an_entry())

    fourth = requests.submit("d", dry_run=False)

    assert [requests.get(f"r-{n}") for n in (1, 2, 3, 4)] == [waiting, running, None, fourth]


def test_requests_all_unfinished_are_kept_past_the_limit() -> None:
    requests = a_store(limit=1)

    first = requests.submit("a", dry_run=False)
    second = requests.submit("b", dry_run=False)

    assert [requests.get(f"r-{n}") for n in (1, 2)] == [first, second]


def test_the_default_ids_are_distinct_uuids() -> None:
    requests = RequestStore(10)

    first = requests.submit("a", dry_run=False)
    second = requests.submit("b", dry_run=False)

    assert first.id != second.id
    assert len(first.id) == 36


def test_a_finished_request_is_kept_while_the_store_is_within_its_limit() -> None:
    requests = a_store(limit=3)
    done = requests.submit("a", dry_run=False)
    requests.start(done)
    requests.succeed(done, an_entry())

    second = requests.submit("b", dry_run=False)
    third = requests.submit("c", dry_run=False)

    assert [requests.get(f"r-{n}") for n in (1, 2, 3)] == [done, second, third]


def test_the_view_of_a_failed_request_has_its_error_message_redacted() -> None:
    request = ReconcileRequest(
        id="r-1",
        project="alpha",
        dry_run=True,
        status=RequestStatus.FAILED,
        failure=RequestFailure("peer_unavailable", "bad token sk-1"),
    )

    view = request_view(request, lambda text: text.replace("sk-1", "[hidden]"))

    assert view == {
        "id": "r-1",
        "project": "alpha",
        "dry_run": True,
        "status": "failed",
        "error": {"error": "peer_unavailable", "message": "bad token [hidden]", "details": {}},
    }
