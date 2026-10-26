import asyncio
import logging
import os
import stat
import time
from datetime import timedelta
from pathlib import Path
from typing import NoReturn

import pytest

from orchestrator.adapters.engine_docker.cli import Completed, DockerCli, _kill
from orchestrator.adapters.engine_docker.errors import CommandFailed
from orchestrator.core.ports.engine import EngineUnavailable


def fake_docker(tmp_path: Path, script: str) -> str:
    path = tmp_path / "docker"
    path.write_text("#!/bin/sh\n" + script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


async def written(path: Path) -> None:
    deadline = time.monotonic() + 10
    while not (path.exists() and path.read_text().endswith("\n")):
        assert time.monotonic() < deadline, f"{path} was never written"
        await asyncio.sleep(0.01)


def assert_gone(pid: int) -> None:
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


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
    pid_file = tmp_path / "pid"
    cli = DockerCli(fake_docker(tmp_path, f"echo $$ > {pid_file}; exec sleep 30"))

    with pytest.raises(EngineUnavailable) as caught:
        await cli.run(["ps"], timeout=timedelta(seconds=1))

    assert str(caught.value) == "docker ps did not answer within 1 s"
    assert_gone(int(pid_file.read_text()))


async def test_a_program_that_cannot_be_run_reports_no_answer(tmp_path: Path) -> None:
    cli = DockerCli(str(tmp_path / "absent"))

    with pytest.raises(EngineUnavailable) as caught:
        await cli.run(["ps"], timeout=timedelta(seconds=10))

    assert str(caught.value) == f"cannot run {tmp_path / 'absent'}: no such file or directory"


async def test_a_cancelled_call_kills_the_program(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    cli = DockerCli(fake_docker(tmp_path, f"echo $$ > {pid_file}; exec sleep 30"))
    call = asyncio.create_task(cli.run(["ps"], timeout=timedelta(seconds=30)))
    await written(pid_file)

    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert_gone(int(pid_file.read_text()))


async def test_the_output_is_decoded_as_utf8_and_an_invalid_byte_is_replaced(
    tmp_path: Path,
) -> None:
    cli = DockerCli(
        fake_docker(tmp_path, "printf 'caf\\303\\251 \\377\\n'; printf '\\377 err' >&2")
    )

    result = await cli.run([], timeout=timedelta(seconds=10))

    assert result == Completed(code=0, stdout="caf\u00e9 \ufffd\n", stderr="\ufffd err")


async def test_the_program_has_no_input_to_wait_for(tmp_path: Path) -> None:
    """An inherited standard input that never closes would hang `cat` until the timeout."""
    # Pytest's default capture already points fd 0 at an empty input, which would hide an
    # inherited stdin; the swap makes fd 0 an open pipe that never delivers data nor EOF.
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        cli = DockerCli(fake_docker(tmp_path, "cat; echo done"))

        result = await cli.run([], timeout=timedelta(seconds=5))
    finally:
        os.dup2(saved, 0)
        for descriptor in (saved, read_end, write_end):
            os.close(descriptor)

    assert result == Completed(code=0, stdout="done\n", stderr="")


async def test_the_docker_program_of_the_path_is_run_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_docker(tmp_path, "echo found on the path")
    monkeypatch.setenv("PATH", str(tmp_path))

    result = await DockerCli().run([], timeout=timedelta(seconds=10))

    assert result.stdout == "found on the path\n"


async def test_an_error_with_no_description_is_reported_by_its_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refuse(*args: object, **kwargs: object) -> NoReturn:
        raise OSError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse)

    with pytest.raises(EngineUnavailable) as caught:
        await DockerCli("docker").run(["ps"], timeout=timedelta(seconds=10))

    assert str(caught.value) == "cannot run docker: oserror"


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


@pytest.mark.parametrize(
    ("args", "shown"),
    [
        (["run", "-e", "TOKEN=s3cret", "img"], ["run", "-e", "TOKEN=<hidden>", "img"]),
        (
            ["run", "-e", "A=b=c", "-e", "B=", "img"],
            ["run", "-e", "A=<hidden>", "-e", "B=<hidden>", "img"],
        ),
        (["run", "-e", "INHERITED", "img"], ["run", "-e", "INHERITED", "img"]),
        (["run", "-e", "TOKEN=s3cret"], ["run", "-e", "TOKEN=<hidden>"]),
        (["run", "img", "-e"], ["run", "img", "-e"]),
        (
            ["run", "--env-file", "/x/env", "-v", "a=b:/c"],
            ["run", "--env-file", "/x/env", "-v", "a=b:/c"],
        ),
    ],
    ids=[
        "one value",
        "several, with equal signs",
        "inherited name",
        "last entry",
        "trailing flag",
        "other flags",
    ],
)
async def test_the_value_of_an_environment_entry_is_not_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, args: list[str], shown: list[str]
) -> None:
    binary = fake_docker(tmp_path, "exit 0")

    with caplog.at_level(logging.INFO):
        await DockerCli(binary).run(args, timeout=timedelta(seconds=10))

    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.INFO, f"docker call: {[binary, *shown]}")
    ]


