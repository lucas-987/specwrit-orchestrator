"""`orchestrator reconcile-once`, run in the test process over fakes behind the ports."""

import asyncio
import io
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from orchestrator.adapters.engine_docker.errors import CommandFailed
from orchestrator.adapters.http.errors import PeerUnavailable
from orchestrator.adapters.tracker_jira.errors import BlockerWithoutMilestone, UnknownProject
from orchestrator.cli import main
from orchestrator.config import Config
from orchestrator.core.model.attempts import AttemptState
from orchestrator.core.model.decision import MilestonePhase, Notify, StartSession
from orchestrator.core.model.tracker_actions import IssueState, Refused
from orchestrator.core.model.values import Milestone, TicketKey
from orchestrator.core.model.workflow import TransitionKey, WorkflowState
from orchestrator.core.ports.engine import Container
from orchestrator.core.ports.runtime import Clock
from orchestrator.core.ports.tracker import TrackedMilestone
from orchestrator.reconcile.command import _abandon_session_followers
from orchestrator.reconcile.digest import snapshot_digest
from orchestrator.runtime.peers import Peers, open_peers
from support.fakes import (
    BOARD,
    STATUSES,
    CommentMade,
    FakeEngine,
    FakeTracker,
    ManualTime,
    MoveMade,
    workflow,
)
from support.json_log import written
from support.reconcile_once import (
    ALPHA,
    READY_SINCE,
    a_shell,
    a_ticket,
    config_file,
    fake_peers,
    journal,
    opened_store,
    report,
    state_dir,
    with_ready_ticket,
)
from support.records import NOW, SUBMIT, record
from support.snapshots import given


class UnreachableTracker(FakeTracker):
    async def statuses(self, project_key: str) -> list[str]:
        raise PeerUnavailable("tracker", "timeout")


def test_a_dry_run_prints_the_phase_of_each_milestone_and_each_action_with_its_rule_and_reason(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tracker = FakeTracker()
    with_ready_ticket(tracker)
    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
        a_shell(fake_peers(tracker)),
    )

    captured = capsys.readouterr()
    assert (code, captured.err) == (0, "")
    assert report(captured.out) == (
        "decision d-1 for alpha (dry run)\n"
        "milestone M1: implementing\n"
        "action ticket.start: ALPHA-10 is the first eligible ticket of M1\n"
        "action milestone.started: first session of M1\n"
    )


def test_a_dry_run_journals_the_decision_and_changes_nothing_else(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = FakeTracker()
    with_ready_ticket(tracker)
    engine = FakeEngine()
    config = config_file(tmp_path, minimal_toml)

    main(
        ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
        a_shell(fake_peers(tracker, engine)),
    )

    [entry] = journal(tmp_path)
    assert (entry.id, entry.project, entry.dry_run) == ("d-1", ALPHA, True)
    assert entry.at == datetime(2026, 10, 15, 12, 0, tzinfo=UTC)
    assert entry.decision.phases == {Milestone("M1"): MilestonePhase.IMPLEMENTING}
    assert [(a.rule, type(a)) for a in entry.decision.actions] == [
        ("ticket.start", StartSession),
        ("milestone.started", Notify),
    ]
    assert entry.snapshot_digest == snapshot_digest(
        given()
        .milestone("M1", issue="ALPHA-900")
        .ticket("ALPHA-10")
        .ready()
        .entered(datetime(2026, 10, 14, 9, 0, tzinfo=UTC))
        .build()
    )
    assert tracker.written == []
    assert (engine.started, engine.maintenance, engine.calls) == ([], [], [])
    with opened_store(tmp_path) as store:
        assert (store.attempts(ALPHA), store.holds(ALPHA), store.pause(ALPHA), store.unsent()) == (
            (),
            (),
            None,
            (),
        )


def test_a_reconcile_without_dry_run_starts_the_session_and_journals_a_real_decision(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tracker = FakeTracker()
    with_ready_ticket(tracker)
    engine = FakeEngine()
    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers(tracker, engine)),
    )

    captured = capsys.readouterr()
    assert (code, captured.err) == (0, "")
    assert report(captured.out) == (
        "decision d-1 for alpha\n"
        "milestone M1: implementing\n"
        "action ticket.start: ALPHA-10 is the first eligible ticket of M1\n"
        "action milestone.started: first session of M1\n"
    )
    [entry] = journal(tmp_path)
    assert (entry.id, entry.dry_run) == ("d-1", False)
    assert [started.container.session.text for started in engine.started] == ["ALPHA-10"]
    assert tracker.written == [
        MoveMade(TicketKey("ALPHA-10"), TransitionKey.START, sent=True),
        CommentMade(TicketKey("ALPHA-10"), "Picked up"),
    ]
    with opened_store(tmp_path) as store:
        [attempt] = store.attempts(ALPHA)
    assert (attempt.session.text, attempt.state) == ("ALPHA-10", AttemptState.RUNNING)


