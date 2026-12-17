from typing import Any

import pytest
from openapi_core.validation.request.exceptions import (
    InvalidParameter,
    ParameterValidationError,
    RequestBodyValidationError,
)
from openapi_core.validation.response.exceptions import (
    InvalidData,
    InvalidHeader,
    MissingRequiredHeader,
)

from support.maintenance_api import (
    body_violations,
    error_body,
    load_api,
    request_errors,
    response_errors,
)

V01_OPERATIONS = {
    ("get", "/v1/health"),
    ("get", "/v1/projects"),
    ("post", "/v1/projects/{project}/pause"),
    ("post", "/v1/projects/{project}/resume"),
    ("post", "/v1/sessions/{attempt}/stop"),
    ("post", "/v1/tickets/{key}/release"),
    ("post", "/v1/reconcile"),
    ("get", "/v1/reconciles/{id}"),
    ("get", "/v1/kill-switch"),
    ("post", "/v1/kill-switch"),
    ("get", "/v1/metrics/summary"),
    ("get", "/v1/metrics/tickets/{key}"),
    ("get", "/v1/metrics/milestones/{project}/{milestone}"),
}

RESPONSE_STATUSES = {
    ("get", "/v1/health"): [200, 400, 403, 404, 413, 500],
    ("get", "/v1/projects"): [200, 400, 403, 404, 413, 500],
    ("post", "/v1/projects/{project}/pause"): [200, 400, 403, 404, 413, 500],
    ("post", "/v1/projects/{project}/resume"): [200, 400, 403, 404, 413, 500],
    ("post", "/v1/sessions/{attempt}/stop"): [200, 400, 403, 404, 409, 413, 500, 503],
    ("post", "/v1/tickets/{key}/release"): [200, 400, 403, 404, 413, 500],
    ("post", "/v1/reconcile"): [202, 400, 403, 404, 409, 413, 500],
    ("get", "/v1/reconciles/{id}"): [200, 400, 403, 404, 413, 500],
    ("get", "/v1/kill-switch"): [200, 400, 403, 404, 413, 500],
    ("post", "/v1/kill-switch"): [200, 400, 403, 404, 413, 500],
    ("get", "/v1/metrics/summary"): [200, 400, 403, 404, 413, 500],
    ("get", "/v1/metrics/tickets/{key}"): [200, 400, 403, 404, 413, 500, 503],
    ("get", "/v1/metrics/milestones/{project}/{milestone}"): [200, 400, 403, 404, 413, 500, 503],
}

ERROR_CODES = {
    400: ["invalid_parameter", "invalid_body"],
    403: ["forbidden"],
    404: ["not_found"],
    409: ["conflict"],
    413: ["request_too_large"],
    500: ["500"],
    503: ["peer_unavailable"],
}

DECISION = {
    "id": "d-1",
    "dry_run": False,
    "milestones": [{"milestone": "M3", "phase": "implementing"}],
    "actions": [{"rule": "ticket.start", "reason": "ALPHA-10 is eligible"}],
}
REQUEST_ID = "0b6f4c1e-8a52-4d0e-9f3a-2c7d5e1a9b34"


def contract() -> dict[str, Any]:
    with load_api().spec.open() as contents:
        return dict(contents)


def test_the_file_loads_and_validates_as_openapi_3_1() -> None:
    api = load_api()

    api.check_spec()
    assert contract()["openapi"] == "3.1.0"


def test_the_file_holds_exactly_the_v01_operations() -> None:
    paths = contract()["paths"]

    operations = {(method, path) for path, item in paths.items() for method in item}

    assert operations == V01_OPERATIONS


def test_each_operation_declares_its_success_and_error_statuses() -> None:
    paths = contract()["paths"]

    statuses = {
        (method, path): sorted(int(status) for status in paths[path][method]["responses"])
        for method, path in V01_OPERATIONS
    }

    assert statuses == RESPONSE_STATUSES


ERROR_RESPONSE_REFS = {
    400: "BadRequest",
    403: "Forbidden",
    404: "NotFound",
    409: "Conflict",
    413: "RequestTooLarge",
    500: "InternalError",
    503: "PeerUnavailable",
}


def test_each_error_status_of_each_operation_points_at_its_shared_response() -> None:
    paths = contract()["paths"]

    refs = {
        (method, path, status): paths[path][method]["responses"][str(status)]
        for method, path in V01_OPERATIONS
        for status in RESPONSE_STATUSES[(method, path)]
        if status >= 400
    }

    assert refs == {
        (method, path, status): {"$ref": f"#/components/responses/{ERROR_RESPONSE_REFS[status]}"}
        for method, path in V01_OPERATIONS
        for status in RESPONSE_STATUSES[(method, path)]
        if status >= 400
    }


