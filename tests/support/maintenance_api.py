import json
from collections.abc import Mapping
from functools import cache
from importlib import resources
from typing import Any

from openapi_core import OpenAPI
from openapi_core.testing import MockRequest, MockResponse

HOST = "http://localhost"


def contract_path() -> str:
    return str(resources.files("orchestrator.api").joinpath("maintenance-api.yaml"))


@cache
def load_api() -> OpenAPI:
    return OpenAPI.from_file_path(contract_path())


def request_errors(
    method: str,
    path: str,
    *,
    query: Mapping[str, str] | None = None,
    body: object = None,
    content_type: str = "application/json",
    path_pattern: str | None = None,
    view_args: Mapping[str, str] | None = None,
) -> list[type[Exception]]:
    data = None if body is None else json.dumps(body).encode()
    request = MockRequest(
        HOST,
        method,
        path,
        path_pattern=path_pattern,
        args=dict(query or {}),
        view_args=None if view_args is None else dict(view_args),
        data=data,
        content_type=content_type,
    )
    return [type(error) for error in load_api().iter_request_errors(request)]


def body_violations(
    method: str, path: str, body: object
) -> list[tuple[tuple[str | int, ...], str]]:
    """Where in the body, and by which schema keyword, a request body is refused."""
    request = MockRequest(
        HOST, method, path, data=json.dumps(body).encode(), content_type="application/json"
    )
    violations: list[tuple[tuple[str | int, ...], str]] = []
    for error in load_api().iter_request_errors(request):
        schema_errors = getattr(error.__cause__, "schema_errors", None)
        if schema_errors is None:
            raise AssertionError(f"{type(error).__name__} is not a schema refusal")
        violations.extend(
            (tuple(violation.absolute_path), str(violation.validator))
            for violation in schema_errors
        )
    return violations


def response_errors(
    method: str,
    path: str,
    status: int,
    body: object,
    *,
    headers: Mapping[str, str] | None = None,
) -> list[type[Exception]]:
    request = MockRequest(HOST, method, path)
    response = MockResponse(json.dumps(body).encode(), status, dict(headers or {}))
    return [type(error) for error in load_api().iter_response_errors(request, response)]


def error_body(code: str, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"error": code, "message": "refused", "details": {}}
    body.update(overrides)
    return body
