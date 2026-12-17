import io
import json
import logging
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from orchestrator.config import Config, from_mapping
from orchestrator.logs import configure_logging
from orchestrator.redaction import RedactionFilter
from support.json_log import CREATED, CREATED_TS, SCHEMA, VALIDATOR, emit, written

ORCHESTRATOR = logging.getLogger("orchestrator")
STORE = logging.getLogger("orchestrator.store")


def a_config(minimal_config: dict[str, Any], **logs: Any) -> Config:
    minimal_config["logs"] = logs
    return from_mapping(minimal_config)


@pytest.fixture
def stream() -> io.StringIO:
    return io.StringIO()


@pytest.fixture
def log(minimal_config: dict[str, Any], stream: io.StringIO) -> io.StringIO:
    """The default configuration, secret `s3cr3t` in `JIRA_TOKEN`, installed on `stream`."""
    configure_logging(a_config(minimal_config), {"JIRA_TOKEN": "s3cr3t"}, stream)
    return stream


def test_a_record_with_extra_fields_is_one_json_line_with_the_common_fields(
    log: io.StringIO,
) -> None:
    emit(
        ORCHESTRATOR,
        logging.WARNING,
        "attempt %d of %s failed",
        args=(2, "alpha"),
        extra={
            "event": "adapter.call_failed",
            "peer": "tracker",
            "attempt": 2,
            "status": None,
            "reason": "timeout",
        },
    )

    assert log.getvalue().count("\n") == 1
    assert written(log) == [
        {
            "ts": CREATED_TS,
            "level": "warning",
            "event": "adapter.call_failed",
            "msg": "attempt 2 of alpha failed",
            "peer": "tracker",
            "attempt": 2,
            "status": None,
            "reason": "timeout",
        }
    ]


def test_a_record_without_an_event_field_gets_the_event_log(log: io.StringIO) -> None:
    emit(ORCHESTRATOR, logging.INFO, "docker call: ps")

    assert written(log) == [
        {"ts": CREATED_TS, "level": "info", "event": "log", "msg": "docker call: ps"}
    ]


def test_an_extra_field_named_like_a_common_field_does_not_replace_it(log: io.StringIO) -> None:
    emit(
        ORCHESTRATOR,
        logging.INFO,
        "hello",
        extra={"event": "x.y", "ts": "yesterday", "level": "fatal"},
    )

    assert written(log) == [{"ts": CREATED_TS, "level": "info", "event": "x.y", "msg": "hello"}]


def test_a_record_of_a_child_logger_is_written_and_redacted(log: io.StringIO) -> None:
    emit(STORE, logging.INFO, "opened with s3cr3t", extra={"event": "store.opened"})

    assert written(log) == [
        {
            "ts": CREATED_TS,
            "level": "info",
            "event": "store.opened",
            "msg": "opened with [redacted]",
        }
    ]


def test_the_redaction_filter_is_attached_to_the_handler(log: io.StringIO) -> None:
    [handler] = ORCHESTRATOR.handlers

    assert [type(f) for f in handler.filters] == [RedactionFilter]
    assert ORCHESTRATOR.filters == []


def test_a_secret_in_the_message_is_redacted(log: io.StringIO) -> None:
    emit(ORCHESTRATOR, logging.INFO, "token s3cr3t rejected")

    assert written(log)[0]["msg"] == "token [redacted] rejected"
    assert "s3cr3t" not in log.getvalue()


def test_a_secret_in_a_message_argument_is_redacted(log: io.StringIO) -> None:
    emit(ORCHESTRATOR, logging.INFO, "call with %s", args=("s3cr3t",))

    assert written(log)[0]["msg"] == "call with [redacted]"
    assert "s3cr3t" not in log.getvalue()


def test_a_secret_in_an_extra_value_is_redacted(log: io.StringIO) -> None:
    emit(ORCHESTRATOR, logging.INFO, "hello", extra={"event": "x.y", "reason": "bad s3cr3t"})

    assert written(log)[0]["reason"] == "bad [redacted]"
    assert "s3cr3t" not in log.getvalue()