SUCCESS_SCHEMAS = {
    ("get", "/v1/health", 200): "Health",
    ("get", "/v1/projects", 200): "ProjectList",
    ("post", "/v1/projects/{project}/pause", 200): "PauseState",
    ("post", "/v1/projects/{project}/resume", 200): "PauseState",
    ("post", "/v1/sessions/{attempt}/stop", 200): "StopResult",
    ("post", "/v1/tickets/{key}/release", 200): "ReleaseResult",
    ("post", "/v1/reconcile", 202): "ReconcileAccepted",
    ("get", "/v1/reconciles/{id}", 200): "ReconcileResult",
    ("get", "/v1/kill-switch", 200): "KillSwitch",
    ("post", "/v1/kill-switch", 200): "KillSwitch",
    ("get", "/v1/metrics/summary", 200): "MetricsSummary",
    ("get", "/v1/metrics/tickets/{key}", 200): "TicketMetrics",
    ("get", "/v1/metrics/milestones/{project}/{milestone}", 200): "MilestoneMetrics",
}


def test_each_success_status_of_each_operation_points_at_its_schema() -> None:
    paths = contract()["paths"]

    schemas = {
        (method, path, status): paths[path][method]["responses"][str(status)]["content"][
            "application/json"
        ]["schema"]
        for method, path, status in SUCCESS_SCHEMAS
    }

    assert schemas == {
        key: {"$ref": f"#/components/schemas/{name}"} for key, name in SUCCESS_SCHEMAS.items()
    }


def test_the_location_header_pattern_is_the_request_id_pattern_under_the_reconcile_path() -> None:
    components = contract()["components"]
    location = contract()["paths"]["/v1/reconcile"]["post"]["responses"]["202"]["headers"][
        "Location"
    ]["schema"]["pattern"]
    request_id = components["schemas"]["RequestId"]["pattern"]

    assert request_id.startswith("^")
    assert location == "^/v1/reconciles/" + request_id[1:]


VALID_PATH_VALUES = {
    "project": "alpha",
    "key": "ALPHA-10",
    "milestone": "M3",
    "attempt": "ALPHA-10-a2",
    "id": REQUEST_ID,
}

PATH_VALUES = {
    "project": (["alpha", "A1", "a.b_c-d"], ["../alpha", "-alpha", "a/b", "alpha\n"]),
    "key": (["ALPHA-10", "A1-7"], ["alpha-10", "ALPHA-", "ALPHA-10;rm", "A-1", "ALPHA-10\n"]),
    "milestone": (["M3", "M10"], ["m3", "M", "M3x", "M3\n"]),
    "attempt": (
        ["ALPHA-10-a2", "alpha-m3-publish-a1"],
        ["ALPHA-10;rm", "ALPHA-10-a0", "ALPHA-10-a", "ALPHA-10", "ALPHA-10-a01", "ALPHA-10-a1\n"],
    ),
    "id": ([REQUEST_ID], ["not-a-uuid", REQUEST_ID.upper(), REQUEST_ID + "0", REQUEST_ID + "\n"]),
}

PATH_PARAMETER_USES = [
    (method, path, name)
    for method, path in sorted(V01_OPERATIONS)
    for name in VALID_PATH_VALUES
    if "{" + name + "}" in path
]


def path_errors(method: str, template: str, name: str, value: str) -> list[type[Exception]]:
    values = {**VALID_PATH_VALUES, name: value}
    return request_errors(
        method,
        template.format(**values),
        path_pattern=template,
        view_args={key: values[key] for key in VALID_PATH_VALUES if "{" + key + "}" in template},
    )


PATH_CASES = [
    (method, path, name, value, expected)
    for method, path, name in PATH_PARAMETER_USES
    for values, expected in (
        (PATH_VALUES[name][0], []),
        (PATH_VALUES[name][1], [InvalidParameter]),
    )
    for value in values
]


@pytest.mark.parametrize(
    ("method", "template", "name", "value", "expected"),
    PATH_CASES,
    ids=[f"{m}-{t}-{n}-{v!r}" for m, t, n, v, _ in PATH_CASES],
)
def test_path_parameter_pattern_accepts_valid_values_and_refuses_the_rest(
    method: str, template: str, name: str, value: str, expected: list[type[Exception]]
) -> None:
    assert path_errors(method, template, name, value) == expected


def test_pause_accepts_an_operator_reason() -> None:
    assert request_errors("post", "/v1/projects/alpha/pause", body={"reason": "maintenance"}) == []


