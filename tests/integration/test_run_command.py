"""`orchestrator run`, called in the test process."""

import json
import os
import signal
import threading
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.adapters.store_sqlite import StoreError
from orchestrator.cli import main
from orchestrator.daemon.service import watchdog_interval
from support.daemon import FakeService
from support.fakes import FakeEngine, FakeTracker
from support.reconcile_once import a_shell, config_file, fake_peers, journal


def test_a_missing_configuration_file_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    absent = tmp_path / "absent.toml"

    code = main(["run", "--config", str(absent)], a_shell(fake_peers()), FakeService())

    captured = capsys.readouterr()
    assert (code, captured.out) == (2, "")
    assert captured.err == (
        f"(file): unreadable file: cannot read {absent}: No such file or directory\n"
    )


def test_an_invalid_configuration_file_exits_one_and_lists_its_problems(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(tmp_path, minimal_toml, '[reconcile]\ninterval = "10s"\n')

    code = main(["run", "--config", str(config)], a_shell(fake_peers()), FakeService())

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert captured.err == "reconcile.interval: out of range: 10s is outside the range 30s to 1h\n"


def test_the_configuration_is_read_from_the_user_configuration_directory_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shell = a_shell(fake_peers(), environ={"XDG_CONFIG_HOME": str(tmp_path / "xdg")})

    code = main(["run"], shell, FakeService())

    absent = tmp_path / "xdg" / "orchestrator" / "config.toml"
    assert (code, capsys.readouterr().err) == (
        2,
        f"(file): unreadable file: cannot read {absent}: No such file or directory\n",
    )


def test_a_store_that_cannot_be_opened_exits_one(
    tmp_path: Path,
    minimal_toml: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_open(state_dir: Path) -> None:
        raise StoreError("cannot open the store: database unavailable")

    monkeypatch.setattr("orchestrator.daemon.daemon.open_store", fail_open)
    config = config_file(tmp_path, minimal_toml)
    service = FakeService()

    code = main(["run", "--config", str(config)], a_shell(fake_peers()), service)

    captured = capsys.readouterr()
    assert (code, captured.out, captured.err, service.calls) == (
        1,
        "",
        "cannot open the store: database unavailable\n",
        [],
    )


def test_sessions_that_cannot_be_adopted_exit_one_before_the_daemon_is_ready(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(
        tmp_path, minimal_toml, extra=f'[api]\nsocket = "{tmp_path / "api.sock"}"\n'
    )
    service = FakeService()
    shell = a_shell(fake_peers(engine=FakeEngine(unreachable=True)))

    code = main(["run", "--config", str(config)], shell, service)

    captured = capsys.readouterr()
    assert (code, captured.out, captured.err, service.calls) == (
        1,
        "",
        "adoption failed: the fake engine does not answer\n",
        ["STOPPING=1"],
    )


def test_the_daemon_runs_until_it_is_told_to_stop_and_logs_in_json(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = config_file(
        tmp_path, minimal_toml, extra=f'[api]\nsocket = "{tmp_path / "api.sock"}"\n'
    )
    service = FakeService()
    stopper = threading.Thread(target=stop_after_the_first_decision, args=(tmp_path,))
    stopper.start()

    code = main(["run", "--config", str(config)], a_shell(fake_peers(FakeTracker())), service)

    stopper.join()
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert code == 0
    assert [line["event"] for line in lines if line["event"].startswith("daemon.")] == [
        "daemon.started",
        "daemon.stopping",
    ]
    assert (service.calls[0], service.calls[-1]) == ("READY=1", "STOPPING=1")


def stop_after_the_first_decision(tmp_path: Path) -> None:
    """Sends `SIGTERM` to the process once a reconcile has journaled its decision."""
    while not (tmp_path / "state").exists() or not journal(tmp_path):
        threading.Event().wait(0.005)
    os.kill(os.getpid(), signal.SIGTERM)


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        pytest.param({}, 10, id="no watchdog set"),
        pytest.param({"WATCHDOG_USEC": "30000000"}, 15, id="half the manager's timeout"),
        pytest.param({"WATCHDOG_USEC": "1500000"}, 0.75, id="a fraction of a second"),
        pytest.param({"WATCHDOG_USEC": "0"}, 10, id="a zero timeout is no watchdog"),
        pytest.param({"WATCHDOG_USEC": "1"}, 10, id="a timeout too short to halve"),
        pytest.param({"WATCHDOG_USEC": "2"}, 0.000001, id="the shortest timeout that halves"),
        pytest.param({"WATCHDOG_USEC": "soon"}, 10, id="a value that is no number"),
    ],
)
def test_the_watchdog_is_notified_at_half_the_timeout_the_manager_gave(
    environ: dict[str, str], expected: float
) -> None:
    assert watchdog_interval(environ) == timedelta(seconds=expected)


def test_missing_socket_directory_is_reported(
    tmp_path: Path, minimal_toml: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "missing" / "api.sock"
    config = config_file(tmp_path, minimal_toml, extra=f'[api]\nsocket = "{path}"\n')
    result = main(["run", "--config", str(config)], a_shell(fake_peers()), FakeService())
    captured = capsys.readouterr()
    assert (result, captured.out, captured.err) == (
        1,
        "",
        f"cannot open API socket {path}: No such file or directory\n",
    )
