import asyncio
import logging
import stat
from datetime import timedelta
from pathlib import Path

import pytest

from orchestrator.adapters.engine_docker.cli import Completed, DockerCli
from orchestrator.core.ports.engine import EngineUnavailable


def fake_docker(tmp_path: Path, script: str) -> str:
    path = tmp_path / "docker"
    path.write_text("#!/bin/sh\n" + script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


async def test_a_call_answers_the_exit_code_and_both_outputs(tmp_path: Path) -> None:
    cli = DockerCli(fake_docker(tmp_path, 'echo "out $1 $2"; echo "err" >&2; exit 3'))

    result = await cli.run(["ps", "two words"], timeout=timedelta(seconds=10))

    assert result == Completed(code=3, stdout="out ps two words\n", stderr="err\n")


async def test_the_arguments_reach_the_program_one_per_element_with_no_shell(
    tmp_path: Path,
) -> None:
    cli = DockerCli(fake_docker(tmp_path, 'for a in "$@"; do echo "[$a]"; done'))

    result = await cli.run(["a b", "$(echo injected)", ";", "*"], timeout=timedelta(seconds=10))

    assert result.stdout == "[a b]\n[$(echo injected)]\n[;]\n[*]\n"


async def test_the_environment_given_reaches_the_program(tmp_path: Path) -> None:
    cli = DockerCli(
        fake_docker(tmp_path, 'echo "$DOCKER_HOST"'), environ={"DOCKER_HOST": "unix:///nowhere"}
    )

    result = await cli.run([], timeout=timedelta(seconds=10))

    assert result.stdout == "unix:///nowhere\n"


async def test_the_environment_of_the_process_is_inherited_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DOCKER_HOST", "unix:///inherited")
    cli = DockerCli(fake_docker(tmp_path, 'echo "$DOCKER_HOST"'))

    result = await cli.run([], timeout=timedelta(seconds=10))

    assert result.stdout == "unix:///inherited\n"


async def test_a_call_that_outlasts_its_timeout_is_killed_and_reports_no_answer(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "survivor"
    cli = DockerCli(fake_docker(tmp_path, f"sleep 1; touch {marker}"))

    with pytest.raises(EngineUnavailable) as caught:
        await cli.run(["ps"], timeout=timedelta(milliseconds=200))

    assert str(caught.value) == "docker ps did not answer within 0.2 s"
    await asyncio.sleep(1.3)
    assert not marker.exists()


async def test_a_program_that_cannot_be_run_reports_no_answer(tmp_path: Path) -> None:
    cli = DockerCli(str(tmp_path / "absent"))

    with pytest.raises(EngineUnavailable) as caught:
        await cli.run(["ps"], timeout=timedelta(seconds=10))

    assert str(caught.value) == f"cannot run {tmp_path / 'absent'}: no such file or directory"


async def test_a_cancelled_call_kills_the_program(tmp_path: Path) -> None:
    marker = tmp_path / "survivor"
    cli = DockerCli(fake_docker(tmp_path, f"sleep 1; touch {marker}"))
    call = asyncio.create_task(cli.run(["ps"], timeout=timedelta(seconds=10)))
    await asyncio.sleep(0.2)

    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    await asyncio.sleep(1.3)
    assert not marker.exists()


async def test_the_argument_list_of_a_call_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    binary = fake_docker(tmp_path, "exit 0")
    cli = DockerCli(binary)

    with caplog.at_level(logging.INFO):
        await cli.run(["rm", "runner-ALPHA-10"], timeout=timedelta(seconds=10))

    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.INFO, f"docker call: {[binary, 'rm', 'runner-ALPHA-10']}")
    ]
