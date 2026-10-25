"""How the store writes times, tracker actions and decisions as text, and reads them back."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from orchestrator.core.model.attempts import AttemptState, Situation, StopCause
from orchestrator.core.model.decision import (
    Action,
    DropPending,
    EndPause,
    HoldTicket,
    Notify,
    PauseProject,
    ReapplyStep,
    RecordOutcome,
    ReleaseHold,
    Severity,
    StartSession,
    StopSession,
    TrackerStep,
)
from orchestrator.core.model.snapshot import HoldReason
from orchestrator.core.model.tracker_actions import (
    CommentKind,
    MoveTicket,
    PostComment,
    TrackerAction,
)
from orchestrator.core.model.values import Attempt, Milestone, SessionId, TicketKey
from orchestrator.core.model.workflow import TransitionKey

type Json = dict[str, Any]


def time_text(moment: datetime) -> str:
    """RFC 3339 in UTC."""
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def read_time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def optional_time_text(moment: datetime | None) -> str | None:
    return None if moment is None else time_text(moment)


def optional_time(text: str | None) -> datetime | None:
    return None if text is None else read_time(text)


def tracker_action_json(action: TrackerAction) -> Json:
    if isinstance(action, MoveTicket):
        return {
            "kind": "transition",
            "ticket": str(action.ticket),
            "transition": action.transition.value,
            "refusals": action.refusals,
        }
    return {
        "kind": "comment",
        "issue": str(action.issue),
        "comment_kind": action.kind.value,
        "text": action.text,
        "refusals": action.refusals,
        "last_refusal": action.last_refusal,
    }


def tracker_action_from_json(data: Mapping[str, Any]) -> TrackerAction:
    if data["kind"] == "transition":
        return MoveTicket(
            ticket=TicketKey(data["ticket"]),
            transition=TransitionKey(data["transition"]),
            refusals=data.get("refusals", 0),
        )
    return PostComment(
        issue=TicketKey(data["issue"]),
        kind=CommentKind(data["comment_kind"]),
        text=data["text"],
        refusals=data.get("refusals", 0),
        last_refusal=data.get("last_refusal"),
    )


def _optional_ticket(data: Mapping[str, Any]) -> TicketKey | None:
    return None if data["ticket"] is None else TicketKey(data["ticket"])


def action_json(action: Action) -> Json:
    head: Json = {"type": type(action).__name__, "rule": action.rule, "reason": action.reason}
    match action:
        case ReapplyStep():
            return head | {
                "action": tracker_action_json(action.action),
                "session": str(action.session),
                "attempt": action.attempt.number,
            }
        case TrackerStep():
            return head | {"action": tracker_action_json(action.action)}
        case DropPending():
            return head | {
                "session": str(action.session),
                "attempt": action.attempt.number,
                "dropped": [tracker_action_json(dropped) for dropped in action.dropped],
            }
        case StartSession():
            return head | {
                "situation": action.situation.value,
                "ticket": None if action.ticket is None else str(action.ticket),
                "milestone": str(action.milestone),
                "session": str(action.session),
                "attempt": action.attempt.number,
                "profile": action.profile,
                "argv": list(action.argv),
                "prepare": list(action.prepare),
                "timeout_s": action.timeout.total_seconds(),
                "tracker_actions": [tracker_action_json(a) for a in action.tracker_actions],
                "counts_against_budget": action.counts_against_budget,
            }
        case StopSession():
            return head | {
                "session": str(action.session),
                "attempt": action.attempt.number,
                "cause": action.cause.value,
            }
        case PauseProject():
            return head | {"until": time_text(action.until)}
        case EndPause():
            return head
        case RecordOutcome():
            return head | {
                "ticket": None if action.ticket is None else str(action.ticket),
                "session": str(action.session),
                "attempt": action.attempt.number,
                "outcome": action.outcome.value,
                "tracker_actions": [tracker_action_json(a) for a in action.tracker_actions],
            }
        case HoldTicket():
            return head | {
                "ticket": str(action.ticket),
                "hold": action.hold.value,
                "state_entered_at": time_text(action.state_entered_at),
            }
        case ReleaseHold():
            return head | {"ticket": str(action.ticket), "hold": action.hold.value}
        case Notify():
            return head | {
                "event": action.event,
                "severity": action.severity.value,
                "subject": action.subject,
                "one_time": action.one_time,
                "message": action.message,
            }
    raise ValueError(f"no stored form for the action {type(action).__name__}")


def action_from_json(data: Mapping[str, Any]) -> Action:
    head = {"rule": data["rule"], "reason": data["reason"]}
    match data["type"]:
        case "ReapplyStep":
            return ReapplyStep(
                **head,
                action=tracker_action_from_json(data["action"]),
                session=SessionId(data["session"]),
                attempt=Attempt(data["attempt"]),
            )
        case "TrackerStep":
            return TrackerStep(**head, action=tracker_action_from_json(data["action"]))
        case "DropPending":
            return DropPending(
                **head,
                session=SessionId(data["session"]),
                attempt=Attempt(data["attempt"]),
                dropped=tuple(tracker_action_from_json(d) for d in data["dropped"]),
            )
        case "StartSession":
            return StartSession(
                **head,
                situation=Situation(data["situation"]),
                ticket=_optional_ticket(data),
                milestone=Milestone(data["milestone"]),
                session=SessionId(data["session"]),
                attempt=Attempt(data["attempt"]),
                profile=data["profile"],
                argv=tuple(data["argv"]),
                prepare=tuple(data["prepare"]),
                timeout=timedelta(seconds=data["timeout_s"]),
                tracker_actions=tuple(tracker_action_from_json(d) for d in data["tracker_actions"]),
                counts_against_budget=data["counts_against_budget"],
            )
        case "StopSession":
            return StopSession(
                **head,
                session=SessionId(data["session"]),
                attempt=Attempt(data["attempt"]),
                cause=StopCause(data["cause"]),
            )
        case "PauseProject":
            return PauseProject(**head, until=read_time(data["until"]))
        case "EndPause":
            return EndPause(**head)
        case "RecordOutcome":
            return RecordOutcome(
                **head,
                ticket=_optional_ticket(data),
                session=SessionId(data["session"]),
                attempt=Attempt(data["attempt"]),
                outcome=AttemptState(data["outcome"]),
                tracker_actions=tuple(tracker_action_from_json(d) for d in data["tracker_actions"]),
            )
        case "HoldTicket":
            return HoldTicket(
                **head,
                ticket=TicketKey(data["ticket"]),
                hold=HoldReason(data["hold"]),
                state_entered_at=read_time(data["state_entered_at"]),
            )
        case "ReleaseHold":
            return ReleaseHold(
                **head, ticket=TicketKey(data["ticket"]), hold=HoldReason(data["hold"])
            )
        case "Notify":
            return Notify(
                **head,
                event=data["event"],
                severity=Severity(data["severity"]),
                subject=data["subject"],
                one_time=data["one_time"],
                message=data["message"],
            )
    raise ValueError(f"unknown stored action {data['type']!r}")
