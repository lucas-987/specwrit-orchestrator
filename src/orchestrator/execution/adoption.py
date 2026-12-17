"""Adopting at start the sessions a stopped daemon left running or half-started."""

import dataclasses
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import timedelta
from typing import Any, cast

from orchestrator.core.model.attempts import (
    TRANSITION_ACCEPTED_PENDING,
    TRANSITION_CONFIRMATION_PENDING,
    AttemptRecord,
    AttemptState,
    PublishingAttempt,
    Situation,
    TicketAttempt,
    TicketSituation,
)
from orchestrator.core.model.project_config import ProjectConfig, SituationConfig
from orchestrator.core.model.snapshot import Ticket
from orchestrator.core.model.values import (
    Attempt,
    InvalidValue,
    Milestone,
    ProjectId,
    SessionId,
    TicketKey,
)
from orchestrator.core.ports.engine import (
    Container,
    ContainerEngine,
    ContainerRole,
    ListedContainer,
    container_name,
)
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.store import AttemptRefused, Store
from orchestrator.core.ports.tracker import Tracker
from orchestrator.core.session.profiles import PlaceholderError, Value, render
from orchestrator.execution.adoption_plan import plan_adoption
from orchestrator.execution.fields import attempt_fields
from orchestrator.execution.followers import SessionFollowers
from orchestrator.execution.transitions import save_and_log_transition

logger = logging.getLogger(__name__)

INTERRUPTED = "interrupted"
FOUND = "runner found at start"
REBUILT = "record rebuilt from the labels of the runner"
GONE = "runner container gone"


class NotRebuilt(Exception):
    """The labels and the tracker do not give a record: why."""


