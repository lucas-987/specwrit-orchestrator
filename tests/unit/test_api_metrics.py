import time
from dataclasses import replace
from datetime import timedelta

import pytest

from orchestrator.api.metrics import attempt_view, ticket_view, totals_view
from orchestrator.core.model.attempts import AttemptState, Situation
from orchestrator.core.model.metrics import AttemptMetrics, AttemptWithMetrics, BuildRun
from orchestrator.core.model.output import UsageWindow
from orchestrator.core.model.tracker_actions import StatusEntry
from orchestrator.core.model.values import TicketKey
from orchestrator.core.model.workflow import WorkflowState
from support.measured import measured
from support.records import NOW, publishing


def test_totals_combine_attempts_and_preserve_unknown_figures() -> None:
    attempts = [
        measured(
            1,
            state=AttemptState.DELIVERED,
            metrics=AttemptMetrics(partial=False, input_tokens=120000, cost=1.2, turns=4),
        ),
        measured(
            2,
            state=AttemptState.RUNNING,
            metrics=AttemptMetrics(partial=True, input_tokens=50000, cost=0.5),
        ),
    ]
    assert totals_view(attempts) == {
        "attempts": 2,
        "attempts_by_situation": {
            "start_ticket": 2,
            "resume_ticket": 0,
            "address_review": 0,
            "publish_milestone": 0,
        },
        "outcomes": {"delivered": 1},
        "input_tokens": {"total": 170000, "unreported": 0},
        "output_tokens": {"total": None, "unreported": 2},
        "cache_read_tokens": {"total": None, "unreported": 2},
        "cache_creation_tokens": {"total": None, "unreported": 2},
        "cost": {"total": 1.7, "unreported": 0},
        "turns": {"total": 4, "unreported": 1},
        "wall_time_seconds": {"total": None, "unreported": 2},
        "api_time_seconds": {"total": None, "unreported": 2},
        "build_count": {"total": 0, "unreported": 0},
        "build_time_seconds": {"total": None, "unreported": 0},
    }


def test_totals_keep_unknown_build_counts() -> None:
    attempts = [measured(1, metrics=AttemptMetrics(partial=False, builds=None))]
    assert totals_view(attempts)["build_count"] == {"total": None, "unreported": 1}
    assert totals_view(attempts)["build_time_seconds"] == {"total": None, "unreported": 1}


def test_tokens_and_cost_of_a_ticket_add_up_over_its_attempts() -> None:
    """Tokens and cost of a ticket add up over its attempts."""
    attempts = [
        measured(
            1,
            metrics=AttemptMetrics(
                partial=False, input_tokens=120000, output_tokens=8000, cost=1.20
            ),
        ),
        measured(
            2,
            metrics=AttemptMetrics(
                partial=False, input_tokens=50000, output_tokens=3000, cost=0.50
            ),
        ),
    ]
    result = ticket_view(TicketKey("ALPHA-10"), attempts, [], now=NOW)
    assert result["totals"]["input_tokens"] == {"total": 170000, "unreported": 0}
    assert result["totals"]["output_tokens"] == {"total": 11000, "unreported": 0}
    assert result["totals"]["cost"] == {"total": 1.7, "unreported": 0}
    assert [a["attempt"] for a in result["attempts"]] == ["ALPHA-10-a1", "ALPHA-10-a2"]


def test_a_tickets_metrics_count_every_session_it_needed_and_its_flow() -> None:
    """A ticket's metrics count every session it needed and its flow."""
    history = [
        StatusEntry(state=WorkflowState.READY_TO_PICK, entered_at=NOW),
        StatusEntry(state=WorkflowState.BEING_WORKED, entered_at=NOW + timedelta(minutes=5)),
        StatusEntry(state=WorkflowState.AWAITING_REVIEW, entered_at=NOW + timedelta(minutes=95)),
        StatusEntry(
            state=WorkflowState.CHANGES_TO_ADDRESS, entered_at=NOW + timedelta(minutes=100)
        ),
    ]
    attempts = [
        measured(1),
        measured(2, situation=Situation.RESUME_TICKET),
        measured(3, situation=Situation.ADDRESS_REVIEW),
    ]
    result = ticket_view(TicketKey("ALPHA-10"), attempts, history, now=NOW + timedelta(hours=2))
    assert result["totals"]["attempts"] == 3
    assert result["totals"]["attempts_by_situation"] == {
        "start_ticket": 1,
        "resume_ticket": 1,
        "address_review": 1,
        "publish_milestone": 0,
    }
    assert result["review_rounds"] == 1
    assert result["lead_time_seconds"] == 5700


