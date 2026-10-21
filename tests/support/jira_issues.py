"""The issues and the exchanges of the milestone read of project `TEST`, as Jira answers them."""

from typing import Any

from support.jira_replay import Exchange

SEARCH = "/rest/api/3/search/jql"
RANK = "customfield_10019"
TICKET_FIELDS = ["status", "issuelinks", "created", "parent", RANK]
PAGE = 100
EPICS_JQL = 'project = "TEST" AND issuetype = "Epic"'


def epic(key: str, *labels: str) -> dict[str, Any]:
    return {"key": key, "fields": {"labels": list(labels)}}


def history(created: str, to: str, from_: str = "Ready") -> dict[str, Any]:
    return {
        "created": created,
        "items": [{"field": "status", "fromString": from_, "toString": to}],
    }


def other_history(created: str) -> dict[str, Any]:
    return {
        "created": created,
        "items": [{"field": "assignee", "fromString": None, "toString": "Someone"}],
    }


def link(
    type_name: str, *, inward: str | None = None, outward: str | None = None
) -> dict[str, Any]:
    side = {"key": inward or outward, "fields": {"status": {"name": "Anything"}}}
    return {
        "type": {"name": type_name, "inward": "is blocked by", "outward": "blocks"},
        "inwardIssue" if inward else "outwardIssue": side,
    }


def task(
    key: str,
    status: str,
    *,
    parent: str = "TEST-1",
    rank: str | None = "0|i00000:",
    created: str = "2026-10-01T08:00:00.000+0000",
    links: list[dict[str, Any]] | None = None,
    histories: list[dict[str, Any]] | None = None,
    total: int | None = None,
) -> dict[str, Any]:
    """`total` is the size of the whole changelog when the answer holds only its first page."""
    held = histories or []
    return {
        "key": key,
        "fields": {
            "status": {"name": status},
            "parent": {"key": parent},
            "created": created,
            "issuelinks": links or [],
            RANK: rank,
        },
        "changelog": {"total": len(held) if total is None else total, "histories": held},
    }


def search_page(issues: list[dict[str, Any]], next_token: str | None = None) -> dict[str, Any]:
    return {"issues": issues, **({"nextPageToken": next_token} if next_token else {})}


def epics_exchange(*epics: dict[str, Any], **exchange: Any) -> Exchange:
    return Exchange(
        SEARCH,
        method="POST",
        request_body={"jql": EPICS_JQL, "fields": ["labels"], "maxResults": PAGE},
        **{"body": search_page(list(epics)), **exchange},
    )


def rank_field_exchange() -> Exchange:
    return Exchange(
        "/rest/api/3/field",
        body=[
            {"id": "summary", "name": "Summary", "schema": {"type": "string"}},
            {
                "id": RANK,
                "name": "Rank",
                "schema": {"type": "any", "custom": "com.pyxis.greenhopper.jira:gh-lexo-rank"},
            },
        ],
    )


def tickets_jql(*parents: str) -> str:
    return (
        f'project = "TEST" AND issuetype = "Task" AND parent in ({", ".join(parents)})'
        " ORDER BY Rank ASC"
    )


def tickets_exchange(
    parents: list[str],
    issues: list[dict[str, Any]],
    *,
    token: str | None = None,
    next_token: str | None = None,
    **exchange: Any,
) -> Exchange:
    request = {
        "jql": tickets_jql(*parents),
        "fields": TICKET_FIELDS,
        "expand": "changelog",
        "maxResults": PAGE,
    }
    return Exchange(
        SEARCH,
        method="POST",
        request_body={**request, **({"nextPageToken": token} if token else {})},
        body=search_page(issues, next_token),
        **exchange,
    )


def blocker(key: str, status: str, parent: str | None) -> dict[str, Any]:
    return {
        "key": key,
        "fields": {"status": {"name": status}, **({"parent": {"key": parent}} if parent else {})},
    }


def blockers_exchange(keys: list[str], issues: list[dict[str, Any]]) -> Exchange:
    return Exchange(
        SEARCH,
        method="POST",
        request_body={
            "jql": f"key in ({', '.join(keys)})",
            "fields": ["status", "parent"],
            "maxResults": PAGE,
        },
        body=search_page(issues),
    )


def changelog_exchange(key: str, start: int, total: int, values: list[dict[str, Any]]) -> Exchange:
    return Exchange(
        f"/rest/api/3/issue/{key}/changelog",
        query={"startAt": str(start), "maxResults": str(PAGE)},
        body={"startAt": start, "total": total, "values": values},
    )