def test_a_peer_that_fails_while_the_decision_is_applied_leaves_it_journaled_and_exits_one(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    class DownWhenTheSessionStarts(FakeTracker):
        async def state_of(self, ticket: TicketKey) -> IssueState | Refused:
            raise PeerUnavailable("tracker", "timeout")

    tracker = DownWhenTheSessionStarts()
    with_ready_ticket(tracker)
    engine = FakeEngine()
    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers(tracker, engine)),
    )

    captured = capsys.readouterr()
    assert (code, captured.err) == (1, "tracker did not answer: timeout\n")
    assert report(captured.out) == (
        "decision d-1 for alpha\n"
        "milestone M1: implementing\n"
        "action ticket.start: ALPHA-10 is the first eligible ticket of M1\n"
        "action milestone.started: first session of M1\n"
    )
    [entry] = journal(tmp_path)
    assert (entry.id, entry.dry_run) == ("d-1", False)
    assert (tracker.written, engine.started) == ([], [])


def test_a_ticket_the_tracker_forgets_before_the_session_starts_leaves_the_decision_journaled(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    class ForgetsTheTicket(FakeTracker):
        async def state_of(self, ticket: TicketKey) -> IssueState | Refused:
            return Refused()

    tracker = ForgetsTheTicket()
    with_ready_ticket(tracker)
    engine = FakeEngine()
    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers(tracker, engine)),
    )

    captured = capsys.readouterr()
    assert (code, captured.err) == (1, "the tracker does not know ALPHA-10\n")
    assert report(captured.out) == (
        "decision d-1 for alpha\n"
        "milestone M1: implementing\n"
        "action ticket.start: ALPHA-10 is the first eligible ticket of M1\n"
        "action milestone.started: first session of M1\n"
    )
    [entry] = journal(tmp_path)
    assert (entry.id, entry.dry_run) == ("d-1", False)
    assert (tracker.written, engine.started) == ([], [])


def test_a_dry_run_prints_every_milestone_in_the_order_of_the_decision_with_all_its_actions(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tracker = FakeTracker()
    with_two_milestones(tracker)
    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
        a_shell(fake_peers(tracker)),
    )

    captured = capsys.readouterr()
    assert (code, captured.err) == (0, "")
    assert report(captured.out) == EXPECTED_TWO_MILESTONES


def with_two_milestones(tracker: FakeTracker) -> None:
    """M1 holds ALPHA-10, blocked and waiting for a human; M2 holds ALPHA-20, ready to pick."""
    tracker.add_issue(TicketKey("ALPHA-10"), "Blocked", READY_SINCE)
    tracker.add_issue(TicketKey("ALPHA-20"), "Ready", READY_SINCE)
    tracker.milestones_of = {
        "ALPHA": [
            TrackedMilestone(
                key=Milestone("M1"),
                issue=TicketKey("ALPHA-900"),
                tickets=(a_ticket("ALPHA-10", WorkflowState.NEEDS_HUMAN, "Blocked"),),
            ),
            TrackedMilestone(
                key=Milestone("M2"),
                issue=TicketKey("ALPHA-901"),
                tickets=(a_ticket("ALPHA-20", WorkflowState.READY_TO_PICK, "Ready"),),
            ),
        ]
    }


EXPECTED_TWO_MILESTONES = (
    "decision d-1 for alpha (dry run)\n"
    "milestone M1: awaiting_human\n"
    "milestone M2: implementing\n"
    "action milestone.awaiting_human: M1 waits for the human: ALPHA-10 needs_human\n"
    "action ticket.start: ALPHA-20 is the first eligible ticket of M2\n"
    "action milestone.started: first session of M2\n"
)


def beta(enabled: bool = True) -> str:
    return (
        f'[projects.beta]\ntracker_key = "BETA"\nenabled = {str(enabled).lower()}\n'
        'repositories = ["beta"]\n'
        '[projects.beta.runner.profiles.work]\nimage = "agent-runner"\n'
        '[projects.beta.runner.situations]\nstart_ticket = "work"\n'
        'resume_ticket = "work"\naddress_review = "work"\npublish_milestone = "work"\n'
    )