def test_a_secret_nested_in_an_extra_value_is_redacted(log: io.StringIO) -> None:
    emit(
        ORCHESTRATOR,
        logging.INFO,
        "hello",
        extra={"event": "x.y", "changes": [{"key": "a", "new": "s3cr3t"}], "keys": ("s3cr3t",)},
    )

    line = written(log)[0]
    assert (line["changes"], line["keys"]) == ([{"key": "a", "new": "[redacted]"}], ["[redacted]"])
    assert "s3cr3t" not in log.getvalue()


def test_an_extra_value_that_is_not_json_is_written_as_its_redacted_text(
    log: io.StringIO,
) -> None:
    emit(ORCHESTRATOR, logging.INFO, "hello", extra={"event": "x.y", "error": ValueError("s3cr3t")})

    assert written(log)[0]["error"] == "[redacted]"


def test_an_object_inside_a_list_is_written_as_its_text_and_the_rest_is_kept(
    log: io.StringIO,
) -> None:
    emit(ORCHESTRATOR, logging.INFO, "hello", extra={"event": "x.y", "paths": ["a", Path("/x")]})

    assert written(log)[0]["paths"] == ["a", "/x"]


def test_a_message_is_redacted_once(minimal_config: dict[str, Any], stream: io.StringIO) -> None:
    configure_logging(
        a_config(minimal_config, redact_patterns=["sk-[0-9]+", "redacted"]), {}, stream
    )

    emit(ORCHESTRATOR, logging.INFO, "key sk-12")

    assert written(stream)[0]["msg"] == "key [redacted]"


def test_the_event_name_is_never_redacted(
    minimal_config: dict[str, Any], stream: io.StringIO
) -> None:
    configure_logging(a_config(minimal_config, redact_patterns=[r"x\.y"]), {}, stream)

    emit(ORCHESTRATOR, logging.INFO, "hello", extra={"event": "x.y", "peer": "x.y"})

    line = written(stream)[0]
    assert (line["event"], line["peer"]) == ("x.y", "[redacted]")


def test_two_field_names_redacted_to_the_same_text_keep_the_first_value(
    minimal_config: dict[str, Any], stream: io.StringIO
) -> None:
    configure_logging(a_config(minimal_config, redact_patterns=[r"key[0-9]"]), {}, stream)

    emit(ORCHESTRATOR, logging.INFO, "hello", extra={"event": "x.y", "key1": 1, "key2": 2})

    assert written(stream) == [
        {"ts": CREATED_TS, "level": "info", "event": "x.y", "msg": "hello", "[redacted]": 1}
    ]


def test_a_float_that_is_not_a_number_is_written_as_its_text(log: io.StringIO) -> None:
    emit(ORCHESTRATOR, logging.INFO, "hello", extra={"event": "x.y", "ratio": float("nan")})

    assert written(log)[0]["ratio"] == "nan"


def test_a_secret_in_an_exception_traceback_is_redacted(log: io.StringIO) -> None:
    try:
        raise RuntimeError("boom s3cr3t")
    except RuntimeError:
        emit(ORCHESTRATOR, logging.ERROR, "failed", exc_info=sys.exc_info())

    line = written(log)[0]
    assert line["exception"].splitlines()[0] == "Traceback (most recent call last):"
    assert line["exception"].splitlines()[-1] == "RuntimeError: boom [redacted]"
    assert "s3cr3t" not in log.getvalue()


def test_a_secret_in_the_stack_info_is_redacted(log: io.StringIO) -> None:
    record = ORCHESTRATOR.makeRecord(
        "orchestrator", logging.INFO, __file__, 0, "hello", (), None, extra={"event": "x.y"}
    )
    record.stack_info = "Stack (most recent call last):\n  File x, in f(token=s3cr3t)"
    record.created = CREATED
    ORCHESTRATOR.handle(record)

    assert written(log)[0]["stack_info"] == (
        "Stack (most recent call last):\n  File x, in f(token=[redacted])"
    )
    assert "s3cr3t" not in log.getvalue()


def test_a_secret_in_an_extra_field_name_is_redacted(log: io.StringIO) -> None:
    emit(ORCHESTRATOR, logging.INFO, "hello", extra={"event": "x.y", "token-s3cr3t": 1})

    assert written(log)[0]["token-[redacted]"] == 1
    assert "s3cr3t" not in log.getvalue()


