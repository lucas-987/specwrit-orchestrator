"""The exchanges of a move, a comment and the read of one issue of project `TEST`, as Jira
answers them."""

from typing import Any

from support.jira_replay import Exchange

ISSUE_QUERY = {"fields": "status,created", "expand": "changelog"}
CREATED = "2026-10-01T08:00:00.000+0000"


def issue_path(key: str) -> str:
    return f"/rest/api/3/issue/{key}"


def entry(created: str, to: str) -> dict[str, Any]:
    return {
        "created": created,
        "items": [{"field": "status", "fromString": "Anything", "toString": to}],
    }


def issue_body(
    key: str,
    status: str,
    *,
    histories: list[dict[str, Any]] | None = None,
    total: int | None = None,
    created: str = CREATED,
) -> dict[str, Any]:
    """`total` is the size of the whole changelog when the answer holds only its first page."""
    held = histories or []
    return {
        "key": key,
        "fields": {"status": {"name": status}, "created": created},
        "changelog": {"total": len(held) if total is None else total, "histories": held},
    }


def issue_exchange(
    key: str, issue_status: str, *, histories: list[dict[str, Any]] | None = None, **exchange: Any
) -> Exchange:
    """The read of one issue. `exchange` sets the status, the body or `times` of the answer."""
    created = exchange.pop("created", CREATED)
    total = exchange.pop("total", None)
    return Exchange(
        issue_path(key),
        query=ISSUE_QUERY,
        **{
            "body": issue_body(
                key, issue_status, histories=histories, total=total, created=created
            ),
            **exchange,
        },
    )


def offered_exchange(key: str, *offered: tuple[str, str], **exchange: Any) -> Exchange:
    """The transitions the issue offers, as (id, name)."""
    return Exchange(
        f"{issue_path(key)}/transitions",
        **{
            "body": {
                "transitions": [
                    {"id": found, "name": name, "to": {"name": "Anywhere"}}
                    for found, name in offered
                ]
            },
            **exchange,
        },
    )


def transition_exchange(key: str, transition_id: str, **exchange: Any) -> Exchange:
    return Exchange(
        f"{issue_path(key)}/transitions",
        method="POST",
        request_body={"transition": {"id": transition_id}},
        **{"status": 204, **exchange},
    )


def comment_exchange(key: str, document: dict[str, Any], **exchange: Any) -> Exchange:
    return Exchange(
        f"{issue_path(key)}/comment",
        method="POST",
        request_body={"body": document},
        **{"status": 201, "body": {"id": "10500"}, **exchange},
    )