def test_attempt_view_includes_builds_and_usage_windows() -> None:
    item = measured(
        metrics=AttemptMetrics(
            partial=True,
            builds=(
                BuildRun(seq=1, command="make", started_at=NOW, duration_s=None, succeeded=None),
            ),
            usage_windows={"five-hour": UsageWindow(utilization=0.5, resets_at=NOW)},
        )
    )
    result = attempt_view(item)
    assert result["builds"] == [
        {
            "command": "make",
            "started_at": "2026-10-15T12:00:00Z",
            "duration_seconds": None,
            "succeeded": None,
        }
    ]
    assert result["usage_windows"] == [
        {"window": "five-hour", "utilization": 0.5, "resets_at": "2026-10-15T12:00:00Z"}
    ]


def test_unmeasured_attempt_has_unknown_figures_and_builds() -> None:
    item = measured(metrics=AttemptMetrics(partial=False, builds=None))
    item = replace(item, reported=False)
    assert attempt_view(item) == {
        "attempt": "ALPHA-10-a1",
        "ticket": "ALPHA-10",
        "milestone": "M1",
        "situation": "start_ticket",
        "outcome": "delivered",
        "partial": None,
        "queue_wait_seconds": None,
        "prepare_seconds": None,
        "sidecar_ready_seconds": None,
        "wall_time_seconds": None,
        "input_tokens": None,
        "output_tokens": None,
        "cache_read_tokens": None,
        "cache_creation_tokens": None,
        "cost": None,
        "turns": None,
        "api_time_seconds": None,
        "tool_calls": None,
        "builds": None,
        "usage_windows": [],
    }
    assert totals_view([item])["build_count"] == {"total": None, "unreported": 1}


def test_ticket_view_reports_time_waiting_for_human() -> None:
    history = [
        StatusEntry(state=WorkflowState.NEEDS_HUMAN, entered_at=NOW),
        StatusEntry(state=WorkflowState.BEING_WORKED, entered_at=NOW + timedelta(minutes=15)),
    ]
    assert (
        ticket_view(TicketKey("ALPHA-10"), [], history, now=NOW + timedelta(hours=1))[
            "awaiting_human_seconds"
        ]
        == 900
    )
    assert ticket_view(TicketKey("ALPHA-10"), [], None, now=NOW)["awaiting_human_seconds"] is None


def test_a_publication_has_no_ticket_and_no_outcome_while_running() -> None:
    item = AttemptWithMetrics(attempt=publishing(), metrics=AttemptMetrics(partial=False))
    assert attempt_view(item) == {
        "attempt": "alpha-m1-publish-a1",
        "ticket": None,
        "milestone": "M1",
        "situation": "publish_milestone",
        "outcome": None,
        "partial": False,
        "queue_wait_seconds": None,
        "prepare_seconds": None,
        "sidecar_ready_seconds": None,
        "wall_time_seconds": None,
        "input_tokens": None,
        "output_tokens": None,
        "cache_read_tokens": None,
        "cache_creation_tokens": None,
        "cost": None,
        "turns": None,
        "api_time_seconds": None,
        "tool_calls": {},
        "builds": [],
        "usage_windows": [],
    }


def test_an_open_human_wait_ends_at_the_supplied_clock() -> None:
    history = [StatusEntry(state=WorkflowState.NEEDS_HUMAN, entered_at=NOW)]
    result = ticket_view(TicketKey("ALPHA-10"), [], history, now=NOW + timedelta(minutes=23))
    assert result == {
        "ticket": "ALPHA-10",
        "attempts": [],
        "totals": {
            "attempts": 0,
            "attempts_by_situation": {
                "start_ticket": 0,
                "resume_ticket": 0,
                "address_review": 0,
                "publish_milestone": 0,
            },
            "outcomes": {},
            "input_tokens": {"total": None, "unreported": 0},
            "output_tokens": {"total": None, "unreported": 0},
            "cache_read_tokens": {"total": None, "unreported": 0},
            "cache_creation_tokens": {"total": None, "unreported": 0},
            "cost": {"total": None, "unreported": 0},
            "turns": {"total": None, "unreported": 0},
            "wall_time_seconds": {"total": None, "unreported": 0},
            "api_time_seconds": {"total": None, "unreported": 0},
            "build_count": {"total": None, "unreported": 0},
            "build_time_seconds": {"total": None, "unreported": 0},
        },
        "lead_time_seconds": None,
        "review_rounds": 0,
        "awaiting_human_seconds": 1380,
    }


def test_build_timestamp_uses_utc_when_the_process_timezone_is_not_utc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "Etc/GMT+5")
        time.tzset()
        try:
            item = measured(
                metrics=AttemptMetrics(
                    partial=False, builds=(BuildRun(seq=1, command="make", started_at=NOW),)
                )
            )
            assert attempt_view(item)["builds"] == [
                {
                    "command": "make",
                    "started_at": "2026-10-15T12:00:00Z",
                    "duration_seconds": None,
                    "succeeded": None,
                }
            ]
        finally:
            patch.undo()
            time.tzset()