def test_a_value_matching_a_redact_pattern_is_redacted(
    minimal_config: dict[str, Any], stream: io.StringIO
) -> None:
    configure_logging(a_config(minimal_config, redact_patterns=[r"sk-[a-z0-9]+"]), {}, stream)

    emit(ORCHESTRATOR, logging.INFO, "key sk-abc12 used", extra={"event": "x.y", "key": "sk-zz9"})

    line = written(stream)[0]
    assert (line["msg"], line["key"]) == ("key [redacted] used", "[redacted]")


@pytest.mark.parametrize(
    ("msg", "args", "expected_msg", "expected_args"),
    [
        ("%d items for s3cr3t", ("s3cr3t",), "%d items for [redacted]", ["[redacted]"]),
        (
            "%d of %d for s3cr3t",
            ("s3cr3t", "x"),
            "%d of %d for [redacted]",
            ["[redacted]", "x"],
        ),
        (
            "%(n)d items for s3cr3t",
            ({"n": "s3cr3t"},),
            "%(n)d items for [redacted]",
            {"n": "[redacted]"},
        ),
    ],
    ids=["one argument", "several arguments", "mapping argument"],
)
def test_a_malformed_format_string_is_still_written_as_one_line(
    log: io.StringIO,
    monkeypatch: pytest.MonkeyPatch,
    msg: str,
    args: tuple[Any, ...],
    expected_msg: str,
    expected_args: Any,
) -> None:
    monkeypatch.setattr(ORCHESTRATOR, "propagate", False)
    emit(ORCHESTRATOR, logging.INFO, msg, args=args)

    assert written(log) == [
        {
            "ts": CREATED_TS,
            "level": "info",
            "event": "log",
            "msg": expected_msg,
            "args": expected_args,
        }
    ]


def test_a_multi_line_message_and_traceback_stay_one_line(log: io.StringIO) -> None:
    try:
        raise ValueError("first\nsecond")
    except ValueError:
        emit(
            ORCHESTRATOR, logging.ERROR, "line one\nline two\r\nline three", exc_info=sys.exc_info()
        )

    assert log.getvalue().count("\n") == 1
    line = written(log)[0]
    assert line["msg"] == "line one\nline two\r\nline three"
    assert line["exception"].splitlines()[0] == "Traceback (most recent call last):"
    assert line["exception"].splitlines()[-2:] == ["ValueError: first", "second"]


def test_a_record_below_the_configured_level_is_not_written(
    minimal_config: dict[str, Any], stream: io.StringIO
) -> None:
    configure_logging(a_config(minimal_config, level="warning"), {}, stream)

    emit(ORCHESTRATOR, logging.INFO, "dropped")
    emit(STORE, logging.INFO, "dropped too")
    emit(ORCHESTRATOR, logging.WARNING, "kept")

    assert [line["msg"] for line in written(stream)] == ["kept"]


def test_the_default_level_is_info(minimal_config: dict[str, Any], stream: io.StringIO) -> None:
    configure_logging(a_config(minimal_config), {}, stream)

    emit(ORCHESTRATOR, logging.DEBUG, "dropped")
    emit(ORCHESTRATOR, logging.INFO, "kept")

    assert [line["msg"] for line in written(stream)] == ["kept"]


def test_the_debug_level_writes_debug_records(
    minimal_config: dict[str, Any], stream: io.StringIO
) -> None:
    configure_logging(a_config(minimal_config, level="debug"), {}, stream)

    emit(STORE, logging.DEBUG, "kept")

    assert [(line["level"], line["msg"]) for line in written(stream)] == [("debug", "kept")]


def test_installing_again_replaces_the_handler(
    minimal_config: dict[str, Any], stream: io.StringIO
) -> None:
    first = io.StringIO()
    configure_logging(a_config(minimal_config), {}, first)
    configure_logging(a_config(minimal_config), {}, stream)

    emit(ORCHESTRATOR, logging.INFO, "once")

    assert (first.getvalue(), len(written(stream))) == ("", 1)
    assert len(ORCHESTRATOR.handlers) == 1


