"""The reads and writes of one Jira issue: its state, a transition made by its configured name,
a comment."""

import re
from collections.abc import Awaitable, Callable, Mapping

from pydantic import BaseModel

from orchestrator.adapters.tracker_jira.changelog import (
    Changelog,
    complete_changelog,
    status_changes,
)
from orchestrator.adapters.tracker_jira.errors import ConflictingUpdate, UnexpectedAnswer
from orchestrator.adapters.tracker_jira.reads import API, Reader
from orchestrator.adapters.tracker_jira.wire import (
    CommentRequest,
    Document,
    HardBreak,
    OfferedTransitions,
    Paragraph,
    StateIssue,
    Text,
    TransitionId,
    TransitionRequest,
)
from orchestrator.core.model.tracker_actions import IssueState, Moved, Posted, Refused
from orchestrator.core.model.workflow import MOVES, TrackerMapping, TransitionKey, normalise

NOT_FOUND = 404
CONFLICT = 409
LINE_BREAK = re.compile(r"\r\n|\r|\n")
ISSUE_FIELDS = {"fields": "status,created", "expand": "changelog"}
TARGETS = {move.name: move.target for move in MOVES}

# Sends a body to a path and gives the status of the answer; the `str` names the call in the
# error of a lost answer.
Writer = Callable[[str, BaseModel, str], Awaitable[int]]


class _IssueNotFound(Exception):
    """Jira does not know the issue, or the service account cannot see it."""


async def issue_state(read: Reader, key: str, mapping: TrackerMapping) -> IssueState | Refused:
    try:
        return await _state(read, key, mapping)
    except _IssueNotFound:
        return Refused()


async def move_issue(
    read: Reader,
    write: Writer,
    key: str,
    transition: TransitionKey,
    mapping: TrackerMapping,
) -> Moved | Refused:
    """Makes `transition` among those the issue offers in its current status, found by the name
    the mapping configures. Sends nothing when the issue is already in the target state."""
    try:
        current = await _state(read, key, mapping)
        if current.state is TARGETS[transition]:
            return Moved(entered_at=current.entered_at)
        wanted = normalise(mapping.transitions[transition])
        offered = await _get(read, f"{_path(key)}/transitions", OfferedTransitions)
        chosen = next(
            (found for found in offered.transitions if normalise(found.name) == wanted), None
        )
        if chosen is None:
            return Refused()
        call = f'the move "{transition.value}" of "{key}"'
        status = await write(
            f"{_path(key)}/transitions",
            TransitionRequest(transition=TransitionId(id=chosen.id)),
            call,
        )
        if not _accepted(status, call):
            return Refused()
        return Moved(entered_at=(await _state(read, key, mapping)).entered_at)
    except _IssueNotFound:
        return Refused()


async def post_comment(write: Writer, key: str, text: str) -> Posted | Refused:
    call = f'the comment on "{key}"'
    status = await write(f"{_path(key)}/comment", CommentRequest(body=_document(text)), call)
    return Posted() if _accepted(status, call) else Refused(status=status)


async def _state(read: Reader, key: str, mapping: TrackerMapping) -> IssueState:
    issue = await _get(read, _path(key), StateIssue, ISSUE_FIELDS)
    histories = issue.changelog.histories
    log = Changelog(
        key, status_changes(histories), recorded=len(histories), total=issue.changelog.total
    )
    await complete_changelog(read, log)
    return IssueState(
        state=mapping.translate(issue.fields.status.name),
        entered_at=max((change.at for change in log.changes), default=issue.fields.created),
    )


async def _get[T](
    read: Reader, path: str, shape: type[T], params: Mapping[str, str] | None = None
) -> T:
    try:
        return await read(path, shape, params=params)
    except UnexpectedAnswer as refused:
        if refused.status == NOT_FOUND:
            raise _IssueNotFound from refused
        raise


def _path(key: str) -> str:
    return f"{API}/issue/{key}"


def _accepted(status: int, call: str) -> bool:
    """Whether the write was made. Any other answer is a refusal, except a 409: a conflicting
    update, to be made again, which is neither."""
    if status == CONFLICT:
        raise ConflictingUpdate(call)
    return 200 <= status < 300


def _document(text: str) -> Document:
    """The text as an Atlassian document of one paragraph: every character is text, and a line
    break (CRLF, CR or LF, no other separator) is a hard break; a break ending the text
    adds nothing."""
    lines = LINE_BREAK.split(text)
    if lines[-1] == "":
        lines.pop()
    content: list[Text | HardBreak] = []
    for number, line in enumerate(lines):
        if number:
            content.append(HardBreak())
        if line:
            content.append(Text(text=line))
    return Document(content=[Paragraph(content=content or None)])