def test_the_tracker_mapping_is_checked_for_the_project_alone(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = FakeTracker()
    config = config_file(tmp_path, minimal_toml, extra=beta())

    main(
        ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
        a_shell(fake_peers(tracker)),
    )

    assert tracker.read == ["ALPHA"]


def test_a_project_with_no_milestone_prints_that_nothing_is_decided(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
        a_shell(fake_peers()),
    )

    assert code == 0
    assert report(capsys.readouterr().out) == "decision d-1 for alpha (dry run)\nno action\n"


def test_reconcile_once_writes_its_log_as_json_lines_on_standard_output(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml)

    main(
        ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
        a_shell(fake_peers()),
    )

    out = capsys.readouterr().out
    log = io.StringIO(
        "".join(line for line in out.splitlines(keepends=True) if line.startswith("{"))
    )
    [line] = written(log)
    assert {k: v for k, v in line.items() if k != "ts"} == {
        "level": "info",
        "event": "decision.journaled",
        "msg": "decision.journaled",
        "project": "alpha",
        "decision_id": "d-1",
        "dry_run": True,
    }
    assert report(out) == "decision d-1 for alpha (dry run)\nno action\n"


def test_reconcile_once_drops_the_records_below_the_configured_level(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml, extra='[logs]\nlevel = "warning"\n')

    main(
        ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
        a_shell(fake_peers()),
    )

    assert capsys.readouterr().out == "decision d-1 for alpha (dry run)\nno action\n"


def test_the_decision_id_is_logged(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    config = config_file(tmp_path, minimal_toml)

    with caplog.at_level(logging.INFO, logger="orchestrator.reconcile"):
        main(
            ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
            a_shell(fake_peers()),
        )

    [record] = [r for r in caplog.records if r.name.startswith("orchestrator.reconcile")]
    fields = record.__dict__
    assert (
        record.getMessage(),
        fields["event"],
        fields["project"],
        fields["decision_id"],
        fields["dry_run"],
    ) == ("decision.journaled", "decision.journaled", "alpha", "d-1", True)


def test_the_configuration_is_read_from_the_user_configuration_directory_by_default(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path / "xdg" / "orchestrator"
    directory.mkdir(parents=True)
    config_file(tmp_path, minimal_toml, at=directory / "config.toml")

    code = main(
        ["reconcile-once", "--project", "alpha", "--dry-run"],
        a_shell(fake_peers(), environ={"XDG_CONFIG_HOME": str(tmp_path / "xdg")}),
    )

    assert (code, report(capsys.readouterr().out)) == (
        0,
        "decision d-1 for alpha (dry run)\nno action\n",
    )


def test_an_unknown_project_exits_two_and_names_it(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "gamma", "--config", str(config)],
        a_shell(fake_peers()),
    )

    captured = capsys.readouterr()
    assert (code, captured.out, captured.err) == (2, "", "unknown project: gamma\n")
    assert not state_dir(tmp_path).exists()


def test_a_disabled_project_exits_two_and_names_it(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml, extra=beta(enabled=False))

    code = main(
        ["reconcile-once", "--project", "beta", "--config", str(config)],
        a_shell(fake_peers()),
    )

    captured = capsys.readouterr()
    assert (code, captured.out, captured.err) == (2, "", "disabled project: beta\n")


def test_a_missing_project_argument_is_a_usage_error(
    tmp_path: Path,
    minimal_toml: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "200")  # argparse wraps its usage line at the terminal's width
    config = config_file(tmp_path, minimal_toml)

    with pytest.raises(SystemExit) as exited:
        main(["reconcile-once", "--config", str(config)], a_shell(fake_peers()))

    assert exited.value.code == 2
    assert capsys.readouterr().err == (
        "usage: orchestrator reconcile-once [-h] --project PROJECT [--dry-run] [--config PATH]\n"
        "orchestrator reconcile-once: error: the following arguments are required: --project\n"
    )


def test_an_invalid_configuration_exits_one_and_lists_its_problems(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml, extra='[reconcile]\ninterval = "10s"\n')

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers()),
    )

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert captured.err == (
        "reconcile.interval: out of range: 10s is outside the range 30s to 1h\n"
    )


def test_a_missing_configuration_file_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    absent = tmp_path / "absent.toml"

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(absent)],
        a_shell(fake_peers()),
    )

    captured = capsys.readouterr()
    assert (code, captured.out) == (2, "")
    assert captured.err == (
        f"(file): unreadable file: cannot read {absent}: No such file or directory\n"
    )


def test_a_tracker_that_does_not_answer_the_mapping_check_exits_one_and_names_it(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers(UnreachableTracker())),
    )

    captured = capsys.readouterr()
    assert (code, captured.out, captured.err) == (1, "", "tracker did not answer: timeout\n")
    assert not state_dir(tmp_path).exists()