async def lines_of(cli: DockerCli, args: list[str]) -> list[str]:
    return [line async for line in cli.stream(args)]


async def test_a_stream_answers_each_line_of_both_outputs_without_its_newline(
    tmp_path: Path,
) -> None:
    script = "echo out one; sleep 0.2; echo err two >&2; sleep 0.2; echo out three"
    cli = DockerCli(fake_docker(tmp_path, script))

    assert await lines_of(cli, ["logs"]) == ["out one", "err two", "out three"]


async def test_a_stream_answers_a_last_line_that_has_no_newline(tmp_path: Path) -> None:
    cli = DockerCli(fake_docker(tmp_path, "printf 'first\\nlast'"))

    assert await lines_of(cli, ["logs"]) == ["first", "last"]


async def test_a_stream_of_no_output_answers_no_line(tmp_path: Path) -> None:
    cli = DockerCli(fake_docker(tmp_path, "exit 0"))

    assert await lines_of(cli, ["logs"]) == []


async def test_a_stream_keeps_a_line_longer_than_the_read_buffer(tmp_path: Path) -> None:
    script = "head -c 300000 /dev/zero | tr '\\0' x; echo; echo next"
    cli = DockerCli(fake_docker(tmp_path, script))

    assert await lines_of(cli, ["logs"]) == ["x" * 300000, "next"]


async def test_a_stream_decodes_utf8_and_replaces_an_invalid_byte(tmp_path: Path) -> None:
    cli = DockerCli(fake_docker(tmp_path, "printf 'caf\\303\\251 \\377\\n'"))

    assert await lines_of(cli, ["logs"]) == ["café �"]


async def test_a_stream_that_fails_reports_the_code_and_the_end_of_its_output(
    tmp_path: Path,
) -> None:
    script = "for i in 1 2 3 4 5 6 7 8 9 10 11 12; do echo line $i; done; exit 3"
    cli = DockerCli(fake_docker(tmp_path, script))
    seen: list[str] = []

    with pytest.raises(CommandFailed) as caught:
        async for line in cli.stream(["logs"]):
            seen.append(line)

    last_ten = "\n".join(f"line {i}" for i in range(3, 13))
    assert len(seen) == 12
    assert caught.value.code == 3
    assert caught.value.stderr == last_ten
    assert str(caught.value) == f"docker logs failed with exit code 3: {last_ten}"


async def test_a_stream_has_no_input_to_wait_for(tmp_path: Path) -> None:
    read_end, write_end = os.pipe()
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        cli = DockerCli(fake_docker(tmp_path, "cat; echo done"))

        found = await lines_of(cli, [])
    finally:
        os.dup2(saved, 0)
        for descriptor in (saved, read_end, write_end):
            os.close(descriptor)

    assert found == ["done"]


async def test_a_stream_of_a_program_that_cannot_be_run_reports_no_answer(tmp_path: Path) -> None:
    cli = DockerCli(str(tmp_path / "absent"))

    with pytest.raises(EngineUnavailable) as caught:
        await lines_of(cli, ["logs"])

    assert str(caught.value) == f"cannot run {tmp_path / 'absent'}: no such file or directory"


async def test_a_cancelled_stream_kills_the_program(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    cli = DockerCli(fake_docker(tmp_path, f"echo $$ > {pid_file}; echo up; exec sleep 30"))
    call = asyncio.create_task(lines_of(cli, ["logs"]))
    await written(pid_file)

    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert_gone(int(pid_file.read_text()))


async def test_a_stream_given_up_by_its_reader_kills_the_program(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    cli = DockerCli(fake_docker(tmp_path, f"echo $$ > {pid_file}; echo up; exec sleep 30"))
    stream = cli.stream(["logs"])

    assert await anext(stream) == "up"
    await stream.aclose()

    assert_gone(int(pid_file.read_text()))


async def test_the_argument_list_of_a_stream_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    binary = fake_docker(tmp_path, "exit 0")

    with caplog.at_level(logging.INFO):
        await lines_of(DockerCli(binary), ["logs", "--follow", "runner-ALPHA-10"])

    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.INFO, f"docker call: {[binary, 'logs', '--follow', 'runner-ALPHA-10']}")
    ]


async def test_killing_a_program_that_already_ended_is_no_failure(tmp_path: Path) -> None:
    process = await asyncio.create_subprocess_exec(fake_docker(tmp_path, "exit 0"))
    await process.wait()

    await _kill(process)

    assert process.returncode == 0
