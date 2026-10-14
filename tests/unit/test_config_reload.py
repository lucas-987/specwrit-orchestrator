import dataclasses
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.config import load
from orchestrator.config.diff import Change, Mode
from orchestrator.config.effective import effective
from orchestrator.config.reload import Accepted, AuditRecord, Refused, RunningConfig
from orchestrator.core.tracker import Transition

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"
BETA = '\n[projects.beta]\ntracker_key = "BETA"\nrepositories = ["beta"]\n'
STATUSES = (
    "Backlog",
    "Ready",
    "In Progress",
    "Blocked",
    "In Review",
    "Changes Requested",
    "Done",
)
SOCKET = Path("/run/orchestrator/api.sock")

BOARD = (
    Transition("Start", "Ready", "In Progress"),
    Transition("Resume", "Changes Requested", "In Progress"),
    Transition("Submit for review", "In Progress", "In Review"),
    Transition("Block", "In Progress", "Blocked"),
    Transition("Complete", "In Review", "Done"),
)


@dataclass
class FakeProject:
    statuses: Sequence[str] = STATUSES
    transitions: Sequence[Transition] = BOARD
    issue_types: Sequence[str] = ("Epic", "Task")
    link_types: Sequence[str] = ("Blocks",)


@dataclass
class FakeTracker:
    projects: dict[str, FakeProject] = field(
        default_factory=lambda: {"ALPHA": FakeProject(), "BETA": FakeProject()}
    )

    def statuses(self, project_key: str) -> Sequence[str]:
        return self.projects[project_key].statuses

    def transitions(self, project_key: str) -> Sequence[Transition]:
        return self.projects[project_key].transitions

    def issue_types(self, project_key: str) -> Sequence[str]:
        return self.projects[project_key].issue_types

    def link_types(self, project_key: str) -> Sequence[str]:
        return self.projects[project_key].link_types


@dataclass
class FakeAuditLog:
    records: list[AuditRecord] = field(default_factory=list)

    def record(self, entry: AuditRecord) -> None:
        self.records.append(entry)


def write(tmp_path: Path, *changes: tuple[str, str], append: str = BETA) -> Path:
    text = EXAMPLE.read_text(encoding="utf-8")
    for old, new in changes:
        assert old in text
        text = text.replace(old, new, 1)
    path = tmp_path / "config.toml"
    path.write_text(text + append, encoding="utf-8")
    return path


@pytest.fixture
def running(tmp_path: Path) -> RunningConfig:
    return RunningConfig(load(write(tmp_path)))


@pytest.fixture
def audit() -> FakeAuditLog:
    return FakeAuditLog()


def events(caplog: pytest.LogCaptureFixture) -> dict[str, logging.LogRecord]:
    return {record.getMessage(): record for record in caplog.records}


