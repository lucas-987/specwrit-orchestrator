"""A builder of snapshots that reads like the feature files of the specification.

    given().milestone("M3").ticket("ALPHA-10").ready().build()

`milestone` and `ticket` select what the following calls describe; selecting a ticket the
builder already knows selects it again. Defaults are fixed values, never the clock.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Self, TypedDict

from orchestrator.core.model.attempts import (
    AttemptRecord,
    AttemptState,
    PublishingAttempt,
    Situation,
    StopCause,
    TicketAttempt,
    publish_session,
)
from orchestrator.core.model.output import ParsedOutput, Usage, UsageLimitNotice
from orchestrator.core.model.snapshot import (
    Dependency,
    Hold,
    HoldReason,
    MilestoneSnapshot,
    Pause,
    PauseCause,
    Preconditions,
    PullRequest,
    PullRequestState,
    Snapshot,
    Ticket,
)
from orchestrator.core.model.tracker_actions import TrackerAction
from orchestrator.core.model.values import (
    Attempt,
    Milestone,
    ProjectId,
    SessionId,
    TicketKey,
)
from orchestrator.core.model.workflow import WorkflowState

NOW = datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
ENTERED = NOW - timedelta(days=1)
REQUESTED_AGO = timedelta(hours=2)
RUNNING_FOR = timedelta(hours=1)
HELD_AGO = timedelta(minutes=30)
PROFILE = "work"
IMAGE = "agent-runner"
ARGV = ("claude", "-p")
PAUSED_AGO = timedelta(hours=1)

STATUS_OF = {
    WorkflowState.NOT_READY: "Backlog",
    WorkflowState.READY_TO_PICK: "Ready",
    WorkflowState.BEING_WORKED: "In Progress",
    WorkflowState.NEEDS_HUMAN: "Blocked",
    WorkflowState.AWAITING_REVIEW: "In Review",
    WorkflowState.CHANGES_TO_ADDRESS: "Changes Requested",
    WorkflowState.FINISHED: "Done",
}


class BuilderError(LookupError):
    """A builder call that needs something not given yet, or that the project cannot hold."""


class NoMilestoneGiven(BuilderError):
    """A call needs a milestone and none was given yet."""

    def __init__(self) -> None:
        super().__init__("no milestone was given yet")


class NoTicketGiven(BuilderError):
    """A call needs a ticket and none was given yet."""

    def __init__(self) -> None:
        super().__init__("no ticket was given yet")


class NoAttemptGiven(BuilderError):
    """A call needs an attempt and none was given yet."""

    def __init__(self) -> None:
        super().__init__("no attempt was given yet")


class UnknownTicket(BuilderError):
    """A call names a ticket that was not given yet."""

    def __init__(self, key: str) -> None:
        super().__init__(f"{key} was not given as a ticket")
        self.key = key


class NotARequiredRepository(BuilderError):
    """A pull request is given in a repository the project does not require."""

    def __init__(self, repository: str) -> None:
        super().__init__(f"{repository} is not a repository the project requires")
        self.repository = repository


class NotAnOutcome(BuilderError):
    """An attempt is ended in a state that is not terminal."""

    def __init__(self, state: AttemptState) -> None:
        super().__init__(f"{state.value} is not an outcome")
        self.state = state


@dataclass
class _Ticket:
    key: TicketKey
    milestone: Milestone
    rank: str
    state: WorkflowState = WorkflowState.NOT_READY
    status: str = STATUS_OF[WorkflowState.NOT_READY]
    blockers: list[TicketKey] = field(default_factory=list)
    entered_at: datetime = ENTERED
    hold: tuple[HoldReason, datetime | None] | None = None
    released_ago: timedelta | None = None


@dataclass
class _Milestone:
    key: Milestone
    issue: TicketKey
    pull_requests: dict[str, PullRequestState] = field(default_factory=dict)
    every_pull_request: PullRequestState = PullRequestState.NONE
    hold: HoldReason | None = None


@dataclass
class _Attempt:
    session: SessionId
    attempt: Attempt
    ticket: TicketKey | None
    milestone: Milestone
    situation: Situation
    state: AttemptState = AttemptState.REQUESTED
    outcome_reason: str | None = None
    request_state_entered_at: datetime | None = None
    moved_state_entered_at: datetime | None = None
    pending_tracker_actions: tuple[TrackerAction, ...] = ()
    counts_against_budget: bool = True
    running_for: timedelta | None = None
    ended: bool = False
    ended_ago: timedelta = timedelta(0)
    exit_code: int | None = None
    final_message: str | None = None
    usage_limit: UsageLimitNotice | None = None
    usage: Usage = field(default_factory=Usage)
    stop_cause: StopCause | None = None
    requested_ago: timedelta = REQUESTED_AGO


class _RecordFields(TypedDict):
    """What both kinds of attempt record share, filled from the builder's attempt."""

    session: SessionId
    attempt: Attempt
    milestone: Milestone
    state: AttemptState
    requested_at: datetime
    profile: str
    image: str
    argv: tuple[str, ...]
    outcome_reason: str | None
    request_state_entered_at: datetime | None
    moved_state_entered_at: datetime | None
    pending_tracker_actions: tuple[TrackerAction, ...]
    counts_against_budget: bool
    started_at: datetime | None
    ended_at: datetime | None
    exit_code: int | None
    output: ParsedOutput | None
    stop_cause: StopCause | None