def test_the_lines_go_to_standard_output_by_default(
    minimal_config: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging(a_config(minimal_config), {})

    emit(STORE, logging.INFO, "hello", extra={"event": "x.y"})

    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "ts": CREATED_TS,
        "level": "info",
        "event": "x.y",
        "msg": "hello",
    }


EVENT = {"ts": CREATED_TS, "level": "info", "event": "x.y", "msg": "hello"}


@pytest.mark.parametrize(
    ("line", "refused_by"),
    [
        ({k: v for k, v in EVENT.items() if k != "event"}, ["required:event"]),
        ({k: v for k, v in EVENT.items() if k != "ts"}, ["required:ts"]),
        ({k: v for k, v in EVENT.items() if k != "level"}, ["required:level"]),
        ({k: v for k, v in EVENT.items() if k != "msg"}, ["required:msg"]),
        (EVENT | {"ts": "2023-11-14 22:13:20"}, ["ts:format", "ts:pattern"]),
        (EVENT | {"ts": "2023-11-14T22:13:20+01:00"}, ["ts:pattern"]),
        (EVENT | {"ts": "2023-11-14T22:13:20.5"}, ["ts:format", "ts:pattern"]),
        (EVENT | {"level": "fatal"}, ["level:enum"]),
        (EVENT | {"event": ""}, ["event:pattern"]),
        (EVENT | {"event": "Not An Event"}, ["event:pattern"]),
        (EVENT | {"project": 3}, ["project:type"]),
        (EVENT | {"duration_ms": "fast"}, ["duration_ms:type"]),
        (
            EVENT
            | {
                "event": "session.transition",
                "project": "alpha",
                "session": "s",
                "attempt": "1",
                "from": None,
                "reason": "r",
            },
            ["required:to"],
        ),
        (
            EVENT
            | {"event": "adapter.call_failed", "peer": "tracker", "attempt": 1, "status": None},
            ["required:reason"],
        ),
        (
            EVENT | {"event": "breaker.opened", "peer": "tracker", "failures": 3},
            ["required:cooldown_s"],
        ),
        (EVENT | {"event": "config.reloaded"}, ["required:changes"]),
        (EVENT | {"event": "daemon.started"}, ["required:projects"]),
        (EVENT | {"event": "daemon.stopping"}, ["required:reason"]),
        (EVENT | {"event": "config.loaded"}, ["required:file"]),
        (EVENT | {"event": "config.reload_unchecked"}, ["required:error"]),
        (EVENT | {"event": "reconcile.started"}, ["required:project"]),
        (
            EVENT
            | {"event": "reconcile.finished", "project": "alpha", "decision_id": "d-1"}
            | {"actions": "2", "phase": {"M1": "done"}, "dry_run": False, "duration_ms": 5.0},
            ["actions:type"],
        ),
        (
            EVENT | {"event": "reconcile.finished", "project": "alpha", "decision_id": "d-1"},
            ["required:actions", "required:dry_run", "required:duration_ms", "required:phase"],
        ),
        (
            EVENT | {"event": "reconcile.failed", "project": "alpha"},
            ["required:error"],
        ),
        (
            EVENT
            | {"event": "reconcile.abandoned", "project": "alpha", "duration_ms": 5.0}
            | {"stage": "deciding"},
            ["stage:enum"],
        ),
        (
            EVENT | {"event": "reconcile.abandoned", "project": "alpha", "stage": "acting"},
            ["required:duration_ms"],
        ),
    ],
    ids=[
        "no event",
        "no ts",
        "no level",
        "no msg",
        "ts without T",
        "ts with an offset",
        "ts without zone",
        "unknown level",
        "empty event",
        "event with spaces",
        "project not a string",
        "duration not a number",
        "transition without to",
        "call_failed without reason",
        "breaker.opened without cooldown",
        "config.reloaded without changes",
        "daemon.started without projects",
        "daemon.stopping without reason",
        "config.loaded without file",
        "config.reload_unchecked without error",
        "reconcile.started without project",
        "reconcile.finished with a text for actions",
        "reconcile.finished without its fields",
        "reconcile.failed without error",
        "reconcile.abandoned at an unknown stage",
        "reconcile.abandoned without duration",
    ],
)
def test_the_schema_refuses_a_line(line: dict[str, Any], refused_by: list[str]) -> None:
    errors = sorted(
        (".".join(map(str, e.absolute_path)) or "required")
        + ":"
        + (e.message.split("'")[1] if e.validator == "required" else str(e.validator))
        for e in VALIDATOR.iter_errors(line)
    )
    assert errors == sorted(refused_by)