class Adopter:
    """At start, matches the containers of `project` to its attempts (`plan_adoption`) and applies
    the plan. An attempt that never reached its runner ends `failed` as `interrupted`; a running
    attempt whose runner was removed moves to `collecting` with no exit code, so that the next
    decision judges it `failed`. A runner with its attempt not yet `running` moves it there; a
    running attempt is followed again, and so is a runner with no record once it has one, rebuilt
    from its labels. An engine or a tracker that does not answer fails the adoption: a session
    that is not followed would be forgotten. A runner that cannot be given a record is left alone
    and logged: no ticket in the tracker, a name that is not a session's, a situation the
    configuration no longer has, arguments it cannot render, a number the store refuses. A
    leftover container the engine refuses to remove or stop is logged, and the other leftovers
    are still cleaned.

    A rebuilt record takes its image from the listing and its profile and arguments from the
    project's current resolution of the situation; a ticket session also takes its milestone and
    the entry time of the ticket's state from the tracker, a publishing session its milestone
    from its name. Its number is the one the label carries.

    `tracker` opens the tracker, only when a ticket session has to be rebuilt."""

    def __init__(
        self,
        *,
        project: ProjectId,
        config: ProjectConfig,
        tracker_key: str,
        tracker: Callable[[], AbstractAsyncContextManager[Tracker]],
        engine: ContainerEngine,
        store: Store,
        clock: Clock,
        followers: SessionFollowers,
        stop_grace: timedelta,
    ) -> None:
        self._project = project
        self._config = config
        self._tracker_key = tracker_key
        self._tracker = tracker
        self._engine = engine
        self._store = store
        self._clock = clock
        self._followers = followers
        self._stop_grace = stop_grace

    async def adopt(self) -> None:
        listing = await self._engine.inventory()
        plan = plan_adoption(self._project, listing, self._store.attempts(self._project))
        for record in plan.interrupt:
            if record.outcome_reason not in (
                TRANSITION_CONFIRMATION_PENDING, TRANSITION_ACCEPTED_PENDING
            ):
                self._interrupt(record)
        for record in plan.gone:
            self._collect_without_runner(record)
        sidecars = {
            (listed.container.session, listed.container.attempt)
            for listed in listing
            if listed.container.project == self._project
            and listed.container.role is ContainerRole.SIDECAR
        }
        for record in plan.adopt:
            self._follow(record, (record.session, record.attempt) in sidecars)
        await self._rebuild(plan.rebuild, sidecars)
        for runner in plan.remove_runners:
            await self._clean(runner, "session.leftover_removed", self._remove)
        for sidecar in plan.stop_sidecars:
            await self._clean(sidecar, "session.leftover_stopped", self._stop)

    def _interrupt(self, record: AttemptRecord) -> None:
        self._transition(
            record,
            INTERRUPTED,
            state=AttemptState.FAILED,
            ended_at=self._clock.now(),
            outcome_reason=INTERRUPTED,
        )

    def _collect_without_runner(self, record: AttemptRecord) -> None:
        self._transition(record, GONE, state=AttemptState.COLLECTING, ended_at=self._clock.now())

    def _follow(self, record: AttemptRecord, sidecar: bool) -> None:
        if record.state is not AttemptState.RUNNING:
            record = self._transition(
                record,
                FOUND,
                state=AttemptState.RUNNING,
                started_at=self._clock.now(),
                container_id=container_name(record.session, ContainerRole.RUNNER),
                sidecar_id=container_name(record.session, ContainerRole.SIDECAR)
                if sidecar
                else None,
            )
        self._adopted(record, rebuilt=False)

    def _transition(self, record: AttemptRecord, reason: str, **changes: Any) -> AttemptRecord:
        changed = dataclasses.replace(record, **changes)
        return save_and_log_transition(
            self._store, self._clock, self._project, changed, reason, record.state
        )

    def _adopted(self, record: AttemptRecord, *, rebuilt: bool) -> None:
        self._followers.follow(self._project, record)
        logger.info(
            "session.adopted",
            extra={**attempt_fields("session.adopted", self._project, record), "rebuilt": rebuilt},
        )

    # The runners with no record

    async def _rebuild(
        self, runners: Sequence[ListedContainer], sidecars: set[tuple[SessionId, Attempt]]
    ) -> None:
        if not runners:
            return
        tickets = await self._tracked_tickets(runners)
        for listed in runners:
            container = listed.container
            has_sidecar = (container.session, container.attempt) in sidecars
            try:
                if container.situation is Situation.PUBLISH_MILESTONE:
                    record: AttemptRecord = self._rebuilt_publication(listed, has_sidecar)
                else:
                    record = self._rebuilt_ticket_session(listed, has_sidecar, tickets)
                save_and_log_transition(
                    self._store, self._clock, self._project, record, REBUILT, None, rebuilt=True
                )
            except AttemptRefused as refused:
                self._skipped(container, str(refused))
                continue
            except NotRebuilt as why:
                self._skipped(container, str(why))
                continue
            self._adopted(record, rebuilt=True)

    def _skipped(self, container: Container, reason: str) -> None:
        logger.warning(
            "session.adoption_skipped",
            extra={
                **_container_fields("session.adoption_skipped", self._project, container),
                "reason": reason,
            },
        )

    async def _tracked_tickets(
        self, runners: Sequence[ListedContainer]
    ) -> dict[TicketKey, tuple[Milestone, Ticket]]:
        if all(r.container.situation is Situation.PUBLISH_MILESTONE for r in runners):
            return {}
        async with self._tracker() as tracker:
            tracked = await tracker.milestones(self._tracker_key)
        return {t.key: (m.key, t) for m in tracked for t in m.tickets}

    def _rebuilt_publication(self, listed: ListedContainer, sidecar: bool) -> PublishingAttempt:
        session = listed.container.session
        found = re.fullmatch(rf"{re.escape(str(self._project))}-(m[0-9]+)-publish", str(session))
        if found is None:
            raise NotRebuilt(f"{session} is not the publishing session of {self._project}")
        milestone = Milestone(found[1].upper())
        values = self._values(listed.container) | {"milestone": milestone}
        return PublishingAttempt(
            **self._common(listed, sidecar), milestone=milestone, argv=self._argv(listed, values)
        )

    def _rebuilt_ticket_session(
        self,
        listed: ListedContainer,
        sidecar: bool,
        tickets: dict[TicketKey, tuple[Milestone, Ticket]],
    ) -> TicketAttempt:
        session = listed.container.session
        try:
            key = TicketKey(str(session))
        except InvalidValue:
            raise NotRebuilt(f"{session} is not the session of a ticket") from None
        if key not in tickets:
            raise NotRebuilt(f"the tracker lists no active ticket {key}")
        milestone, ticket = tickets[key]
        values = self._values(listed.container)
        values.update({"milestone": milestone, "ticket": key})
        return TicketAttempt(
            **self._common(listed, sidecar),
            milestone=milestone,
            argv=self._argv(listed, values),
            ticket=key,
            situation=cast(TicketSituation, listed.container.situation),
            request_state_entered_at=ticket.state_entered_at,
        )

    def _values(self, container: Container) -> dict[str, Value]:
        return {
            "project": self._project,
            "session": container.session,
            "attempt": container.attempt,
        }

    def _argv(self, listed: ListedContainer, values: dict[str, Value]) -> tuple[str, ...]:
        try:
            return tuple(render(self._situation(listed.container).argv, values))
        except PlaceholderError as error:
            raise NotRebuilt(str(error)) from error

    def _situation(self, container: Container) -> SituationConfig:
        try:
            return self._config.situations[container.situation]
        except KeyError:
            raise NotRebuilt(
                f"the situation {container.situation.value} is not configured"
            ) from None

    def _common(self, listed: ListedContainer, sidecar: bool) -> dict[str, Any]:
        container = listed.container
        now = self._clock.now()
        return {
            "session": container.session,
            "attempt": container.attempt,
            "state": AttemptState.RUNNING,
            "requested_at": now,
            "started_at": now,
            "profile": self._situation(container).profile,
            "image": listed.image,
            "container_id": container_name(container.session, ContainerRole.RUNNER),
            "sidecar_id": container_name(container.session, ContainerRole.SIDECAR)
            if sidecar
            else None,
        }

    # The leftovers

    async def _remove(self, container: Container) -> None:
        await self._engine.remove(container.session, container.role)

    async def _stop(self, container: Container) -> None:
        await self._engine.stop(container.session, container.role, self._stop_grace)

    async def _clean(
        self, container: Container, event: str, clean: Callable[[Container], Awaitable[None]]
    ) -> None:
        try:
            await clean(container)
        except Exception as error:
            failed = "session.leftover_failed"
            logger.warning(
                failed,
                extra={
                    **_container_fields(failed, self._project, container),
                    "error": f"{type(error).__name__}: {error}",
                },
            )
            return
        logger.info(event, extra=_container_fields(event, self._project, container))


def _container_fields(event: str, project: ProjectId, container: Container) -> dict[str, str]:
    return {
        "event": event,
        "project": str(project),
        "session": str(container.session),
        "attempt": str(container.attempt),
        "role": container.role.value,
    }