def test_pause_accepts_no_body() -> None:
    assert request_errors("post", "/v1/projects/alpha/pause") == []


def test_pause_refuses_a_body_with_an_unknown_field() -> None:
    body = {"reason": "maintenance", "until": "tomorrow"}

    assert body_violations("post", "/v1/projects/alpha/pause", body) == [
        ((), "additionalProperties")
    ]


def test_pause_refuses_a_reason_that_is_not_a_string() -> None:
    assert body_violations("post", "/v1/projects/alpha/pause", {"reason": 7}) == [
        (("reason",), "type")
    ]


def test_pause_refuses_a_body_that_is_not_json() -> None:
    errors = request_errors(
        "post", "/v1/projects/alpha/pause", body="maintenance", content_type="text/plain"
    )

    assert errors == [RequestBodyValidationError]


def test_reconcile_accepts_a_project() -> None:
    assert request_errors("post", "/v1/reconcile", body={"project": "alpha"}) == []


@pytest.mark.parametrize("flag", ["true", "false"])
def test_reconcile_accepts_the_dry_run_flag(flag: str) -> None:
    errors = request_errors(
        "post", "/v1/reconcile", query={"dry_run": flag}, body={"project": "alpha"}
    )

    assert errors == []


def test_reconcile_refuses_a_dry_run_flag_that_is_not_a_boolean() -> None:
    errors = request_errors(
        "post", "/v1/reconcile", query={"dry_run": "maybe"}, body={"project": "alpha"}
    )

    assert errors == [ParameterValidationError]


@pytest.mark.parametrize(
    ("body", "violations"),
    [
        pytest.param({}, [((), "required")], id="no-project"),
        pytest.param({"project": "../alpha"}, [(("project",), "pattern")], id="malformed-project"),
        pytest.param(
            {"project": "alpha", "dry_run": True},
            [((), "additionalProperties")],
            id="unknown-field",
        ),
        pytest.param({"project": 3}, [(("project",), "type")], id="wrong-type"),
    ],
)
def test_reconcile_refuses_a_body_that_does_not_match_its_schema(
    body: dict[str, Any], violations: list[tuple[tuple[str, ...], str]]
) -> None:
    assert body_violations("post", "/v1/reconcile", body) == violations


def test_kill_switch_turns_on_or_off() -> None:
    assert request_errors("post", "/v1/kill-switch", body={"enabled": True}) == []
    assert request_errors("post", "/v1/kill-switch", body={"enabled": False}) == []


@pytest.mark.parametrize(
    ("body", "violations"),
    [
        pytest.param({}, [((), "required")], id="no-flag"),
        pytest.param({"enabled": "yes"}, [(("enabled",), "type")], id="wrong-type"),
        pytest.param(
            {"enabled": True, "reason": "x"}, [((), "additionalProperties")], id="unknown-field"
        ),
    ],
)
def test_kill_switch_refuses_a_body_that_does_not_match_its_schema(
    body: dict[str, Any], violations: list[tuple[tuple[str, ...], str]]
) -> None:
    assert body_violations("post", "/v1/kill-switch", body) == violations


def test_metrics_summary_accepts_a_project_and_a_period() -> None:
    query = {"project": "alpha", "from": "2026-10-01T00:00:00Z", "to": "2026-10-27T00:00:00Z"}

    assert request_errors("get", "/v1/metrics/summary", query=query) == []


def test_metrics_summary_accepts_no_filter() -> None:
    assert request_errors("get", "/v1/metrics/summary") == []


@pytest.mark.parametrize(
    "query",
    [
        pytest.param({"project": "../alpha"}, id="malformed-project"),
        pytest.param({"from": "yesterday"}, id="malformed-from"),
        pytest.param({"to": "2026-13-01T00:00:00Z"}, id="malformed-to"),
    ],
)
def test_metrics_summary_refuses_a_query_parameter_that_does_not_match(
    query: dict[str, str],
) -> None:
    assert request_errors("get", "/v1/metrics/summary", query=query) == [InvalidParameter]


@pytest.mark.parametrize(
    ("status", "code"),
    [(status, code) for status, codes in ERROR_CODES.items() for code in codes],
)
def test_an_error_response_validates_with_the_code_of_its_status(status: int, code: str) -> None:
    body = error_body(code, details={"parameter": "key"})
    path = "/v1/projects/alpha/pause" if status == 413 else "/v1/sessions/ALPHA-10-a1/stop"

    assert response_errors("post", path, status, body) == []