@pytest.mark.scenario("M0-S04")
def test_a_reloaded_interval_applies_from_the_next_reconcile(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    """A reloaded interval applies from the next reconcile."""
    path = write(tmp_path, ('interval = "3m"', 'interval = "1m"'))

    outcome = running.reload(path, FakeTracker(), audit)

    assert isinstance(outcome, Accepted)
    assert outcome.changes == (
        Change("reconcile.interval", timedelta(minutes=3), timedelta(minutes=1), Mode.HOT),
    )
    assert outcome.pending == ()
    for project in ("alpha", "beta"):
        interval = effective(running.config, project).settings[("reconcile", "interval")]
        assert interval.value == timedelta(minutes=1)


@pytest.mark.scenario("M0-S05")
def test_an_invalid_reload_keeps_the_running_configuration(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    """An invalid reload keeps the running configuration."""
    before = running.config
    path = write(tmp_path, ('interval = "3m"', 'interval = "5s"'))

    outcome = running.reload(path, FakeTracker(), audit)

    assert isinstance(outcome, Refused)
    assert [problem.path for problem in outcome.problems] == ["reconcile.interval"]
    assert running.config is before
    assert running.config.reconcile.interval == timedelta(minutes=3)
    [entry] = audit.records
    assert (entry.method, entry.result) == ("RELOAD", "refused")
    assert entry.body["problems"][0]["path"] == "reconcile.interval"


@pytest.mark.scenario("M0-S06")
def test_a_key_that_needs_a_restart_is_reported_as_pending(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    """A key that needs a restart is reported as pending."""
    path = write(tmp_path, append=BETA + '\n[api]\nsocket = "/run/other/api.sock"\n')

    outcome = running.reload(path, FakeTracker(), audit)

    assert isinstance(outcome, Accepted)
    assert outcome.pending == ("api.socket",)
    assert running.pending == ("api.socket",)
    assert outcome.changes == (
        Change("api.socket", SOCKET, Path("/run/other/api.sock"), Mode.RESTART),
    )
    assert running.config.api.socket == SOCKET


@pytest.mark.scenario("M0-S10")
def test_the_api_cannot_change_what_runs(running: RunningConfig) -> None:
    """The API cannot change what runs."""
    config = running.config
    image = config.runner.profiles["implement"].image

    with pytest.raises(dataclasses.FrozenInstanceError):
        config.runner.profiles["implement"].image = "other-runner"  # type: ignore[misc]
    with pytest.raises(TypeError):
        config.runner.profiles["implement"] = dataclasses.replace(  # type: ignore[index]
            config.runner.profiles["implement"], image="other-runner"
        )
    with pytest.raises(AttributeError):
        running.config = dataclasses.replace(config)  # type: ignore[misc]
    with pytest.raises(AttributeError):
        running.pending = ()  # type: ignore[misc]

    assert running.config.runner.profiles["implement"].image == image == "agent-runner"


@pytest.mark.scenario("M0-S14")
def test_a_reload_is_checked_against_the_tracker_too(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    """A reload is checked against the tracker too."""
    before = running.config
    path = write(tmp_path, ('finished = ["Done"]', 'finished = ["Closed"]'))

    outcome = running.reload(path, FakeTracker(), audit)

    assert isinstance(outcome, Refused)
    assert '"Closed" does not exist in "ALPHA"' in outcome.problems[0].message
    assert running.config is before
    assert running.config.tracker.states["finished"] == ("Done",)
    assert [entry.result for entry in audit.records] == ["refused"]


def test_a_reload_naming_a_transition_the_board_lacks_is_refused(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    before = running.config
    path = write(tmp_path, ('start = "Start"', 'start = "Begin"'))

    outcome = running.reload(path, FakeTracker(), audit)

    assert isinstance(outcome, Refused)
    assert [(p.path, p.message) for p in outcome.problems if "transitions" in p.path] == [
        ("tracker.transitions.start", '"Begin" does not exist in "ALPHA"'),
        ("tracker.transitions.start", '"Begin" does not exist in "BETA"'),
    ]
    assert running.config is before
    assert running.config.tracker.transitions["start"] == "Start"


def test_an_unreadable_file_is_refused_and_audited(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    before = running.config

    outcome = running.reload(tmp_path / "missing.toml", FakeTracker(), audit)

    assert isinstance(outcome, Refused)
    assert running.config is before
    assert [entry.result for entry in audit.records] == ["refused"]


def test_an_accepted_reload_is_audited_with_its_diff(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    path = write(
        tmp_path,
        ('interval = "3m"', 'interval = "1m"'),
        append=BETA + '\n[api]\nsocket = "/run/other/api.sock"\n',
    )

    running.reload(path, FakeTracker(), audit)

    [entry] = audit.records
    assert (entry.method, entry.result) == ("RELOAD", "accepted")
    assert entry.body == {
        "changes": [
            {
                "key": "api.socket",
                "old": str(SOCKET),
                "new": "/run/other/api.sock",
                "mode": "restart",
            },
            {"key": "reconcile.interval", "old": "3m", "new": "1m", "mode": "hot"},
        ],
        "pending": ["api.socket"],
    }
    json.dumps(entry.body)


def test_a_reload_without_change_is_accepted_with_an_empty_diff(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    outcome = running.reload(write(tmp_path), FakeTracker(), audit)

    assert outcome == Accepted(changes=(), pending=())
    assert len(audit.records) == 1


def test_a_restart_key_stays_pending_while_the_file_differs(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    other_socket = BETA + '\n[api]\nsocket = "/run/other/api.sock"\n'
    running.reload(write(tmp_path, append=other_socket), FakeTracker(), audit)

    outcome = running.reload(
        write(tmp_path, ('interval = "3m"', 'interval = "1m"'), append=other_socket),
        FakeTracker(),
        audit,
    )

    assert isinstance(outcome, Accepted)
    assert outcome.pending == ("api.socket",)
    assert running.config.reconcile.interval == timedelta(minutes=1)
    assert running.config.api.socket == SOCKET


def test_a_restart_key_is_no_longer_pending_once_the_file_returns_to_the_running_value(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    running.reload(
        write(tmp_path, append=BETA + '\n[api]\nsocket = "/run/other/api.sock"\n'),
        FakeTracker(),
        audit,
    )

    running.reload(write(tmp_path), FakeTracker(), audit)

    assert running.pending == ()


def test_a_refused_reload_keeps_the_pending_keys(
    tmp_path: Path, running: RunningConfig, audit: FakeAuditLog
) -> None:
    running.reload(
        write(tmp_path, append=BETA + '\n[api]\nsocket = "/run/other/api.sock"\n'),
        FakeTracker(),
        audit,
    )

    running.reload(write(tmp_path, ('interval = "3m"', 'interval = "5s"')), FakeTracker(), audit)

    assert running.pending == ("api.socket",)


def test_the_log_events_follow_the_outcome(
    tmp_path: Path,
    running: RunningConfig,
    audit: FakeAuditLog,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    path = write(
        tmp_path,
        ('interval = "3m"', 'interval = "1m"'),
        append=BETA + '\n[api]\nsocket = "/run/other/api.sock"\n',
    )

    running.reload(path, FakeTracker(), audit)
    running.reload(write(tmp_path, ('interval = "3m"', 'interval = "5s"')), FakeTracker(), audit)

    logged = events(caplog)
    assert logged["config.reloaded"].levelno == logging.INFO
    assert [change["key"] for change in logged["config.reloaded"].changes] == [  # type: ignore[attr-defined]
        "api.socket",
        "reconcile.interval",
    ]
    assert logged["config.pending_restart"].levelno == logging.WARNING
    assert logged["config.pending_restart"].keys == ["api.socket"]  # type: ignore[attr-defined]
    assert logged["config.refused"].levelno == logging.ERROR
    assert logged["config.refused"].problems[0]["path"] == "reconcile.interval"  # type: ignore[attr-defined]


def test_no_secret_value_reaches_an_audit_record_or_a_log_record(
    tmp_path: Path,
    running: RunningConfig,
    audit: FakeAuditLog,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("JIRA_TOKEN", "old-s3cr3t")
    monkeypatch.setenv("OTHER_TOKEN", "new-s3cr3t")
    path = write(tmp_path, ('token_env = "JIRA_TOKEN"', 'token_env = "OTHER_TOKEN"'))

    outcome = running.reload(path, FakeTracker(), audit)
    running.reload(write(tmp_path, ('interval = "3m"', 'interval = "5s"')), FakeTracker(), audit)

    assert isinstance(outcome, Accepted)
    assert outcome.changes == (Change("tracker.token_env", "JIRA_TOKEN", "OTHER_TOKEN", Mode.HOT),)
    traces = [repr(outcome)]
    traces += [repr(entry) for entry in audit.records]
    traces += [repr(vars(record)) for record in caplog.records]
    assert not [trace for trace in traces if "s3cr3t" in trace]


def test_a_refused_reload_records_each_problem_with_its_path_kind_and_message(
    tmp_path: Path,
    running: RunningConfig,
    audit: FakeAuditLog,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    path = write(tmp_path, ('interval = "3m"', 'interval = "5s"'))

    running.reload(path, FakeTracker(), audit)

    expected = [
        {
            "path": "reconcile.interval",
            "kind": "out of range",
            "message": "5s is outside the range 30s to 1h",
        }
    ]
    [entry] = audit.records
    assert entry.body == {"problems": expected}
    [record] = [r for r in caplog.records if r.getMessage() == "config.refused"]
    assert record.event == "config.refused"  # type: ignore[attr-defined]
    assert record.problems == expected  # type: ignore[attr-defined]


def test_the_log_records_of_an_accepted_reload_carry_their_event_name(
    tmp_path: Path,
    running: RunningConfig,
    audit: FakeAuditLog,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    path = write(
        tmp_path,
        ('interval = "3m"', 'interval = "1m"'),
        append=BETA + '\n[api]\nsocket = "/run/other/api.sock"\n',
    )

    running.reload(path, FakeTracker(), audit)

    logged = events(caplog)
    assert logged["config.reloaded"].event == "config.reloaded"  # type: ignore[attr-defined]
    pending = logged["config.pending_restart"]
    assert pending.event == "config.pending_restart"  # type: ignore[attr-defined]
    assert pending.changes == [  # type: ignore[attr-defined]
        {"key": "api.socket", "old": str(SOCKET), "new": "/run/other/api.sock", "mode": "restart"}
    ]


def test_a_new_running_configuration_starts_with_nothing_pending(running: RunningConfig) -> None:
    assert running.pending == ()
