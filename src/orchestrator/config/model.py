"""The typed configuration: frozen dataclasses, read-only mappings and tuples.

Each field carries its default, and `Config.declared` lists the dotted paths the file sets. A
duration field may carry its range as metadata, checked by the loader. Sections under
`[projects.<id>]` are partial copies of the global ones: every field is optional and unset ones
stay `None` until the overrides are merged.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

from orchestrator.config.units import Size

RANGE = "range"


def _between(low: str, high: str) -> dict[str, tuple[str, str]]:
    return {RANGE: (low, high)}


def _empty() -> Mapping[str, Any]:
    return MappingProxyType({})


def _state_dir() -> Path:
    configured = os.environ.get("XDG_STATE_HOME", "")  # pragma: no mutate
    base = Path(configured) if Path(configured).is_absolute() else Path.home() / ".local" / "state"
    return base / "orchestrator"


def _service_uid() -> tuple[int, ...]:
    return (os.getuid(),)


@dataclass(frozen=True, kw_only=True)
class Orchestrator:
    state_dir: Path = field(default_factory=_state_dir)
    start_paused: bool = False
    dry_run: bool = False


@dataclass(frozen=True, kw_only=True)
class Reconcile:
    interval: timedelta = field(default=timedelta(minutes=3), metadata=_between("30s", "1h"))
    jitter: int = 10
    on_container_exit: bool = True
    max_duration: timedelta = field(default=timedelta(minutes=2), metadata=_between("10s", "30m"))


@dataclass(frozen=True, kw_only=True)
class Sessions:
    max_concurrent: int = 1
    max_concurrent_per_milestone: int = 1
    auto_resume: int = 1
    retry_backoff: timedelta = field(default=timedelta(minutes=10), metadata=_between("0s", "24h"))
    stop_grace: timedelta = field(default=timedelta(seconds=60), metadata=_between("5s", "10m"))
    default_timeout: timedelta = field(default=timedelta(hours=3), metadata=_between("5m", "24h"))


@dataclass(frozen=True, kw_only=True)
class Probe:
    image: str
    argv: tuple[str, ...]


@dataclass(frozen=True, kw_only=True)
class Sidecar:
    name: str = "sidecar-{session}"
    image: str | None = None
    privileged: bool = False
    env: Mapping[str, str] = field(default_factory=_empty)
    readiness: Probe | None = None
    readiness_timeout: timedelta = field(
        default=timedelta(seconds=60), metadata=_between("5s", "10m")
    )


@dataclass(frozen=True, kw_only=True)
class Mount:
    source: str
    target: str
    read_only: bool = False


@dataclass(frozen=True, kw_only=True)
class Profile:
    image: str
    argv: tuple[str, ...] = ()
    entrypoint: str | None = None
    user: str | None = None
    workdir: str | None = None
    mounts: tuple[Mount, ...] = ()
    env: Mapping[str, str] = field(default_factory=_empty)
    env_file: Path | None = None
    sidecar: bool = False
    network: str | None = None
    timeout: timedelta | None = None
    cpus: str | None = None
    memory: str | None = None
    output_format: str = "plain"


@dataclass(frozen=True, kw_only=True)
class Maintenance:
    image: str
    argv: tuple[str, ...] = ()
    entrypoint: str | None = None
    user: str | None = None
    workdir: str | None = None
    mounts: tuple[Mount, ...] = ()
    env: Mapping[str, str] = field(default_factory=_empty)
    env_file: Path | None = None
    network: str | None = None
    timeout: timedelta | None = None
    cpus: str | None = None
    memory: str | None = None


@dataclass(frozen=True, kw_only=True)
class Situation:
    profile: str
    extra_argv: tuple[str, ...] = ()
    prepare: tuple[str, ...] = ()
    timeout: timedelta | None = None


@dataclass(frozen=True, kw_only=True)
class Situations:
    start_ticket: Situation | None = None
    resume_ticket: Situation | None = None
    address_review: Situation | None = None
    publish_milestone: Situation | None = None


@dataclass(frozen=True, kw_only=True)
class Runner:
    workspace: Path
    network: str | None = None
    container_name: str = "runner-{session}"
    sidecar: Sidecar = field(default_factory=Sidecar)
    profiles: Mapping[str, Profile] = field(default_factory=_empty)
    maintenance: Mapping[str, Maintenance] = field(default_factory=_empty)
    situations: Situations = field(default_factory=Situations)


@dataclass(frozen=True, kw_only=True)
class Preconditions:
    containers: tuple[str, ...] = ()
    min_free_disk: Size = field(default=Size(10 * 1024**3))
    disk_path: Path | None = None


@dataclass(frozen=True, kw_only=True)
class Breaker:
    failures: int = 5
    cooldown: timedelta = timedelta(minutes=5)


@dataclass(frozen=True, kw_only=True)
class Tracker:
    kind: str = "jira"
    site: str
    email_env: str
    token_env: str
    timeout: timedelta = timedelta(seconds=15)
    retries: int = 2
    move_refusals_before_hold: int = 3
    comment_refusals_before_drop: int = 3
    breaker: Breaker = field(default_factory=Breaker)
    states: Mapping[str, tuple[str, ...]]
    transitions: Mapping[str, str]
    model: Mapping[str, str]


@dataclass(frozen=True, kw_only=True)
class Codehost:
    kind: str = "github"
    api_url: str = "https://api.github.com"
    owner: str
    token_env: str
    timeout: timedelta = timedelta(seconds=15)


@dataclass(frozen=True, kw_only=True)
class ProjectReconcile:
    interval: timedelta | None = field(default=None, metadata=_between("30s", "1h"))


@dataclass(frozen=True, kw_only=True)
class ProjectSessions:
    max_concurrent_per_milestone: int | None = None
    auto_resume: int | None = None
    retry_backoff: timedelta | None = field(default=None, metadata=_between("0s", "24h"))
    default_timeout: timedelta | None = field(default=None, metadata=_between("5m", "24h"))


@dataclass(frozen=True, kw_only=True)
class ProfileOverride:
    image: str | None = None
    argv: tuple[str, ...] | None = None
    entrypoint: str | None = None
    user: str | None = None
    workdir: str | None = None
    mounts: tuple[Mount, ...] | None = None
    env: Mapping[str, str] | None = None
    env_file: Path | None = None
    sidecar: bool | None = None
    network: str | None = None
    timeout: timedelta | None = None
    cpus: str | None = None
    memory: str | None = None
    output_format: str | None = None


@dataclass(frozen=True, kw_only=True)
class MaintenanceOverride:
    image: str | None = None
    argv: tuple[str, ...] | None = None
    entrypoint: str | None = None
    user: str | None = None
    workdir: str | None = None
    mounts: tuple[Mount, ...] | None = None
    env: Mapping[str, str] | None = None
    env_file: Path | None = None
    network: str | None = None
    timeout: timedelta | None = None
    cpus: str | None = None
    memory: str | None = None


@dataclass(frozen=True, kw_only=True)
class ProjectRunner:
    workspace: Path | None = None
    network: str | None = None
    profiles: Mapping[str, ProfileOverride] | None = None
    maintenance: Mapping[str, MaintenanceOverride] | None = None
    situations: Situations | None = None


@dataclass(frozen=True, kw_only=True)
class ProjectPreconditions:
    containers: tuple[str, ...] | None = None


@dataclass(frozen=True, kw_only=True)
class ProjectTracker:
    states: Mapping[str, tuple[str, ...]] | None = None
    transitions: Mapping[str, str] | None = None
    model: Mapping[str, str] | None = None


@dataclass(frozen=True, kw_only=True)
class ProjectCodehost:
    owner: str | None = None


@dataclass(frozen=True, kw_only=True)
class Event:
    enabled: bool


@dataclass(frozen=True, kw_only=True)
class ProjectMetrics:
    build_patterns: tuple[str, ...] | None = None
    milestone_report: bool | None = None


@dataclass(frozen=True, kw_only=True)
class ProjectNotifications:
    events: Mapping[str, Event] | None = None


@dataclass(frozen=True, kw_only=True)
class Project:
    tracker_key: str
    enabled: bool = True
    repositories: tuple[str, ...]
    branch_pattern: str = "milestone-{milestone_lower}"
    milestones: str | tuple[str, ...] = "auto"
    reconcile: ProjectReconcile | None = None
    sessions: ProjectSessions | None = None
    runner: ProjectRunner | None = None
    preconditions: ProjectPreconditions | None = None
    tracker: ProjectTracker | None = None
    codehost: ProjectCodehost | None = None
    metrics: ProjectMetrics | None = None
    notifications: ProjectNotifications | None = None


@dataclass(frozen=True, kw_only=True)
class UsageLimit:
    default_pause: timedelta = timedelta(hours=1)
    extra_patterns: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Metrics:
    build_patterns: tuple[str, ...] = ()
    retention: timedelta = timedelta(days=365)
    milestone_report: bool = True


@dataclass(frozen=True, kw_only=True)
class Telegram:
    token_env: str
    chat_id_env: str


@dataclass(frozen=True, kw_only=True)
class Notifications:
    channels: tuple[str, ...] = ()
    telegram: Telegram | None = None
    events: Mapping[str, Event] = field(default_factory=_empty)
    quiet_hours: str | None = None
    repeat_after: timedelta = timedelta(hours=6)


@dataclass(frozen=True, kw_only=True)
class Health:
    heartbeat_url_env: str | None = None
    degraded_after: int = 3


@dataclass(frozen=True, kw_only=True)
class Logs:
    level: str = "info"
    session_retention: timedelta = timedelta(days=30)
    session_max_total: Size = field(default=Size(5 * 1024**3))
    journal_retention: timedelta = timedelta(days=90)
    redact_patterns: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Api:
    socket: Path = Path("/run/orchestrator/api.sock")
    allowed_uids: tuple[int, ...] = field(default_factory=_service_uid)
    max_request_size: Size = field(default=Size(64 * 1024))


@dataclass(frozen=True, kw_only=True)
class Config:
    orchestrator: Orchestrator = field(default_factory=Orchestrator)
    reconcile: Reconcile = field(default_factory=Reconcile)
    sessions: Sessions = field(default_factory=Sessions)
    runner: Runner
    preconditions: Preconditions = field(default_factory=Preconditions)
    tracker: Tracker
    codehost: Codehost
    projects: Mapping[str, Project] = field(default_factory=_empty)
    usage_limit: UsageLimit = field(default_factory=UsageLimit)
    metrics: Metrics = field(default_factory=Metrics)
    notifications: Notifications = field(default_factory=Notifications)
    health: Health = field(default_factory=Health)
    logs: Logs = field(default_factory=Logs)
    api: Api = field(default_factory=Api)
    declared: frozenset[str] = field(default=frozenset(), compare=False, repr=False)