def test_an_error_response_without_error_is_refused() -> None:
    body = {"message": "refused", "details": {}}

    assert response_errors("post", "/v1/sessions/ALPHA-10-a1/stop", 404, body) == [InvalidData]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(error_body("not_found", message=None), id="no-message"),
        pytest.param({"error": "not_found", "message": "refused"}, id="no-details"),
        pytest.param(error_body("not_found", extra=1), id="unknown-field"),
        pytest.param(error_body("forbidden"), id="code-of-another-status"),
        pytest.param(error_body("teapot"), id="unknown-code"),
    ],
)
def test_an_error_response_that_does_not_match_the_shape_is_refused(body: dict[str, Any]) -> None:
    assert response_errors("post", "/v1/sessions/ALPHA-10-a1/stop", 404, body) == [InvalidData]


@pytest.mark.parametrize("status", ["queued", "running"])
def test_the_reconcile_acceptance_carries_a_location_and_the_request(status: str) -> None:
    body = {"id": REQUEST_ID, "status": status}
    headers = {"Location": f"/v1/reconciles/{REQUEST_ID}"}

    assert response_errors("post", "/v1/reconcile", 202, body, headers=headers) == []


def test_the_reconcile_acceptance_without_location_is_refused() -> None:
    body = {"id": REQUEST_ID, "status": "queued"}

    assert response_errors("post", "/v1/reconcile", 202, body) == [MissingRequiredHeader]


def test_the_reconcile_acceptance_with_a_foreign_location_is_refused() -> None:
    body = {"id": REQUEST_ID, "status": "queued"}
    headers = {"Location": "/v1/projects"}

    assert response_errors("post", "/v1/reconcile", 202, body, headers=headers) == [InvalidHeader]


@pytest.mark.parametrize("status", ["succeeded", "failed"])
def test_the_reconcile_acceptance_refuses_an_ended_status(status: str) -> None:
    body = {"id": REQUEST_ID, "status": status}
    headers = {"Location": f"/v1/reconciles/{REQUEST_ID}"}

    assert response_errors("post", "/v1/reconcile", 202, body, headers=headers) == [InvalidData]


def reconcile_request(**fields: Any) -> dict[str, Any]:
    return {"id": REQUEST_ID, "project": "alpha", "dry_run": False, **fields}


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(reconcile_request(status="queued"), id="queued"),
        pytest.param(reconcile_request(status="running"), id="running"),
        pytest.param(reconcile_request(status="succeeded", decision=DECISION), id="succeeded"),
        pytest.param(
            reconcile_request(
                status="failed",
                error=error_body("peer_unavailable", message="the tracker did not answer"),
            ),
            id="failed-peer-unavailable",
        ),
        pytest.param(
            reconcile_request(
                status="failed",
                error=error_body("reconcile_abandoned", message="cut at max_duration"),
            ),
            id="failed-reconcile-abandoned",
        ),
        pytest.param(
            reconcile_request(
                status="succeeded",
                dry_run=True,
                decision={**DECISION, "dry_run": True, "actions": [], "milestones": []},
            ),
            id="succeeded-dry-run-without-action",
        ),
    ],
)
def test_a_reconcile_request_result_validates_in_each_status(body: dict[str, Any]) -> None:
    assert response_errors("get", f"/v1/reconciles/{REQUEST_ID}", 200, body) == []


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(reconcile_request(status="failed"), id="failed-without-error"),
        pytest.param(reconcile_request(status="succeeded"), id="succeeded-without-decision"),
        pytest.param(
            reconcile_request(status="queued", decision=DECISION), id="queued-with-decision"
        ),
        pytest.param(
            reconcile_request(status="succeeded", decision=DECISION, error=error_body("conflict")),
            id="succeeded-with-error",
        ),
        pytest.param(
            reconcile_request(status="failed", error=error_body("not_found")),
            id="failed-with-a-code-the-reconcile-cannot-give",
        ),
        pytest.param(reconcile_request(status="paused"), id="unknown-status"),
    ],
)
def test_a_reconcile_request_result_that_breaks_its_status_rules_is_refused(
    body: dict[str, Any],
) -> None:
    assert response_errors("get", f"/v1/reconciles/{REQUEST_ID}", 200, body) == [InvalidData]


def figure(total: float | str | None, unreported: int) -> dict[str, Any]:
    return {"total": total, "unreported": unreported}


def totals(**figures: dict[str, Any]) -> dict[str, Any]:
    reported = figure(1, 0)
    base: dict[str, Any] = {
        "attempts": 2,
        "attempts_by_situation": {
            "start_ticket": 1,
            "resume_ticket": 1,
            "address_review": 0,
            "publish_milestone": 0,
        },
        "outcomes": {"delivered": 1, "cancelled": 1},
        "input_tokens": reported,
        "output_tokens": reported,
        "cache_read_tokens": reported,
        "cache_creation_tokens": reported,
        "cost": reported,
        "turns": reported,
        "wall_time_seconds": reported,
        "api_time_seconds": reported,
        "build_count": reported,
        "build_time_seconds": reported,
    }
    return {**base, **figures}


