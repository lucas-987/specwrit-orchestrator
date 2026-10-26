"""A real container engine for the `slow` tests: its reachability gate and the test image."""

import json
import shutil
import subprocess
import time
import uuid
from collections.abc import Mapping
from typing import NoReturn

import pytest

from orchestrator.core.model.values import SessionId

# CI sets it so that a missing engine fails the run instead of skipping the tests.
REQUIRE_VARIABLE = "REQUIRE_SLOW_TESTS"

IMAGE = "specwrit-orchestrator-test-runner:1"

# Pinned by digest: the image behaves the same whenever the tag moves.
BASE_IMAGE = "alpine:3.20@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc"

# Without arguments it prints three lines and exits with $EXIT_CODE (0 when unset); with
# arguments it runs them, so a test can ask for a container that sleeps or ignores SIGTERM.
ENTRYPOINT = (
    'if [ "$#" -gt 0 ]; then exec "$@"; fi; '
    "echo line one; echo line two; echo line three; "
    'exit "${EXIT_CODE:-0}"'
)
DOCKERFILE = f"FROM {BASE_IMAGE}\nENTRYPOINT {json.dumps(['/bin/sh', '-c', ENTRYPOINT, 'entry'])}\n"


def unreachable_engine(environ: Mapping[str, str]) -> NoReturn:
    reason = "no container engine is reachable"
    if environ.get(REQUIRE_VARIABLE):
        pytest.fail(f"{reason}, and {REQUIRE_VARIABLE} forbids skipping the slow tests")
    pytest.skip(reason)


def docker(*args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def names_left(session: SessionId | str, *, within: float = 10) -> str:
    """The names of the containers of the session still known to the engine, one per line.
    The engine removes a `--rm` container after `docker stop` has returned, so the answer is
    read once the list is empty or `within` seconds have passed, whichever comes first."""
    deadline = time.monotonic() + within
    while True:
        left = docker("ps", "-a", "--filter", f"name=-{session}", "--format", "{{.Names}}").stdout
        if left == "" or time.monotonic() >= deadline:
            return left


def engine_answers() -> bool:
    return shutil.which("docker") is not None and docker("info", timeout=15).returncode == 0


def build_image() -> str:
    built = subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE, "-"],
        input=DOCKERFILE,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    return IMAGE


SERVER_IMAGE = "specwrit-orchestrator-test-server:1"

# A server that answers on port 8080 only after a delay (DELAY seconds), like a sidecar that
# takes time to be ready.
SERVER_DOCKERFILE = (
    f"FROM {BASE_IMAGE}\n"
    + 'ENTRYPOINT ["/bin/sh", "-c", "sleep ${DELAY:-3}; while true; do nc -l -p 8080; done"]\n'
)


def build_server_image() -> str:
    built = subprocess.run(
        ["docker", "build", "-q", "-t", SERVER_IMAGE, "-"],
        input=SERVER_DOCKERFILE,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    return SERVER_IMAGE


def unique_session() -> str:
    return f"SWO35-{uuid.uuid4().hex[:8]}"


def exit_code_of(name: str) -> int:
    inspected = docker("inspect", "--format", "{{.State.ExitCode}}", name)
    assert inspected.returncode == 0, inspected.stderr
    return int(inspected.stdout)
