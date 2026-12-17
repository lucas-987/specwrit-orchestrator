"""Builders of what starting a session takes: the request, its profile and the runner settings."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

from orchestrator.config.model import Probe, Profile, Runner, Sidecar
from orchestrator.core.model.attempts import Situation
from orchestrator.core.model.decision import StartSession
from orchestrator.core.model.values import Attempt, Milestone, ProjectId, SessionId, TicketKey
from orchestrator.sessions.specs import StartRequest

SESSION = SessionId("ALPHA-10")
TIMEOUT = timedelta(hours=3)

PROBE = Probe(image="agent-runner", argv=("docker", "-H", "tcp://{sidecar}:2375", "info"))


def a_start(**changes: Any) -> StartSession:
    defaults: dict[str, Any] = {
        "rule": "start.ticket",
        "reason": "ALPHA-10 is ready",
        "situation": Situation.START_TICKET,
        "ticket": TicketKey("ALPHA-10"),
        "milestone": Milestone("M2"),
        "session": SESSION,
        "attempt": Attempt(1),
        "profile": "implement",
        "argv": ("/implement-ticket", "ALPHA-10"),
        "prepare": (),
        "timeout": TIMEOUT,
        "tracker_actions": (),
    }
    return StartSession(**(defaults | changes))


def a_profile(**changes: Any) -> Profile:
    defaults: dict[str, Any] = {"image": "agent-runner"}
    return Profile(**(defaults | changes))


def a_runner(**changes: Any) -> Runner:
    defaults: dict[str, Any] = {"workspace": Path("/var/lib/agents/workspace")}
    return Runner(**(defaults | changes))


def a_sidecar(**changes: Any) -> Sidecar:
    defaults: dict[str, Any] = {"image": "docker:dind", "readiness": PROBE}
    return Sidecar(**(defaults | changes))


def a_request(
    start: StartSession | None = None,
    profile: Profile | None = None,
    runner: Runner | None = None,
) -> StartRequest:
    """No sidecar: a request with one gets it from `with_sidecar`."""
    return StartRequest(
        start=start or a_start(),
        project=ProjectId("alpha"),
        profile=profile or a_profile(),
        runner=runner or a_runner(),
    )


def with_sidecar(request: StartRequest, **changes: Any) -> StartRequest:
    return replace(
        request,
        profile=replace(request.profile, sidecar=True),
        runner=replace(request.runner, sidecar=a_sidecar(**changes)),
    )
