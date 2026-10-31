"""A recorded session, run by the daemon against fakes, is measured and served over the socket."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from support.daemon import events
from support.recorded_run import TICKET_URL, get, run_until_answered, until_collected

# The figures of the `result` line of the recorded `delivered` session, the only line that
# carries them.
RECORDED_TOTALS = {
    "attempts": 1,
    "attempts_by_situation": {
        "start_ticket": 1,
        "resume_ticket": 0,
        "address_review": 0,
        "publish_milestone": 0,
    },
    "input_tokens": {"total": 66, "unreported": 0},
    "output_tokens": {"total": 19375, "unreported": 0},
    "cache_read_tokens": {"total": 1964908, "unreported": 0},
    "cache_creation_tokens": {"total": 78497, "unreported": 0},
    "cost": {"total": 3.5632703999999986, "unreported": 0},
    "turns": {"total": 49, "unreported": 0},
    "api_time_seconds": {"total": 768.663, "unreported": 0},
    # The clock of the daemon does not move, so the session lasted no time.
    "wall_time_seconds": {"total": 0.0, "unreported": 0},
    "build_count": {"total": 29, "unreported": 0},
}


def wanted(totals: dict[str, object]) -> dict[str, object]:
    """The totals the test pins. The outcomes are left out: they are settled by the reconcile that
    follows the collection, which the test does not wait for, and they come from the attempt's
    result, not from the recorded figures this test is about."""
    return {name: totals[name] for name in RECORDED_TOTALS}


def test_the_totals_of_a_recorded_ticket_are_served_over_the_socket(
    tmp_path: Path, minimal_toml: str, caplog: pytest.LogCaptureFixture
) -> None:
    body, code = run_until_answered(
        tmp_path,
        minimal_toml,
        lambda socket: until_collected(lambda: get(socket, TICKET_URL)[1]),
    )

    parsed = json.loads(
        (tmp_path / "state" / "sessions" / "ALPHA-10-a1" / "parsed.json").read_text("utf-8")
    )
    assert code == 0
    assert body["ticket"] == "ALPHA-10"
    assert wanted(body["totals"]) == RECORDED_TOTALS
    assert body["totals"]["build_time_seconds"] == {"total": 780.9780000000001, "unreported": 0}
    assert parsed["usage"] == {
        "input_tokens": 66,
        "output_tokens": 19375,
        "cache_read_tokens": 1964908,
        "cache_creation_tokens": 78497,
        "turns": 49,
        "cost": 3.5632703999999986,
    }
    assert (parsed["api_time_s"], parsed["partial"], parsed["skipped_lines"]) == (768.663, False, 0)
    assert len(parsed["builds"]) == 29
    assert events(caplog, "session.parsed") == [
        {
            "level": "info",
            "event": "session.parsed",
            "project": "alpha",
            "session": "ALPHA-10",
            "attempt": "1",
            "format": "claude-stream-json",
            "partial": False,
            "skipped_lines": 0,
        }
    ]


@pytest.mark.skipif(shutil.which("curl") is None, reason="curl is not installed")
def test_curl_over_the_socket_answers_the_totals_of_a_recorded_ticket(
    tmp_path: Path, minimal_toml: str
) -> None:
    def curl(socket: Path) -> Any:
        def fetch() -> object:
            run = subprocess.run(
                ["curl", "-s", "--unix-socket", str(socket), f"localhost{TICKET_URL}"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            return json.loads(run.stdout) if run.stdout else None

        return until_collected(fetch)

    body, code = run_until_answered(tmp_path, minimal_toml, curl)

    assert code == 0
    assert body["ticket"] == "ALPHA-10"
    assert wanted(body["totals"]) == RECORDED_TOTALS