def attempt_metrics(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "attempt": "ALPHA-10-a1",
        "ticket": "ALPHA-10",
        "milestone": "M3",
        "situation": "start_ticket",
        "outcome": "delivered",
        "partial": False,
        "queue_wait_seconds": 30.0,
        "prepare_seconds": 12.5,
        "sidecar_ready_seconds": None,
        "wall_time_seconds": 1800.0,
        "input_tokens": 120000,
        "output_tokens": 8000,
        "cache_read_tokens": 0,
        "cache_creation_tokens": 500,
        "cost": 1.2,
        "turns": 10,
        "api_time_seconds": 900.5,
        "tool_calls": {"Bash": 4},
        "builds": [
            {
                "command": "./mvnw -B verify",
                "started_at": "2026-10-27T10:00:00Z",
                "duration_seconds": 750.0,
                "succeeded": True,
            }
        ],
        "usage_windows": [{"window": "five_hour", "utilization": 0.4, "resets_at": None}],
    }
    return {**base, **fields}


def ticket_metrics(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ticket": "ALPHA-10",
        "attempts": [attempt_metrics()],
        "totals": totals(),
        "lead_time_seconds": 5700.0,
        "review_rounds": 1,
        "awaiting_human_seconds": 900.0,
    }
    return {**base, **fields}


def test_a_ticket_metrics_response_validates() -> None:
    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, ticket_metrics()) == []


def test_a_partial_attempt_reports_unknown_figures_as_null() -> None:
    partial = attempt_metrics(
        outcome="timed_out",
        partial=True,
        input_tokens=None,
        output_tokens=None,
        cache_read_tokens=None,
        cache_creation_tokens=None,
        cost=None,
        turns=None,
        api_time_seconds=None,
        sidecar_ready_seconds=None,
    )

    body = ticket_metrics(attempts=[partial])

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == []


def test_an_attempt_still_running_has_no_outcome_yet() -> None:
    running = attempt_metrics(outcome=None, wall_time_seconds=None)

    body = ticket_metrics(attempts=[running])

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == []


def test_a_summed_figure_no_attempt_reported_is_null_with_every_attempt_counted() -> None:
    body = ticket_metrics(totals=totals(input_tokens=figure(None, 2)))

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == []


def test_a_summed_figure_says_how_many_attempts_did_not_report_it() -> None:
    body = ticket_metrics(totals=totals(cost=figure(0.5, 1)))

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == []


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param({"total": 5}, id="no-unreported-count"),
        pytest.param({"unreported": 0}, id="no-total"),
        pytest.param(figure(5, -1), id="negative-unreported-count"),
        pytest.param(figure("unknown", 1), id="total-as-text"),
        pytest.param({**figure(5, 0), "mean": 2}, id="unknown-field"),
    ],
)
def test_a_summed_figure_that_does_not_say_what_it_lacks_is_refused(broken: dict[str, Any]) -> None:
    body = ticket_metrics(totals=totals(cost=broken))

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == [InvalidData]


def test_an_attempt_figure_given_as_text_is_refused() -> None:
    body = ticket_metrics(attempts=[attempt_metrics(input_tokens="unknown")])

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == [InvalidData]


def test_a_milestone_metrics_response_validates() -> None:
    body = {
        "project": "alpha",
        "milestone": "M3",
        "tickets": 4,
        "totals": totals(),
        "lead_time_seconds": None,
        "awaiting_human_seconds": 0.0,
    }

    assert response_errors("get", "/v1/metrics/milestones/alpha/M3", 200, body) == []


def test_a_milestone_metrics_response_with_a_build_time_outside_totals_is_refused() -> None:
    body = {
        "project": "alpha",
        "milestone": "M3",
        "tickets": 4,
        "totals": totals(),
        "build_time_seconds": 750.0,
        "lead_time_seconds": None,
        "awaiting_human_seconds": 0.0,
    }

    assert response_errors("get", "/v1/metrics/milestones/alpha/M3", 200, body) == [InvalidData]


def test_an_attempt_of_a_milestone_publication_has_no_ticket() -> None:
    body = ticket_metrics(attempts=[attempt_metrics(ticket=None)])

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == []


@pytest.mark.parametrize("ticket", ["alpha-10", "ALPHA-10\n", 10])
def test_an_attempt_metrics_ticket_that_is_not_a_ticket_key_is_refused(ticket: object) -> None:
    body = ticket_metrics(attempts=[attempt_metrics(ticket=ticket)])

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == [InvalidData]