def test_a_tracker_that_does_not_know_the_project_exits_one_with_its_message(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    class UnknownToTracker(FakeTracker):
        async def statuses(self, project_key: str) -> list[str]:
            raise UnknownProject(project_key, [])

    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers(UnknownToTracker())),
    )

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert captured.err == (
        'project "ALPHA" is unknown to the tracker or not visible to the service account\n'
    )


def test_transitions_the_tracker_withholds_are_reported_on_stderr_and_the_run_goes_on(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tracker = FakeTracker(projects={"ALPHA": workflow(transitions=None)})
    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
        a_shell(fake_peers(tracker)),
    )

    captured = capsys.readouterr()
    assert (code, report(captured.out)) == (0, "decision d-1 for alpha (dry run)\nno action\n")
    assert captured.err == (
        "transitions of alpha not checked: the service account cannot read the workflow\n"
    )


def test_a_mapping_the_tracker_refuses_exits_one_and_prints_every_problem(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tracker = FakeTracker(
        projects={
            "ALPHA": workflow(
                statuses=[status for status in STATUSES if status != "Ready"],
                transitions=BOARD,
                issue_types=("Epic",),
            )
        }
    )
    engine = FakeEngine()
    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers(tracker, engine)),
    )

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert captured.err == (
        'tracker.states.ready_to_pick: unknown reference: "Ready" does not exist in "ALPHA"\n'
        'tracker.model.ticket_issue_type: unknown reference: "Task" does not exist in "ALPHA"\n'
    )
    assert not state_dir(tmp_path).exists()
    assert (engine.started, engine.calls) == ([], [])


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (
            PeerUnavailable("tracker", "timeout"),
            "observation of alpha failed: tracker did not answer: timeout",
        ),
        (
            BlockerWithoutMilestone("ALPHA-5"),
            'blocker "ALPHA-5" is in no milestone the tracker lists, or is not visible to the '
            "service account",
        ),
    ],
    ids=["tracker-unavailable", "blocker-without-milestone"],
)
def test_a_peer_that_fails_the_observation_exits_one_and_journals_nothing(
    tmp_path: Path,
    minimal_toml: str,
    capsys: pytest.CaptureFixture[str],
    failure: Exception,
    message: str,
) -> None:
    class FailingMilestones(FakeTracker):
        async def milestones(self, project_key: str) -> list[TrackedMilestone]:
            raise failure

    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers(FailingMilestones())),
    )

    captured = capsys.readouterr()
    assert (code, captured.out, captured.err) == (1, "", message + "\n")
    assert journal(tmp_path) == ()


def test_missing_credentials_exit_one_naming_the_variables_and_never_their_values(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml)
    shell = replace(
        a_shell(fake_peers()), connect=open_peers, environ={"GITHUB_TOKEN": "gh-secret"}
    )

    code = main(["reconcile-once", "--project", "alpha", "--config", str(config)], shell)

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert captured.err == (
        "tracker credentials missing from the environment: JIRA_EMAIL, JIRA_TOKEN\n"
    )


def test_a_missing_code_host_token_exits_one_naming_the_variable(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml)
    shell = replace(
        a_shell(fake_peers()),
        connect=open_peers,
        environ={"JIRA_EMAIL": "bot@example.org", "JIRA_TOKEN": "jira-secret"},
    )

    code = main(["reconcile-once", "--project", "alpha", "--config", str(config)], shell)

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert captured.err == "code host token missing from the environment: GITHUB_TOKEN\n"


def test_a_store_that_cannot_be_opened_exits_one(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml)
    state_dir(tmp_path).write_text("not a directory", encoding="utf-8")

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers()),
    )

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert captured.err == (
        f"cannot open the store {state_dir(tmp_path) / 'orchestrator.db'}: "
        f"[Errno 17] File exists: '{state_dir(tmp_path)}'\n"
    )


def test_a_container_engine_that_fails_the_observation_exits_one_with_its_message(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    class DeniedEngine(FakeEngine):
        async def containers(self) -> list[Container]:
            raise CommandFailed("ps", 1, "permission denied")

    config = config_file(tmp_path, minimal_toml)

    code = main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers(engine=DeniedEngine())),
    )

    captured = capsys.readouterr()
    assert (code, captured.out, captured.err) == (
        1,
        "",
        "docker ps failed with exit code 1: permission denied\n",
    )
    assert journal(tmp_path) == ()