@pytest.mark.parametrize(
    "line",
    [
        EVENT,
        EVENT | {"ts": "2023-11-14T22:13:20Z"},
        EVENT | {"ts": "2023-11-14T22:13:20.123456Z"},
        EVENT
        | {
            "project": "alpha",
            "milestone": "M3",
            "ticket": "ALPHA-1",
            "session": "s",
            "attempt": 2,
            "decision_id": "d",
            "rule": "r",
            "duration_ms": 1.5,
            "error": "e",
        },
        EVENT | {"attempt": "2", "anything": {"else": [1]}},
        EVENT
        | {
            "event": "session.transition",
            "project": "alpha",
            "session": "s",
            "attempt": "1",
            "from": None,
            "to": "running",
            "reason": "r",
        },
        EVENT
        | {
            "event": "adapter.call_failed",
            "peer": "tracker",
            "attempt": 1,
            "status": 503,
            "reason": "HTTP 5xx",
        },
        EVENT | {"event": "breaker.opened", "peer": "tracker", "failures": 3, "cooldown_s": 60.0},
        EVENT | {"event": "breaker.closed", "peer": "tracker"},
        EVENT | {"event": "config.reloaded", "changes": []},
        EVENT | {"event": "daemon.started", "projects": ["alpha", "beta"]},
        EVENT | {"event": "daemon.stopping", "reason": "SIGTERM"},
        EVENT | {"event": "config.loaded", "file": "/etc/orchestrator/config.toml"},
        EVENT | {"event": "config.reload_unchecked", "error": "jira did not answer: timeout"},
        EVENT | {"event": "reconcile.started", "project": "alpha"},
        EVENT
        | {"event": "reconcile.finished", "project": "alpha", "decision_id": "d-1"}
        | {"actions": 2, "phase": {"M1": "done"}, "dry_run": False, "duration_ms": 5.0},
        EVENT | {"event": "reconcile.failed", "project": "alpha", "error": "timeout"},
        EVENT
        | {"event": "reconcile.abandoned", "project": "alpha", "stage": "acting"}
        | {"duration_ms": 5.0},
        EVENT | {"event": "project.paused", "project": "alpha", "until": None},
    ],
    ids=[
        "common fields",
        "ts without fraction",
        "ts with microseconds",
        "every optional field",
        "string attempt and extra field",
        "session.transition",
        "adapter.call_failed",
        "breaker.opened",
        "breaker.closed",
        "config.reloaded",
        "daemon.started",
        "daemon.stopping",
        "config.loaded",
        "config.reload_unchecked",
        "reconcile.started",
        "reconcile.finished",
        "reconcile.failed",
        "reconcile.abandoned",
        "project.paused of a manual pause",
    ],
)
def test_the_schema_accepts_a_line(line: dict[str, Any]) -> None:
    VALIDATOR.validate(line)


def test_the_schema_is_a_valid_json_schema() -> None:
    jsonschema.Draft202012Validator.check_schema(SCHEMA)


@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(
    before=st.text(),
    after=st.text(),
    extra=st.dictionaries(
        st.from_regex(r"x_[a-z]{1,8}", fullmatch=True),
        st.text() | st.integers() | st.none() | st.lists(st.text(), max_size=3),
        max_size=4,
    ),
)
def test_any_message_and_extra_values_give_one_line_that_validates(
    minimal_config: dict[str, Any], before: str, after: str, extra: dict[str, Any]
) -> None:
    stream = io.StringIO()
    configure_logging(from_mapping(minimal_config), {"JIRA_TOKEN": "s3cr3t"}, stream)

    emit(ORCHESTRATOR, logging.INFO, before + "s3cr3t" + after, extra={"event": "x.y", **extra})

    assert stream.getvalue().count("\n") == 1
    assert "s3cr3t" not in stream.getvalue()
    [line] = written(stream)
    assert line["event"] == "x.y"
    assert line["msg"] == (before + "s3cr3t" + after).replace("s3cr3t", "[redacted]")