def test_a_summary_response_validates() -> None:
    body = {
        "project": "alpha",
        "from": "2026-10-01T00:00:00Z",
        "to": None,
        "totals": totals(),
        "usage_limit_pauses": 1,
        "timeouts": 0,
        "peak_utilization": {"five_hour": 0.9, "seven_day": 0.2},
    }

    assert response_errors("get", "/v1/metrics/summary", 200, body) == []


SAMPLE_PROJECT = {
    "project": "alpha",
    "paused": {
        "cause": "usage_limit",
        "since": "2026-10-27T12:00:00Z",
        "until": "2026-10-27T17:10:00Z",
        "reason": None,
    },
    "degraded": None,
    "kill_switch": False,
    "milestones": [{"milestone": "M3", "phase": "implementing"}],
    "held_tickets": [
        {"ticket": "ALPHA-11", "reason": "budget_exhausted", "held_at": "2026-10-27T11:00:00Z"}
    ],
    "active_attempts": [
        {
            "attempt": "ALPHA-10-a2",
            "ticket": "ALPHA-10",
            "milestone": "M3",
            "situation": "resume_ticket",
            "state": "running",
        }
    ],
}


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        pytest.param("get", "/v1/health", {"status": "ok", "version": "0.1.0"}, id="health"),
        pytest.param("get", "/v1/projects", {"projects": [SAMPLE_PROJECT]}, id="projects"),
        pytest.param(
            "get",
            "/v1/projects",
            {
                "projects": [
                    {
                        **SAMPLE_PROJECT,
                        "paused": {
                            "cause": "manual",
                            "since": "2026-10-27T12:00:00Z",
                            "until": None,
                            "reason": "maintenance",
                        },
                        "degraded": {"reason": "tracker unreachable"},
                        "held_tickets": [],
                        "active_attempts": [
                            {
                                "attempt": "alpha-m3-publish-a1",
                                "ticket": None,
                                "milestone": "M3",
                                "situation": "publish_milestone",
                                "state": "preparing",
                            }
                        ],
                    }
                ]
            },
            id="projects-paused-by-the-operator-and-degraded",
        ),
        pytest.param("get", "/v1/projects", {"projects": []}, id="no-project"),
        pytest.param(
            "post", "/v1/projects/alpha/pause", {"project": "alpha", "paused": True}, id="pause"
        ),
        pytest.param(
            "post", "/v1/projects/alpha/resume", {"project": "alpha", "paused": False}, id="resume"
        ),
        pytest.param(
            "post",
            "/v1/sessions/ALPHA-10-a1/stop",
            {"attempt": "ALPHA-10-a1", "outcome": "cancelled"},
            id="stop",
        ),
        pytest.param(
            "post",
            "/v1/tickets/ALPHA-10/release",
            {"ticket": "ALPHA-10", "held": False},
            id="release",
        ),
        pytest.param("get", "/v1/kill-switch", {"enabled": True}, id="kill-switch-read"),
        pytest.param("post", "/v1/kill-switch", {"enabled": False}, id="kill-switch-set"),
    ],
)
def test_the_success_response_of_each_operation_validates(
    method: str, path: str, body: dict[str, Any]
) -> None:
    assert response_errors(method, path, 200, body) == []


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        pytest.param("get", "/v1/health", {"status": "ok", "uptime": 3}, id="health"),
        pytest.param(
            "get", "/v1/projects", {"projects": [{**SAMPLE_PROJECT, "x": 1}]}, id="projects"
        ),
        pytest.param("post", "/v1/projects/alpha/pause", {"project": "alpha"}, id="pause"),
        pytest.param(
            "post", "/v1/sessions/ALPHA-10-a1/stop", {"attempt": "ALPHA-10-a1"}, id="stop"
        ),
        pytest.param("post", "/v1/kill-switch", {"enabled": "on"}, id="kill-switch"),
    ],
)
def test_a_success_response_that_does_not_match_its_schema_is_refused(
    method: str, path: str, body: dict[str, Any]
) -> None:
    assert response_errors(method, path, 200, body) == [InvalidData]


def active_attempt(**fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "attempt": "ALPHA-10-a2",
        "ticket": "ALPHA-10",
        "milestone": "M3",
        "situation": "resume_ticket",
        "state": "running",
    }
    return {**base, **fields}


def projects_body(**fields: Any) -> dict[str, Any]:
    return {"projects": [{**SAMPLE_PROJECT, **fields}]}


