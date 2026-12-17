"""The daemon: one `asyncio` loop that reconciles every enabled project on its own schedule.

The loop never waits on a peer: a reconcile runs as a task, a command (a reload) as another,
and the loop only starts them, notifies the watchdog and sleeps until the next time something
is due. A reconcile that overruns `reconcile.max_duration` is abandoned: its observation and
its decision are cancelled, and once it acts, the action in flight finishes and the following
ones are not executed. Each project counts its consecutive failed reconciles (a peer that does
not answer, an abandoned reconcile) and is held degraded, starting nothing, at
`health.degraded_after` of them, or at once when its tracker mapping cannot be validated; the
first good reconcile lifts it. Everything is written from this one thread, so the store and the
running configuration have one writer.
"""

import asyncio
import contextlib
import dataclasses
import logging
import random
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path

from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.store_sqlite import open_store
from orchestrator.adapters.store_sqlite.audit import SqliteAuditLog
from orchestrator.adapters.store_sqlite.store import SqliteStore
from orchestrator.adapters.tracker_jira.errors import JiraError
from orchestrator.api.metrics import Metrics
from orchestrator.api.projects import project_states
from orchestrator.api.reconciles import ReconcileRequest, RequestFailure, RequestStore
from orchestrator.api.server import ApiStartupError, Server
from orchestrator.config import Config
from orchestrator.config.effective import effective
from orchestrator.config.errors import Problem
from orchestrator.config.reload import AuditLog, RunningConfig
from orchestrator.config.tracker_check import read_workflows, validate_against_workflows
from orchestrator.core.model.decision import Severity
from orchestrator.core.model.snapshot import Pause, PauseCause
from orchestrator.core.model.values import ProjectId
from orchestrator.core.ports.engine import EngineUnavailable, RunnerExit
from orchestrator.core.ports.store import DecisionEntry, NotificationPayload, Store
from orchestrator.core.ports.tracker import Tracker
from orchestrator.daemon.eligibility import EligibleSince
from orchestrator.daemon.health import Health, Reason
from orchestrator.daemon.operator import OperatorActions
from orchestrator.daemon.schedule import Scheduler
from orchestrator.daemon.service import ServiceManager
from orchestrator.daemon.signals import install_signal_handlers
from orchestrator.execution.followers import Following
from orchestrator.exit_codes import EXIT_OK
from orchestrator.observation.observer import ObservationFailed
from orchestrator.reconcile.adoption import adopt_sessions
from orchestrator.reconcile.steps import UNUSABLE, act_on, decide_and_journal, session_steps
from orchestrator.redaction import Redactor
from orchestrator.runtime.shell import Shell

logger = logging.getLogger(__name__)

type Wait = Callable[[timedelta, asyncio.Event], Awaitable[None]]

START_PAUSED_REASON = "orchestrator.start_paused"
REQUESTS_KEPT = 100


def _describe(error: Exception) -> str:
    """The name of the exception and what it says, when it says something."""
    return f"{type(error).__name__}: {error}" if str(error) else type(error).__name__