def test_a_project_is_degraded_while_a_container_it_requires_is_not_running(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    tracker = FakeTracker()
    with_ready_ticket(tracker)
    config = config_file(
        tmp_path, minimal_toml, extra='[preconditions]\ncontainers = ["registry"]\n'
    )

    code = main(
        ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
        a_shell(fake_peers(tracker)),
    )

    assert code == 0
    assert report(capsys.readouterr().out) == (
        "decision d-1 for alpha (dry run)\n"
        "milestone M1: implementing\n"
        "action project.degraded: precondition failed: registry\n"
    )


def a_delivered_ticket_owing_its_move(tmp_path: Path, tracker: FakeTracker) -> None:
    """ALPHA-10 is being worked and its delivered attempt still owes the move `submit`."""
    key = TicketKey("ALPHA-10")
    tracker.add_issue(key, "In Progress", READY_SINCE)
    tracker.milestones_of = {
        "ALPHA": [
            TrackedMilestone(
                key=Milestone("M1"),
                issue=TicketKey("ALPHA-900"),
                tickets=(a_ticket("ALPHA-10", WorkflowState.BEING_WORKED, "In Progress"),),
            )
        ]
    }
    with opened_store(tmp_path) as store:
        store.save_attempt(
            ALPHA, replace(record(state=AttemptState.DELIVERED, pending=(SUBMIT,)), ended_at=NOW)
        )


def test_a_reconcile_without_dry_run_makes_the_move_a_delivered_attempt_still_owes(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = FakeTracker()
    a_delivered_ticket_owing_its_move(tmp_path, tracker)
    config = config_file(tmp_path, minimal_toml)

    main(
        ["reconcile-once", "--project", "alpha", "--config", str(config)],
        a_shell(fake_peers(tracker)),
    )

    assert tracker.written == [MoveMade(TicketKey("ALPHA-10"), TransitionKey.SUBMIT, sent=True)]


def test_a_dry_run_leaves_the_move_a_delivered_attempt_owes_to_the_next_reconcile(
    tmp_path: Path, minimal_toml: str
) -> None:
    tracker = FakeTracker()
    a_delivered_ticket_owing_its_move(tmp_path, tracker)
    config = config_file(tmp_path, minimal_toml)

    main(
        ["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)],
        a_shell(fake_peers(tracker)),
    )

    assert tracker.written == []
    with opened_store(tmp_path) as store:
        [attempt] = store.attempts(ALPHA)
    assert attempt.pending_tracker_actions == (SUBMIT,)


def test_the_peers_are_connected_for_the_project_with_the_environment_and_the_clock(
    tmp_path: Path, minimal_toml: str
) -> None:
    seen: list[tuple[str, Mapping[str, str], Clock]] = []
    clock = ManualTime()
    peers = fake_peers()

    @asynccontextmanager
    async def connect(
        config: Config, project: str, environ: Mapping[str, str], clock: Clock
    ) -> AsyncIterator[Peers]:
        seen.append((project, environ, clock))
        yield peers

    shell = replace(a_shell(peers, clock=clock, environ={"JIRA_TOKEN": "t"}), connect=connect)
    config = config_file(tmp_path, minimal_toml)

    main(["reconcile-once", "--project", "alpha", "--dry-run", "--config", str(config)], shell)

    assert seen == [("alpha", {"JIRA_TOKEN": "t"}, clock)]


@pytest.mark.parametrize(
    "xdg", [{}, {"XDG_CONFIG_HOME": "relative/dir"}], ids=["unset", "relative"]
)
def test_the_configuration_is_read_from_dot_config_in_the_home_directory_without_an_absolute_xdg(
    tmp_path: Path,
    minimal_toml: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    xdg: dict[str, str],
) -> None:
    directory = tmp_path / "home" / ".config" / "orchestrator"
    directory.mkdir(parents=True)
    config_file(tmp_path, minimal_toml, at=directory / "config.toml")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    code = main(
        ["reconcile-once", "--project", "alpha", "--dry-run"], a_shell(fake_peers(), environ=xdg)
    )

    assert (code, report(capsys.readouterr().out)) == (
        0,
        "decision d-1 for alpha (dry run)\nno action\n",
    )


async def test_the_followers_of_sessions_have_finished_cancelling_when_they_are_abandoned() -> None:
    cleaned: list[str] = []

    async def follower() -> None:
        try:
            await asyncio.sleep(3600)
        finally:
            await asyncio.sleep(0)
            cleaned.append("done")

    task = asyncio.create_task(follower())
    await asyncio.sleep(0)

    await _abandon_session_followers()

    assert (cleaned, task.cancelled()) == (["done"], True)
