"""A pending move the tracker keeps refusing holds its ticket and tells the human."""

from datetime import datetime

from orchestrator.core.model.attempts import AttemptRecord
from orchestrator.core.model.decision import (
    Action,
    DropPending,
    HoldTicket,
    Notify,
    ReapplyStep,
    Severity,
)
from orchestrator.core.model.project_config import ProjectConfig
from orchestrator.core.model.snapshot import HoldReason, Snapshot
from orchestrator.core.model.tracker_actions import MoveTicket, PostComment
from orchestrator.core.model.values import TicketKey
from orchestrator.core.rules.history import is_held
from orchestrator.core.session.outcome import ADDRESSED

MOVE_REFUSED_RULE = "tracker.action_refused"
COMMENT_REFUSED_RULE = "tracker.comment_refused"


def hold_refused_moves(
    snapshot: Snapshot, config: ProjectConfig, reapplied: list[Action]
) -> list[Action]:
    """The hold of each ticket whose pending move was refused at `move_refusals_before_hold`
    reconciles or more. Only the moves made again count (`reapplied`, the actions of the rule
    `tracker.reapply`): their ticket is still in the source state of the move. A ticket already
    held for its state entry is neither held nor told again."""
    limit = config.move_refusals_before_hold
    entered = {
        ticket.key: ticket.state_entered_at
        for milestone in snapshot.milestones
        for ticket in milestone.tickets
    }
    actions: list[Action] = []
    handled: set[TicketKey] = set()
    for step in reapplied:
        if not isinstance(step, ReapplyStep):
            continue
        move = step.action
        if not isinstance(move, MoveTicket) or move.refusals < limit or move.ticket in handled:
            continue
        since = entered[move.ticket]  # a move made again belongs to a ticket of the snapshot
        if is_held(snapshot, move.ticket, since):
            continue
        handled.add(move.ticket)
        actions += _hold(snapshot, move, since, limit)
    return actions


def _hold(snapshot: Snapshot, move: MoveTicket, since: datetime, limit: int) -> list[Action]:
    transition = move.transition.value
    return [
        HoldTicket(
            rule=MOVE_REFUSED_RULE,
            reason=(
                f'the tracker refused the transition "{transition}" of {move.ticket} at '
                f"{move.refusals} consecutive reconciles, the limit being {limit}"
            ),
            ticket=move.ticket,
            hold=HoldReason.ACTION_REFUSED,
            state_entered_at=since,
        ),
        Notify(
            rule=MOVE_REFUSED_RULE,
            reason=HoldReason.ACTION_REFUSED.value,
            event="ticket.held",
            severity=Severity.WARNING,
            subject=f"{snapshot.project}:{move.ticket}",
            one_time=False,
            message=(
                f'{move.ticket} is held: the tracker refused the transition "{transition}" at '
                f"{move.refusals} consecutive reconciles. Check the permissions of the service "
                "account and the workflow of the board, which must offer this transition from "
                "the status of the ticket."
            ),
        ),
    ]


def comment_kind(comment: PostComment) -> str:
    """What a comment owed after a session is: replies to a review, or the pull request links
    of a published milestone. Any text but the replies counts as the links: a new kind of
    pending comment needs its own branch here."""
    return "review replies" if comment.text == ADDRESSED else "pull request links"


def drop_refused_comment(
    config: ProjectConfig, attempt: AttemptRecord, comment: PostComment
) -> DropPending | None:
    """The drop of a pending comment the tracker refused at `comment_refusals_before_drop`
    reconciles or more; nothing when it was refused fewer times. The comment is cosmetic: no
    ticket is held for it."""
    limit = config.comment_refusals_before_drop
    if comment.refusals < limit:
        return None
    return DropPending(
        rule=COMMENT_REFUSED_RULE,
        reason=(
            f"the tracker refused the comment on {comment.issue} at {comment.refusals} "
            f"consecutive reconciles, the limit being {limit}"
        ),
        session=attempt.session,
        attempt=attempt.attempt,
        dropped=(comment,),
    )


def tell_dropped_comments(snapshot: Snapshot, decided: list[Action]) -> list[Action]:
    """The notification of each comment dropped for its refusals (`decided` holds the actions
    of the rule `tracker.reapply`), which tells the human what the comment said."""
    notices: list[Action] = []
    for action in decided:
        if not isinstance(action, DropPending) or action.rule != COMMENT_REFUSED_RULE:
            continue
        notices += [_dropped(snapshot, c) for c in action.dropped if isinstance(c, PostComment)]
    return notices


def _dropped(snapshot: Snapshot, comment: PostComment) -> Notify:
    last = "no status" if comment.last_refusal is None else f"HTTP {comment.last_refusal}"
    return Notify(
        rule=COMMENT_REFUSED_RULE,
        reason="comment_refused",
        event="tracker.comment_dropped",
        severity=Severity.WARNING,
        subject=f"{snapshot.project}:{comment.issue}",
        one_time=True,
        message=(
            f"The {comment_kind(comment)} comment on {comment.issue} was dropped: the tracker "
            f"refused it at {comment.refusals} consecutive reconciles, the last refusal being "
            f'{last}. Text of the comment, to post by hand: "{comment.text}". Check the '
            "permissions of the service account on the board: its moves will be refused next."
        ),
    )
