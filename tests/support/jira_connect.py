"""A Jira tracker connected to a replay server, for the tests of the adapter."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from orchestrator.adapters.tracker_jira.tracker import JiraTracker
from support.jira_replay import JiraReplay, Seen

ENVIRON = {"SVC_EMAIL": "service@example.org", "SVC_TOKEN": "s3cret-token"}
BASIC_FOR_ENVIRON = "Basic c2VydmljZUBleGFtcGxlLm9yZzpzM2NyZXQtdG9rZW4="


@dataclass
class Connected:
    tracker: JiraTracker
    replay: JiraReplay
    sleeps: list[float]


Connect = Callable[..., Awaitable[Connected]]


def post(path: str, body: Any) -> Seen:
    return Seen("POST", path, {}, body, BASIC_FOR_ENVIRON)


def get(path: str, query: dict[str, str] | None = None) -> Seen:
    return Seen("GET", path, query or {}, None, BASIC_FOR_ENVIRON)
