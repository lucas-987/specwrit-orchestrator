"""`orchestrator run` over fakes whose runner replays a recorded session, queried for the metrics
of the ticket it worked on through the API socket."""

import json
import os
import signal
import socket
import threading
from collections.abc import Callable
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

from orchestrator.cli import main
from support.daemon import FakeService
from support.fakes import FakeEngine, FakeTracker
from support.reconcile_once import a_shell, config_file, fake_peers, with_ready_ticket
from support.recordings import recording

# The recorded session is the one of another ticket: the metrics do not depend on the key it
# mentions, so it is replayed for this fake ticket.
TICKET = "ALPHA-10"
TICKET_URL = f"/v1/metrics/tickets/{TICKET}"
# The profile reads the recording as the real runner's output, and the builds are the ones
# the recorded project's patterns find.
EXTRA = """
[projects.alpha.runner.profiles.work]
output_format = "claude-stream-json"

[projects.alpha.metrics]
build_patterns = ['\\bpytest\\b', '\\bruff check\\b']
"""


class UnixConnection(HTTPConnection):
    def __init__(self, path: Path) -> None:
        super().__init__("localhost", timeout=5)
        self._path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(5)
        self.sock.connect(self._path)


def get(path: Path, url: str) -> tuple[int, Any]:
    """Status and JSON body of a GET sent over the socket at `path`."""
    connection = UnixConnection(path)
    try:
        connection.request("GET", url)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def until_collected(fetch: Callable[[], Any]) -> Any:
    """The answer of `fetch` (the ticket's metrics) as soon as the session has been collected,
    which is when its figures are no longer unreported."""
    body = None
    for _ in range(500):
        try:
            body = fetch()
        except OSError:
            body = None
        # An error body has no totals: it counts as not collected yet.
        totals = (body or {}).get("totals") or {}
        if (totals.get("turns") or {}).get("total") is not None:
            return body
        threading.Event().wait(0.01)
    raise AssertionError(f"the session was not collected, the last answer was {body}")


def run_until_answered(
    tmp_path: Path, minimal_toml: str, ask: Callable[[Path], Any]
) -> tuple[Any, int]:
    """Runs the daemon on the recorded `delivered` session of a ready ticket until `ask(socket)`
    returns, then stops it. Gives what `ask` returned and the exit code of the daemon."""
    path = tmp_path / "api.sock"
    config = config_file(tmp_path, minimal_toml, EXTRA, socket=path)
    tracker = FakeTracker()
    with_ready_ticket(tracker)
    engine = FakeEngine(output=recording("delivered"))
    answers: list[Any] = []
    failures: list[BaseException] = []
    returned = threading.Event()

    def asker() -> None:
        try:
            answers.append(ask(path))
        except BaseException as error:
            failures.append(error)
        finally:
            # The signal stops the daemon, so it is sent only to a daemon that is running: the
            # default action of SIGTERM would otherwise end the test process itself.
            for _ in range(500):
                if path.exists() or returned.is_set():
                    break
                threading.Event().wait(0.01)
            if not returned.is_set() and path.exists():
                os.kill(os.getpid(), signal.SIGTERM)

    thread = threading.Thread(target=asker)
    thread.start()
    try:
        code = main(
            ["run", "--config", str(config)],
            a_shell(fake_peers(tracker, engine), engine=engine),
            FakeService(),
        )
    finally:
        returned.set()
    thread.join()
    if failures:
        raise failures[0]
    return answers[0], code