def given(project: str = "alpha", repositories: tuple[str, ...] = ("alpha",)) -> "SnapshotBuilder":
    return SnapshotBuilder(ProjectId(project), repositories)


class SnapshotBuilder:
    def __init__(self, project: ProjectId, repositories: tuple[str, ...]) -> None:
        self._project = project
        self._repositories = repositories
        self._now = NOW
        self._milestones: dict[Milestone, _Milestone] = {}
        self._tickets: dict[TicketKey, _Ticket] = {}
        self._attempts: list[_Attempt] = []
        self._containers: set[SessionId] = set()
        self._holds: list[TicketKey] = []
        self._pause: Pause | None = None
        self._kill_switch = False
        self._failures: list[str] = []
        self._code_host_known = True
        self._degraded: str | None = None
        self._milestone: _Milestone | None = None
        self._ticket: _Ticket | None = None
        self._attempt: _Attempt | None = None

    def at(self, now: datetime) -> Self:
        self._now = now
        return self

    def milestone(self, key: str, issue: str | None = None) -> Self:
        milestone = Milestone(key)
        if milestone not in self._milestones:
            tracker_key = issue or f"{str(self._project).upper()}-{900 + int(milestone.text[1:])}"
            self._milestones[milestone] = _Milestone(milestone, TicketKey(tracker_key))
        self._milestone = self._milestones[milestone]
        return self

    def ticket(self, key: str) -> Self:
        ticket_key = TicketKey(key)
        if ticket_key not in self._tickets:
            rank = f"{len(self._tickets) + 1:04d}"
            self._tickets[ticket_key] = _Ticket(ticket_key, self._current_milestone().key, rank)
        self._ticket = self._tickets[ticket_key]
        return self

    def not_ready(self) -> Self:
        return self._in_state(WorkflowState.NOT_READY)

    def ready(self) -> Self:
        return self._in_state(WorkflowState.READY_TO_PICK)

    def being_worked(self) -> Self:
        return self._in_state(WorkflowState.BEING_WORKED)

    def needs_human(self) -> Self:
        return self._in_state(WorkflowState.NEEDS_HUMAN)

    def awaiting_review(self) -> Self:
        return self._in_state(WorkflowState.AWAITING_REVIEW)

    def changes_to_address(self) -> Self:
        return self._in_state(WorkflowState.CHANGES_TO_ADDRESS)

    def finished(self) -> Self:
        return self._in_state(WorkflowState.FINISHED)

    def in_status(self, status: str) -> Self:
        ticket = self._current_ticket()
        ticket.state = WorkflowState.UNKNOWN
        ticket.status = status
        return self

    def rank(self, rank: str) -> Self:
        self._current_ticket().rank = rank
        return self

    def entered(self, at: datetime) -> Self:
        self._current_ticket().entered_at = at
        return self

    def depends_on(self, *keys: str) -> Self:
        blockers = [self._known(key) for key in keys]
        self._current_ticket().blockers.extend(blocker.key for blocker in blockers)
        return self

    def blocks(self, *keys: str) -> Self:
        blocked = [self._known(key) for key in keys]
        for ticket in blocked:
            ticket.blockers.append(self._current_ticket().key)
        return self

    def held(self, reason: HoldReason, state_entered_at: datetime | None = None) -> Self:
        self._current_ticket().hold = (reason, state_entered_at)
        return self

    def released_ago(self, duration: timedelta) -> Self:
        self._current_ticket().released_ago = duration
        return self

    def milestone_held(self, reason: HoldReason) -> Self:
        self._current_milestone().hold = reason
        return self

    def pull_requests_open(self) -> Self:
        return self._all_pull_requests(PullRequestState.OPEN)

    def pull_requests_merged(self) -> Self:
        return self._all_pull_requests(PullRequestState.MERGED)

    def pull_request(self, repository: str, state: PullRequestState) -> Self:
        if repository not in self._repositories:
            raise NotARequiredRepository(repository)
        self._current_milestone().pull_requests[repository] = state
        return self

    def container(self, session: str) -> Self:
        self._containers.add(SessionId(session))
        return self

    def attempt_of(self, ticket: str) -> Self:
        found = self._known(ticket)
        return self._new_attempt(
            SessionId(str(found.key)), found.key, found.milestone, Situation.START_TICKET
        )

    def publish_attempt(self) -> Self:
        milestone = self._current_milestone().key
        return self._new_attempt(
            publish_session(self._project, milestone), None, milestone, Situation.PUBLISH_MILESTONE
        )

    def in_situation(self, situation: Situation) -> Self:
        self._current_attempt().situation = situation
        return self

    def ran_for(self, duration: timedelta) -> Self:
        self._current_attempt().running_for = duration
        return self

    def running(self) -> Self:
        return self.running_for(RUNNING_FOR)

    def running_for(self, duration: timedelta) -> Self:
        attempt = self._current_attempt()
        attempt.state = AttemptState.RUNNING
        attempt.running_for = duration
        self._containers.add(attempt.session)
        return self

    def collecting(self) -> Self:
        self._current_attempt().state = AttemptState.COLLECTING
        return self

    def ended(self, outcome: AttemptState, reason: str | None = None) -> Self:
        if not outcome.is_terminal:
            raise NotAnOutcome(outcome)
        attempt = self._current_attempt()
        attempt.state = outcome
        attempt.outcome_reason = reason
        attempt.ended = True
        return self

    def ended_ago(self, duration: timedelta) -> Self:
        self._current_attempt().ended_ago = duration
        return self

    def stopped_by(self, cause: StopCause) -> Self:
        self._current_attempt().stop_cause = cause
        return self

    def exit_code(self, code: int) -> Self:
        self._current_attempt().exit_code = code
        return self

    def final_message(self, message: str) -> Self:
        self._current_attempt().final_message = message
        return self

    def used_tokens(
        self, input_tokens: int | None = None, output_tokens: int | None = None
    ) -> Self:
        self._current_attempt().usage = Usage(
            input_tokens=input_tokens, output_tokens=output_tokens
        )
        return self

    def usage_limit(self, reset_at: datetime | None = None) -> Self:
        self._current_attempt().usage_limit = UsageLimitNotice(
            message="usage limit reached", reset_at=reset_at
        )
        return self

    def requested_ago(self, duration: timedelta) -> Self:
        self._current_attempt().requested_ago = duration
        return self

    def requested_in_state_entered_at(self, at: datetime) -> Self:
        self._current_attempt().request_state_entered_at = at
        return self

    def moved_to_state_entered_at(self, at: datetime) -> Self:
        self._current_attempt().moved_state_entered_at = at
        return self

    def owing(self, *actions: TrackerAction) -> Self:
        self._current_attempt().pending_tracker_actions = actions
        return self

    def not_counting_against_the_budget(self) -> Self:
        self._current_attempt().counts_against_budget = False
        return self

    def paused(self) -> Self:
        self._pause = Pause(cause=PauseCause.MANUAL, since=self._now - PAUSED_AGO)
        return self

    def paused_until(self, until: datetime) -> Self:
        self._pause = Pause(cause=PauseCause.USAGE_LIMIT, since=self._now - PAUSED_AGO, until=until)
        return self

    def kill_switch(self) -> Self:
        self._kill_switch = True
        return self

    def code_host_unknown(self) -> Self:
        self._code_host_known = False
        return self

    def degraded_by(self, reason: str) -> Self:
        self._degraded = reason
        return self

    def failing_precondition(self, name: str) -> Self:
        self._failures.append(name)
        return self

    def build(self) -> Snapshot:
        return Snapshot(
            project=self._project,
            now=self._now,
            milestones=tuple(self._milestone_snapshot(m) for m in self._milestones.values()),
            containers=frozenset(self._containers),
            attempts=tuple(self._attempt_record(a) for a in self._attempts),
            holds={
                hold.ticket: hold
                for hold in (
                    *(self._hold(t) for t in self._tickets.values() if t.hold is not None),
                    *(self._milestone_hold(m) for m in self._milestones.values() if m.hold),
                )
            },
            releases={
                t.key: self._now - t.released_ago
                for t in self._tickets.values()
                if t.released_ago is not None
            },
            pause=self._pause,
            kill_switch=self._kill_switch,
            preconditions=Preconditions(failures=tuple(self._failures)),
            code_host_known=self._code_host_known,
            degraded=self._degraded,
        )

    def _in_state(self, state: WorkflowState) -> Self:
        ticket = self._current_ticket()
        ticket.state = state
        ticket.status = STATUS_OF[state]
        return self

    def _all_pull_requests(self, state: PullRequestState) -> Self:
        self._current_milestone().every_pull_request = state
        return self

    def _new_attempt(
        self,
        session: SessionId,
        ticket: TicketKey | None,
        milestone: Milestone,
        situation: Situation,
    ) -> Self:
        number = 1 + sum(1 for attempt in self._attempts if attempt.session == session)
        self._attempt = _Attempt(session, Attempt(number), ticket, milestone, situation)
        self._attempts.append(self._attempt)
        return self

    def _current_milestone(self) -> _Milestone:
        if self._milestone is None:
            raise NoMilestoneGiven()
        return self._milestone

    def _current_ticket(self) -> _Ticket:
        if self._ticket is None:
            raise NoTicketGiven()
        return self._ticket

    def _current_attempt(self) -> _Attempt:
        if self._attempt is None:
            raise NoAttemptGiven()
        return self._attempt

    def _known(self, key: str) -> _Ticket:
        ticket_key = TicketKey(key)
        if ticket_key not in self._tickets:
            raise UnknownTicket(key)
        return self._tickets[ticket_key]

    def _milestone_snapshot(self, milestone: _Milestone) -> MilestoneSnapshot:
        number = milestone.key.text[1:]
        pull_requests = []
        for repository in self._repositories:
            state = milestone.pull_requests.get(repository, milestone.every_pull_request)
            url = None
            if state is not PullRequestState.NONE:
                url = f"https://github.com/example-org/{repository}/pull/{number}"
            pull_requests.append(PullRequest(repository=repository, state=state, url=url))
        return MilestoneSnapshot(
            key=milestone.key,
            issue=milestone.issue,
            tickets=tuple(
                self._ticket_snapshot(t)
                for t in self._tickets.values()
                if t.milestone == milestone.key
            ),
            pull_requests=tuple(pull_requests),
        )

    def _ticket_snapshot(self, ticket: _Ticket) -> Ticket:
        return Ticket(
            key=ticket.key,
            state=ticket.state,
            status=ticket.status,
            dependencies=tuple(
                Dependency(
                    key=blocker.key,
                    milestone=blocker.milestone,
                    state=blocker.state,
                )
                for blocker in (self._tickets[key] for key in ticket.blockers)
            ),
            rank=ticket.rank,
            state_entered_at=ticket.entered_at,
        )

    def _attempt_record(self, attempt: _Attempt) -> AttemptRecord:
        requested_at = self._now - attempt.requested_ago
        output = None
        if (
            attempt.final_message is not None
            or attempt.usage_limit is not None
            or attempt.usage != Usage()
        ):
            output = ParsedOutput(
                final_message=attempt.final_message,
                usage_limit=attempt.usage_limit,
                usage=attempt.usage,
            )
        entered = attempt.request_state_entered_at
        if entered is None and attempt.ticket is not None:
            entered = self._tickets[attempt.ticket].entered_at
        fields = _RecordFields(
            session=attempt.session,
            attempt=attempt.attempt,
            milestone=attempt.milestone,
            state=attempt.state,
            requested_at=requested_at,
            profile=PROFILE,
            image=IMAGE,
            argv=ARGV,
            outcome_reason=attempt.outcome_reason,
            request_state_entered_at=entered,
            moved_state_entered_at=attempt.moved_state_entered_at,
            pending_tracker_actions=attempt.pending_tracker_actions,
            counts_against_budget=attempt.counts_against_budget,
            started_at=None if attempt.running_for is None else self._now - attempt.running_for,
            ended_at=self._now - attempt.ended_ago if attempt.ended else None,
            exit_code=attempt.exit_code,
            output=output,
            stop_cause=attempt.stop_cause,
        )
        situation = attempt.situation
        if attempt.ticket is None:
            return PublishingAttempt(**fields)
        if situation is Situation.PUBLISH_MILESTONE:
            raise ValueError(f"{attempt.session} is the session of a ticket, not a publication")
        return TicketAttempt(**fields, ticket=attempt.ticket, situation=situation)

    def _hold(self, ticket: _Ticket) -> Hold:
        assert ticket.hold is not None
        reason, entered = ticket.hold
        return Hold(
            ticket=ticket.key,
            reason=reason,
            held_at=self._now - HELD_AGO,
            held_state_entered_at=entered or ticket.entered_at,
        )

    def _milestone_hold(self, milestone: _Milestone) -> Hold:
        assert milestone.hold is not None
        return Hold(
            ticket=milestone.issue,
            reason=milestone.hold,
            held_at=self._now - HELD_AGO,
            held_state_entered_at=self._now - REQUESTED_AGO,
        )