def test_a_held_ticket_that_is_not_a_ticket_key_is_refused() -> None:
    held = [{"ticket": "alpha-11", "reason": "timed_out", "held_at": "2026-10-27T11:00:00Z"}]

    assert response_errors("get", "/v1/projects", 200, projects_body(held_tickets=held)) == [
        InvalidData
    ]


@pytest.mark.parametrize("ticket", ["alpha-10", 10])
def test_an_active_attempt_ticket_that_is_not_a_ticket_key_is_refused(ticket: object) -> None:
    attempt = active_attempt(ticket=ticket)

    assert response_errors(
        "get", "/v1/projects", 200, projects_body(active_attempts=[attempt])
    ) == [InvalidData]


@pytest.mark.parametrize("state", ["delivered", "cancelled", "failed"])
def test_an_active_attempt_in_a_terminal_state_is_refused(state: str) -> None:
    attempt = active_attempt(state=state)

    assert response_errors(
        "get", "/v1/projects", 200, projects_body(active_attempts=[attempt])
    ) == [InvalidData]


def enum_cases(valid: list[str], refused: str) -> list[Any]:
    return [pytest.param(value, [], id=f"accepts-{value}") for value in valid] + [
        pytest.param(refused, [InvalidData], id=f"refuses-{refused}")
    ]


PHASES = [
    "done",
    "merged",
    "addressing_review",
    "in_review",
    "publishing",
    "ready_to_publish",
    "implementing",
    "awaiting_human",
    "planned",
]
HOLD_REASONS = [
    "budget_exhausted",
    "timed_out",
    "cancelled",
    "orphan",
    "publish_failed",
    "action_refused",
]
SITUATIONS = ["start_ticket", "resume_ticket", "address_review", "publish_milestone"]
ACTIVE_STATES = ["requested", "preparing", "starting", "running", "collecting"]
ATTEMPT_STATES = [
    *ACTIVE_STATES,
    "delivered",
    "handed_to_human",
    "agent_stopped",
    "failed",
    "timed_out",
    "usage_limited",
    "cancelled",
]


def projects_errors(**fields: Any) -> list[type[Exception]]:
    return response_errors("get", "/v1/projects", 200, projects_body(**fields))


@pytest.mark.parametrize(("phase", "expected"), enum_cases(PHASES, "shipped"))
def test_a_milestone_phase_is_one_of_the_engine_phases(
    phase: str, expected: list[type[Exception]]
) -> None:
    assert projects_errors(milestones=[{"milestone": "M3", "phase": phase}]) == expected


@pytest.mark.parametrize(("reason", "expected"), enum_cases(HOLD_REASONS, "bored"))
def test_a_hold_reason_is_one_of_the_engine_hold_reasons(
    reason: str, expected: list[type[Exception]]
) -> None:
    held = [{"ticket": "ALPHA-11", "reason": reason, "held_at": "2026-10-27T11:00:00Z"}]

    assert projects_errors(held_tickets=held) == expected


@pytest.mark.parametrize(("cause", "expected"), enum_cases(["manual", "usage_limit"], "holiday"))
def test_a_pause_cause_is_manual_or_usage_limit(
    cause: str, expected: list[type[Exception]]
) -> None:
    paused = {"cause": cause, "since": "2026-10-27T12:00:00Z", "until": None, "reason": None}

    assert projects_errors(paused=paused) == expected


@pytest.mark.parametrize(("status", "expected"), enum_cases(["ok", "degraded"], "down"))
def test_a_health_status_is_ok_or_degraded(status: str, expected: list[type[Exception]]) -> None:
    body = {"status": status, "version": "0.1.0"}

    assert response_errors("get", "/v1/health", 200, body) == expected


@pytest.mark.parametrize(("situation", "expected"), enum_cases(SITUATIONS, "rest"))
def test_an_active_attempt_situation_is_one_of_the_four_situations(
    situation: str, expected: list[type[Exception]]
) -> None:
    attempt = active_attempt(situation=situation)

    assert projects_errors(active_attempts=[attempt]) == expected


@pytest.mark.parametrize(("state", "expected"), enum_cases(ACTIVE_STATES, "sleeping"))
def test_an_active_attempt_state_is_one_of_the_states_of_an_attempt_that_has_not_ended(
    state: str, expected: list[type[Exception]]
) -> None:
    assert projects_errors(active_attempts=[active_attempt(state=state)]) == expected


@pytest.mark.parametrize(("outcome", "expected"), enum_cases(ATTEMPT_STATES, "sleeping"))
def test_an_attempt_outcome_is_one_of_the_states_of_an_attempt(
    outcome: str, expected: list[type[Exception]]
) -> None:
    body = ticket_metrics(attempts=[attempt_metrics(outcome=outcome)])

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == expected