async def wait_for_wake(timeout: timedelta, wake: asyncio.Event) -> None:
    """Sleeps for `timeout`, less if `wake` is set meanwhile."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(wake.wait(), timeout.total_seconds())


class DaemonStopping(Exception):
    """The daemon is stopping and applies no more commands."""


class Daemon:
    """`path` is the configuration file a reload reads again. `watchdog_interval` is the delay
    between two `WATCHDOG=1`; `draw` gives the jitter of the schedule (from 0 up to 1);
    `exits_retry` is the delay before the stream of runner exits is subscribed again;
    `handle_signals` installs the handlers of `SIGTERM`, `SIGINT` and `SIGHUP`, which `run`
    removes when it ends."""

    def __init__(
        self,
        *,
        config: Config,
        path: Path,
        shell: Shell,
        service: ServiceManager,
        watchdog_interval: timedelta = timedelta(seconds=10),
        draw: Callable[[], float] = random.random,
        wait: Wait = wait_for_wake,
        exits_retry: timedelta = timedelta(seconds=5),
        handle_signals: bool = True,
    ) -> None:
        self._running = RunningConfig(config)
        self._path = path
        self._shell = shell
        self._service = service
        self._watchdog_interval = watchdog_interval
        self._wait = wait
        self._exits_retry = exits_retry
        self._handle_signals = handle_signals
        self._scheduler = Scheduler(draw)
        self._eligible = EligibleSince()
        self._wake = asyncio.Event()
        self._stopping = False
        self._commands: deque[Callable[[], Awaitable[None]]] = deque()
        self._command: asyncio.Task[None] | None = None
        self._waiting: set[asyncio.Future[None]] = set()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._observing: set[str] = set()
        self._steps: list[Following] = []
        self._audit: AuditLog | None = None
        self._health = Health()
        self._validated: set[str] = set()
        self._requests = RequestStore(REQUESTS_KEPT)
        self._serving: dict[str, ReconcileRequest] = {}

    @property
    def config(self) -> Config:
        """The running configuration."""
        return self._running.config

    def stop(self, reason: str = "SIGTERM") -> None:
        """Asks the daemon to stop: no reconcile starts, the one acting finishes its action."""
        if self._stopping:
            return
        self._stopping = True
        logger.info("daemon.stopping", extra={"event": "daemon.stopping", "reason": reason})
        self._wake.set()

    def reload(self) -> None:
        """Queues a reload of the configuration file, applied before the next reconcile starts."""
        self._commands.append(self._reload)
        self._wake.set()

    def request_reconcile(self, project: str) -> None:
        """Brings the next reconcile of `project` forward; one that runs is followed by another."""
        self._scheduler.bring_forward(project, self._shell.clock.now())
        self._wake.set()

    async def run(self) -> int:
        """Serves until `stop`; the exit code."""
        config = self.config
        conn = open_store(config.orchestrator.state_dir)
        redactor = Redactor.from_config(config, self._shell.environ)
        store = SqliteStore(conn, redactor, self._shell.clock)
        audit = SqliteAuditLog(conn, redactor, self._shell.clock)
        self._audit = audit
        api = Server(
            config.api,
            self._api_health,
            audit.request,
            redactor,
            # Reads the config at call time and relies on `store` staying the same handle on reload.
            lambda: project_states(self.config.projects, store, self._reason_of),
            OperatorActions(
                store=store,
                clock=self._shell.clock,
                engine=self._shell.engine,
                config=lambda: self.config,
                apply=self.apply,
                requests=self._requests,
                wake=self._wake.set,
            ),
            Metrics(store, lambda: self.config, self._shell),
        )
        try:
            await api.start()
        except OSError as error:
            conn.close()
            raise ApiStartupError(
                f"cannot open API socket {config.api.socket}: {error.strerror or error}"
            ) from error
        except BaseException:
            conn.close()
            raise
        remove_handlers: Callable[[], None] | None = None
        exits: asyncio.Task[None] | None = None
        try:
            exits = asyncio.create_task(self._watch_exits())
            if self._handle_signals:
                remove_handlers = install_signal_handlers(self)
            if not config.orchestrator.dry_run:
                await adopt_sessions(config, self._shell, store, self._steps)
            await self._validate_mappings(config, store)
            self._start(store)
            await self._serve(store)
        finally:
            if remove_handlers is not None:
                remove_handlers()
            if exits is not None:
                await self._shut_down(exits)
            await api.close()
            conn.close()
            self._service.stopping()
        return EXIT_OK

    def _api_health(self) -> str:
        return (
            "degraded" if any(self._health.reason(name) for name in self.config.projects) else "ok"
        )

    def _start(self, store: Store) -> None:
        config = self.config
        if config.orchestrator.start_paused:
            self._pause_every_project(store, config)
        logger.info("config.loaded", extra={"event": "config.loaded", "file": str(self._path)})
        logger.info(
            "daemon.started",
            extra={"event": "daemon.started", "projects": list(config.projects)},
        )
        self._service.ready()
        self._service.status("running")

    def _pause_every_project(self, store: Store, config: Config) -> None:
        """The operator's pause wins over a usage-limit pause already in the store."""
        now = self._shell.clock.now()
        for project in config.projects:
            store.set_pause(
                ProjectId(project),
                Pause(cause=PauseCause.MANUAL, since=now, reason=START_PAUSED_REASON),
            )
            logger.warning(
                "project.paused",
                extra={
                    "event": "project.paused",
                    "project": project,
                    "until": None,
                    "cause": PauseCause.MANUAL.value,
                },
            )

    # The loop

    async def _serve(self, store: Store) -> None:
        clock = self._shell.clock
        last_watchdog = clock.now()
        self._service.watchdog()
        while not self._stopping:
            now = clock.now()
            enabled = self._enabled()
            self._scheduler.sync(enabled, now)
            self._take_command()
            if self._command is None and not self._commands:
                for request in self._requests.queued():
                    # A request for a project a reload disabled or removed stays queued.
                    if request.project in enabled and not self._scheduler.is_running(
                        request.project
                    ):
                        self._start_reconcile(request.project, store, request)
                for project in self._scheduler.due(now):
                    self._start_reconcile(project, store)
            if now - last_watchdog >= self._watchdog_interval:
                self._service.watchdog()
                last_watchdog = now
            await self._wait(self._sleep(now, last_watchdog), self._wake)
            self._wake.clear()

    def _enabled(self) -> list[str]:
        return [name for name, project in self.config.projects.items() if project.enabled]

    def _sleep(self, now: datetime, last_watchdog: datetime) -> timedelta:
        """Until the watchdog is due or, unless a command holds the reconciles back, a project."""
        due = [last_watchdog + self._watchdog_interval]
        upcoming = self._scheduler.next_wake()
        if upcoming is not None and self._command is None and not self._commands:
            due.append(upcoming)
        return min(due) - now

    # The reconciles

    def _start_reconcile(
        self, project: str, store: Store, request: ReconcileRequest | None = None
    ) -> None:
        self._scheduler.started(project)
        if request is not None:
            self._requests.start(request)
            self._serving[project] = request
        task = asyncio.create_task(self._reconcile(project, store))
        self._tasks[project] = task

    async def _reconcile(self, project: str, store: Store) -> None:
        config = self.config
        loop = asyncio.get_running_loop()
        began = loop.time()
        deadline = began + config.reconcile.max_duration.total_seconds()
        extra = {"project": project}
        logger.debug("reconcile.started", extra={"event": "reconcile.started", **extra})
        outcome: DecisionEntry | RequestFailure | None = None
        try:
            outcome = await self._reconcile_within(project, store, config, deadline, began)
        except asyncio.CancelledError:
            outcome = RequestFailure("peer_unavailable", "the daemon stopped")
            raise
        except UNUSABLE as error:
            outcome = RequestFailure("peer_unavailable", str(error))
            logger.error(
                "reconcile.failed",
                extra={"event": "reconcile.failed", "error": str(error), **extra},
            )
        except Exception as error:
            outcome = RequestFailure("peer_unavailable", _describe(error))
            logger.error(
                "reconcile.failed",
                extra={
                    "event": "reconcile.failed",
                    "error": _describe(error),
                    **extra,
                },
                exc_info=True,
            )
        finally:
            self._settle(project, outcome)
            self._observing.discard(project)
            del self._tasks[project]
            self._steps = [steps for steps in self._steps if steps.is_following()]
            self._finished(project)

    def _settle(self, project: str, outcome: DecisionEntry | RequestFailure | None) -> None:
        """Gives the request the reconcile served, if any, its result."""
        request = self._serving.get(project)
        if request is None or outcome is None:
            return
        if isinstance(outcome, RequestFailure):
            self._requests.fail(request, outcome)
        else:
            self._requests.succeed(request, outcome)

    def _finished(self, project: str) -> None:
        """The next reconcile of the project is scheduled whatever came of this one, unless it
        was a dry run of the operator, which leaves the schedule as it was."""
        config = self.config
        now = self._shell.clock.now()
        # `_settle` has read the request already: it is forgotten only here.
        request = self._serving.pop(project, None)
        if request is not None and request.dry_run:
            self._scheduler.released(project, now)
        else:
            interval = effective(config, project).settings[("reconcile", "interval")].value
            self._scheduler.finished(project, now, interval, config.reconcile.jitter)
        self._wake.set()

    async def _reconcile_within(
        self, project: str, store: Store, config: Config, deadline: float, began: float
    ) -> DecisionEntry | RequestFailure:
        loop = asyncio.get_running_loop()
        shell = self._shell
        request = self._serving.get(project)
        dry_run = config.orchestrator.dry_run or (request is not None and request.dry_run)
        self._observing.add(project)
        async with shell.connect(config, project, shell.environ, shell.clock) as peers:
            limit = asyncio.timeout_at(deadline)
            try:
                async with limit:
                    if project not in self._validated and (
                        problems := await self._validate_mapping(
                            config, project, peers.tracker, store
                        )
                    ):
                        return RequestFailure("peer_unavailable", problems)
                    journaled = await decide_and_journal(
                        config,
                        project,
                        shell,
                        peers,
                        store,
                        dry_run=dry_run,
                        degraded=self._reason_of(project),
                    )
            except TimeoutError:
                if not limit.expired():
                    raise
                self._abandoned(project, "observing", began)
                detail = "abandoned while observing"
                self._failed(project, Reason.RECONCILE_ABANDONED, detail, store)
                return RequestFailure("reconcile_abandoned", detail)
            except (ObservationFailed, PeerUnavailable, JiraError) as error:
                self._failed(project, Reason.TRACKER_UNREACHABLE, str(error), store)
                raise
            entry = journaled.entry
            self._observing.discard(project)
            already_eligible = self._eligible.of(entry.project)
            self._eligible.update(entry.project, entry.decision, entry.at)
            overran = False

            def keep_going() -> bool:
                nonlocal overran
                if self._stopping:
                    return False
                overran = loop.time() >= deadline
                return not overran

            steps = session_steps(config, project, shell, peers, store, already_eligible)
            self._steps.append(steps)
            acted = await act_on(
                config,
                project,
                shell,
                peers,
                store,
                entry.decision,
                dry_run=dry_run,
                eligible_since=already_eligible,
                keep_going=keep_going,
                steps=steps,
            )
            overran = overran or loop.time() >= deadline
        failure: RequestFailure | None = None
        if overran:
            self._abandoned(project, "acting", began)
            detail = "abandoned while acting"
            self._failed(project, Reason.RECONCILE_ABANDONED, detail, store)
            failure = RequestFailure("reconcile_abandoned", detail)
        elif not journaled.code_host_known:
            detail = "the code host did not answer"
            self._failed(project, Reason.CODEHOST_UNREACHABLE, detail, store)
            failure = RequestFailure("peer_unavailable", detail)
        else:
            self._succeeded(project, store)
        if not overran and acted.completed:
            logger.info(
                "reconcile.finished",
                extra={
                    "event": "reconcile.finished",
                    "project": project,
                    "decision_id": entry.id,
                    "actions": len(entry.decision.actions),
                    "phase": {str(m): p.value for m, p in entry.decision.phases.items()},
                    "dry_run": dry_run,
                    "duration_ms": (loop.time() - began) * 1000,
                },
            )
        return failure or entry

    def _abandoned(self, project: str, stage: str, began: float) -> None:
        loop = asyncio.get_running_loop()
        logger.error(
            "reconcile.abandoned",
            extra={
                "event": "reconcile.abandoned",
                "project": project,
                "stage": stage,
                "duration_ms": (loop.time() - began) * 1000,
            },
        )

    # The health of the projects

    def _reason_of(self, project: str) -> str | None:
        reason = self._health.reason(project)
        return None if reason is None else reason.value

    def _counts(self, project: str) -> bool:
        """A dry run of the operator acts on nothing, so it neither degrades a project nor
        lifts its degradation."""
        request = self._serving.get(project)
        return request is None or not request.dry_run

    def _failed(self, project: str, reason: Reason, detail: str, store: Store) -> None:
        if self._counts(project) and self._health.failed(
            project, reason, self.config.health.degraded_after
        ):
            self._entered_degraded(project, reason, detail, store)

    def _succeeded(self, project: str, store: Store) -> None:
        if not self._counts(project):
            return
        left = self._health.succeeded(project)
        if left is None:
            return
        logger.info(
            "project.recovered",
            extra={"event": "project.recovered", "project": project, "reason": left.value},
        )
        self._notify(
            store, "project.recovered", Severity.INFO, project, left, f"{project} recovered"
        )

    def _entered_degraded(self, project: str, reason: Reason, detail: str, store: Store) -> None:
        logger.warning(
            "project.degraded",
            extra={"event": "project.degraded", "project": project, "reason": reason.value},
        )
        self._notify(
            store,
            "project.degraded",
            Severity.CRITICAL,
            project,
            reason,
            f"{project} is degraded ({reason.value}): {detail}",
        )

    def _notify(
        self,
        store: Store,
        event: str,
        severity: Severity,
        project: str,
        reason: Reason,
        message: str,
    ) -> None:
        store.enqueue(
            event,
            f"{project}:{reason.value}",
            severity,
            NotificationPayload(message),
            self._shell.clock.now(),
        )

    async def _validate_mappings(self, config: Config, store: Store) -> None:
        """Checks the tracker mapping of every enabled project; a project whose check fails is
        degraded at once, whatever the threshold."""
        limit = config.reconcile.max_duration
        for project in self._enabled():
            try:
                async with (
                    asyncio.timeout(limit.total_seconds()),
                    self._shell.connect(
                        config, project, self._shell.environ, self._shell.clock
                    ) as peers,
                ):
                    problems = await self._mapping_problems(config, project, peers.tracker)
            except TimeoutError:
                self._degrade(project, Reason.TRACKER_UNREACHABLE, f"the check took {limit}", store)
            except (PeerUnavailable, JiraError) as error:
                self._degrade(project, Reason.TRACKER_UNREACHABLE, str(error), store)
            except UNUSABLE as error:
                logger.error(
                    "reconcile.failed",
                    extra={"event": "reconcile.failed", "project": project, "error": str(error)},
                )
            else:
                if problems:
                    self._degrade(
                        project, Reason.MAPPING_INVALID, self._logged(project, problems), store
                    )
                else:
                    self._validated.add(project)

    async def _validate_mapping(
        self, config: Config, project: str, tracker: Tracker, store: Store
    ) -> str | None:
        """None when the mapping of `project` fits the tracker; if not, the problems are logged,
        the reconcile counts as failed and they are returned."""
        problems = await self._mapping_problems(config, project, tracker)
        if problems:
            text = self._logged(project, problems)
            self._failed(project, Reason.MAPPING_INVALID, text, store)
            return text
        self._validated.add(project)
        return None

    async def _mapping_problems(
        self, config: Config, project: str, tracker: Tracker
    ) -> list[Problem]:
        alone = dataclasses.replace(config, projects={project: config.projects[project]})
        return validate_against_workflows(alone, await read_workflows(alone, tracker))

    def _logged(self, project: str, problems: list[Problem]) -> str:
        text = "; ".join(str(problem) for problem in problems)
        logger.error(
            "reconcile.failed",
            extra={"event": "reconcile.failed", "project": project, "error": text},
        )
        return text

    def _degrade(self, project: str, reason: Reason, detail: str, store: Store) -> None:
        self._health.degrade(project, reason)
        self._entered_degraded(project, reason, detail, store)

    # The commands

    def _take_command(self) -> None:
        if self._command is not None or not self._commands or self._tasks:
            return
        command = self._commands.popleft()
        self._command = asyncio.create_task(self._run_command(command))

    async def apply(self, work: Callable[[], Awaitable[None]]) -> None:
        """Runs `work` as a command, between two reconciles, and returns when it is done or
        raises what it raised; `DaemonStopping` when the daemon stops before it ran. A caller that
        gives up (cancelled, disconnected) does not withdraw the work: it still runs."""
        if self._stopping:
            raise DaemonStopping("the daemon is stopping")
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        # A caller that gave up never reads the outcome: reading it here keeps asyncio from
        # logging an error nobody retrieved.
        done.add_done_callback(lambda settled: settled.cancelled() or settled.exception())

        async def command() -> None:
            try:
                await work()
            except Exception as error:
                self._waiting.discard(done)
                done.set_exception(error)
            else:
                self._waiting.discard(done)
                done.set_result(None)

        self._waiting.add(done)
        self._commands.append(command)
        self._wake.set()
        # A caller that gives up must not cancel the future the command and the stop settle:
        # `wait` leaves it alone, unlike awaiting it, and unlike a shield it logs nothing.
        await asyncio.wait([done])
        done.result()

    async def _run_command(self, command: Callable[[], Awaitable[None]]) -> None:
        try:
            await command()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.error(
                "command.failed",
                extra={"event": "command.failed", "error": _describe(error)},
                exc_info=True,
            )
        finally:
            self._command = None
            self._wake.set()

    async def _reload(self) -> None:
        """Validates the file against the tracker and applies it; a check the tracker could not
        answer leaves the running configuration as it is, neither accepted nor refused."""
        assert self._audit is not None
        config = self.config
        shell = self._shell
        limit = config.reconcile.max_duration
        try:
            async with asyncio.timeout(limit.total_seconds()):
                project = next(iter(config.projects))
                async with shell.connect(config, project, shell.environ, shell.clock) as peers:
                    await self._running.reload(self._path, peers.tracker, self._audit)
        except TimeoutError:
            self._unchecked(f"the tracker check took longer than {limit}")
        except (PeerUnavailable, JiraError) as error:
            self._unchecked(str(error))

    def _unchecked(self, error: str) -> None:
        logger.warning(
            "config.reload_unchecked",
            extra={"event": "config.reload_unchecked", "error": error},
        )

    # The exits of the runners

    async def _watch_exits(self) -> None:
        """Brings the reconcile of a project forward when one of its runners exits, if
        `reconcile.on_container_exit` says so; subscribes again when the engine fails."""
        engine = self._shell.engine()
        while True:
            try:
                async with contextlib.aclosing(engine.exits()) as exits:
                    async for exit_ in exits:
                        self._on_exit(exit_)
            except EngineUnavailable as error:
                logger.warning(
                    "engine.exits_unavailable",
                    extra={"event": "engine.exits_unavailable", "error": str(error)},
                )
            await asyncio.sleep(self._exits_retry.total_seconds())

    def _on_exit(self, exit_: RunnerExit) -> None:
        if self.config.reconcile.on_container_exit:
            self.request_reconcile(str(exit_.project))

    # The stop

    async def _shut_down(self, exits: asyncio.Task[None]) -> None:
        """What a stop leaves: no reconcile in its observation, no command, no stream of exits,
        no follower; a reconcile that acts has finished its action. Sessions keep running."""
        self._stopping = True
        exits.cancel()
        if self._command is not None:
            self._command.cancel()
        for project in self._observing:
            self._tasks[project].cancel()
        pending = [*self._tasks.values(), exits, *([self._command] if self._command else [])]
        await asyncio.gather(*pending, return_exceptions=True)
        for waiting in self._waiting:
            waiting.set_exception(DaemonStopping("the daemon is stopping"))
        self._waiting.clear()
        for steps in self._steps:
            await steps.abandon_followers()