@pytest.mark.parametrize(("state", "expected"), enum_cases(ATTEMPT_STATES, "sleeping"))
def test_a_key_of_the_outcomes_count_is_one_of_the_states_of_an_attempt(
    state: str, expected: list[type[Exception]]
) -> None:
    body = ticket_metrics(totals=totals(outcomes={state: 1}))

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    enum_cases(["peer_unavailable", "reconcile_abandoned"], "teapot"),
)
def test_a_reconcile_failure_code_is_peer_unavailable_or_reconcile_abandoned(
    code: str, expected: list[type[Exception]]
) -> None:
    body = reconcile_request(status="failed", error=error_body(code))

    assert response_errors("get", f"/v1/reconciles/{REQUEST_ID}", 200, body) == expected


ATTEMPT_FIGURES = [
    "queue_wait_seconds",
    "prepare_seconds",
    "sidecar_ready_seconds",
    "wall_time_seconds",
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cost",
    "turns",
    "api_time_seconds",
]


@pytest.mark.parametrize(
    ("value", "expected"), [(0, []), (-1, [InvalidData])], ids=["zero", "negative"]
)
@pytest.mark.parametrize("field", ATTEMPT_FIGURES)
def test_a_figure_of_an_attempt_is_not_negative(
    field: str, value: int, expected: list[type[Exception]]
) -> None:
    body = ticket_metrics(attempts=[attempt_metrics(**{field: value})])

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == expected


SUMMED_FIGURES = [
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cost",
    "turns",
    "wall_time_seconds",
    "api_time_seconds",
    "build_count",
    "build_time_seconds",
]


@pytest.mark.parametrize(
    ("value", "expected"), [(0, []), (-1, [InvalidData])], ids=["zero", "negative"]
)
@pytest.mark.parametrize("field", SUMMED_FIGURES)
def test_the_total_of_a_summed_figure_is_not_negative(
    field: str, value: int, expected: list[type[Exception]]
) -> None:
    body = ticket_metrics(totals=totals(**{field: figure(value, 0)}))

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == expected


@pytest.mark.parametrize(
    ("utilization", "expected"),
    [(0, []), (1, []), (-0.1, [InvalidData]), (1.1, [InvalidData])],
)
def test_the_utilization_of_a_usage_window_is_between_zero_and_one(
    utilization: float, expected: list[type[Exception]]
) -> None:
    window = {"window": "five_hour", "utilization": utilization, "resets_at": None}
    body = ticket_metrics(attempts=[attempt_metrics(usage_windows=[window])])

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == expected


@pytest.mark.parametrize(
    ("utilization", "expected"),
    [(0, []), (1, []), (-0.1, [InvalidData]), (1.1, [InvalidData])],
)
def test_the_peak_utilization_of_the_summary_is_between_zero_and_one(
    utilization: float, expected: list[type[Exception]]
) -> None:
    body = {
        "project": None,
        "from": None,
        "to": None,
        "totals": totals(),
        "usage_limit_pauses": 0,
        "timeouts": 0,
        "peak_utilization": {"five_hour": utilization},
    }

    assert response_errors("get", "/v1/metrics/summary", 200, body) == expected


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"review_rounds": -1}, id="review-rounds"),
        pytest.param({"lead_time_seconds": -1}, id="lead-time"),
        pytest.param({"totals": {**totals(), "attempts": -1}}, id="attempts"),
        pytest.param({"totals": totals(outcomes={"delivered": -1})}, id="attempts-per-outcome"),
        pytest.param(
            {
                "totals": totals(
                    attempts_by_situation={
                        "start_ticket": -1,
                        "resume_ticket": 0,
                        "address_review": 0,
                        "publish_milestone": 0,
                    }
                )
            },
            id="attempts-per-situation",
        ),
    ],
)
def test_a_count_or_a_duration_of_a_ticket_is_not_negative(fields: dict[str, Any]) -> None:
    body = ticket_metrics(**fields)

    assert response_errors("get", "/v1/metrics/tickets/ALPHA-10", 200, body) == [InvalidData]


def test_every_operation_declares_unavailable_path_and_size_errors() -> None:
    paths = contract()["paths"]
    assert {
        (method, path): (
            paths[path][method]["responses"].get("404"),
            paths[path][method]["responses"].get("413"),
        )
        for method, path in V01_OPERATIONS
    } == {
        (method, path): (
            {"$ref": "#/components/responses/NotFound"},
            {"$ref": "#/components/responses/RequestTooLarge"},
        )
        for method, path in V01_OPERATIONS
    }
