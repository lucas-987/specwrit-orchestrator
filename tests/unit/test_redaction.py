import dataclasses
import logging
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import pytest

from orchestrator.config import Config, from_mapping
from orchestrator.redaction import RedactionFilter, Redactor, _env_names

type BuildConfig = Callable[..., Config]

ENV_KEYS = {
    "tracker": {"email_env": "EMAIL_VAR", "token_env": "JIRA_TOKEN"},
    "codehost": {"token_env": "GITHUB_VAR"},
    "notifications": {
        "channels": ["telegram"],
        "telegram": {"token_env": "TG_TOKEN_VAR", "chat_id_env": "TG_CHAT_VAR"},
    },
    "health": {"heartbeat_url_env": "HEARTBEAT_VAR"},
}


@pytest.fixture
def build(minimal_config: dict[str, Any]) -> BuildConfig:
    def _build(patterns: list[str] | None = None, **sections: dict[str, Any]) -> Config:
        for section, values in sections.items():
            minimal_config.setdefault(section, {})
            minimal_config[section] |= values
        if patterns is not None:
            minimal_config["logs"] = {"redact_patterns": patterns}
        return from_mapping(minimal_config)

    return _build


def redactor(config: Config, environ: Mapping[str, str]) -> Redactor:
    return Redactor.from_config(config, environ)


@pytest.mark.parametrize(
    ("variable", "key"),
    [
        ("EMAIL_VAR", "tracker.email_env"),
        ("JIRA_TOKEN", "tracker.token_env"),
        ("GITHUB_VAR", "codehost.token_env"),
        ("TG_TOKEN_VAR", "notifications.telegram.token_env"),
        ("TG_CHAT_VAR", "notifications.telegram.chat_id_env"),
        ("HEARTBEAT_VAR", "health.heartbeat_url_env"),
    ],
)
def test_the_value_of_each_env_key_is_redacted(build: BuildConfig, variable: str, key: str) -> None:
    config = build(**ENV_KEYS)

    result = redactor(config, {variable: "v4lue-of-secret"}).redact(f"{key} is v4lue-of-secret!")

    assert result == f"{key} is [redacted]!"


@pytest.mark.parametrize("environ", [{}, {"JIRA_TOKEN": ""}], ids=["unset", "empty"])
def test_an_unset_or_empty_variable_redacts_nothing(
    build: BuildConfig, environ: dict[str, str]
) -> None:
    config = build()

    assert redactor(config, environ).redact("some text, no secret") == "some text, no secret"


def test_a_variable_not_named_by_an_env_key_is_not_redacted(build: BuildConfig) -> None:
    config = build()
    environ = {"JIRA_TOKEN": "s3cr3t", "OTHER_TOKEN": "ghp_looks_like_a_token"}

    result = redactor(config, environ).redact("s3cr3t and ghp_looks_like_a_token")

    assert result == "[redacted] and ghp_looks_like_a_token"


def test_the_longer_of_two_nested_secrets_is_replaced_whole(build: BuildConfig) -> None:
    config = build(**ENV_KEYS)
    environ = {"JIRA_TOKEN": "abc", "EMAIL_VAR": "abcdef"}

    assert redactor(config, environ).redact("x abcdef y abc z") == "x [redacted] y [redacted] z"


def test_a_secret_appearing_several_times_is_replaced_every_time(build: BuildConfig) -> None:
    config = build()

    result = redactor(config, {"JIRA_TOKEN": "s3cr3t"}).redact("s3cr3t,s3cr3t;s3cr3t")

    assert result == "[redacted],[redacted];[redacted]"


def test_a_secret_is_matched_literally_not_as_a_pattern(build: BuildConfig) -> None:
    config = build()

    result = redactor(config, {"JIRA_TOKEN": "a.c+"}).redact("a.c+ abc")

    assert result == "[redacted] abc"


def test_every_string_of_a_nested_value_is_redacted(build: BuildConfig) -> None:
    config = build()
    value = {
        "title": "uses s3cr3t",
        "items": ["s3cr3t", ("a", "s3cr3t s3cr3t"), 7, None, True, 1.5],
        "deep": {"k": {"s3cr3t-key": "fine"}},
    }

    result = redactor(config, {"JIRA_TOKEN": "s3cr3t"}).redact_value(value)

    assert result == {
        "title": "uses [redacted]",
        "items": ["[redacted]", ["a", "[redacted] [redacted]"], 7, None, True, 1.5],
        "deep": {"k": {"[redacted]-key": "fine"}},
    }


def test_a_pattern_match_is_redacted(build: BuildConfig) -> None:
    config = build(patterns=[r"sk-[a-z0-9]+"])

    assert redactor(config, {}).redact("key sk-abc123 end") == "key [redacted] end"


def test_several_patterns_are_all_applied(build: BuildConfig) -> None:
    config = build(patterns=[r"sk-[a-z0-9]+", r"\d{4}-\d{4}"])

    result = redactor(config, {}).redact("sk-abc 1234-5678 sk-x")

    assert result == "[redacted] [redacted] [redacted]"


def test_overlapping_matches_are_replaced_whole(build: BuildConfig) -> None:
    config = build(patterns=["abc", "bcd"])

    assert redactor(config, {}).redact("xabcdy") == "x[redacted]y"


def test_a_pattern_overlapping_a_secret_leaves_no_fragment(build: BuildConfig) -> None:
    config = build(patterns=["tok-[a-z]+"])

    result = redactor(config, {"JIRA_TOKEN": "k-abc9"}).redact("tok-abc9 end")

    assert result == "[redacted] end"


def test_a_pattern_matching_the_empty_string_changes_nothing(build: BuildConfig) -> None:
    config = build(patterns=["x*"])

    assert redactor(config, {}).redact("abc") == "abc"


def test_no_pattern_and_no_secret_leaves_the_text_unchanged(build: BuildConfig) -> None:
    config = build()

    assert redactor(config, {}).redact("plain text") == "plain text"


@pytest.fixture
def orchestrator_logger() -> Iterator[logging.Logger]:
    logger = logging.getLogger("orchestrator")
    previous = (logger.level, logger.filters[:])
    logger.setLevel(logging.INFO)
    yield logger
    logger.setLevel(previous[0])
    logger.filters[:] = previous[1]


def test_a_record_whose_arguments_hold_a_secret_is_emitted_redacted(
    build: BuildConfig, orchestrator_logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    config = build(patterns=[r"sk-[a-z0-9]+"])
    orchestrator_logger.addFilter(RedactionFilter(redactor(config, {"JIRA_TOKEN": "s3cr3t"})))

    orchestrator_logger.info("call with %s and %s", "s3cr3t", "sk-abc12")

    assert [r.getMessage() for r in caplog.records] == ["call with [redacted] and [redacted]"]
    assert "s3cr3t" not in caplog.text


def test_a_secret_in_the_message_of_a_record_is_redacted(
    build: BuildConfig, orchestrator_logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    config = build()
    orchestrator_logger.addFilter(RedactionFilter(redactor(config, {"JIRA_TOKEN": "s3cr3t"})))

    orchestrator_logger.info("token s3cr3t rejected")

    assert [r.getMessage() for r in caplog.records] == ["token [redacted] rejected"]
    assert "s3cr3t" not in caplog.text


def test_a_secret_held_by_an_argument_object_is_redacted(
    build: BuildConfig, orchestrator_logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    config = build()
    orchestrator_logger.addFilter(RedactionFilter(redactor(config, {"JIRA_TOKEN": "s3cr3t"})))

    orchestrator_logger.info("failed: %s", ValueError("bad s3cr3t"))

    assert [r.getMessage() for r in caplog.records] == ["failed: bad [redacted]"]
    assert "s3cr3t" not in caplog.text


def test_a_secret_in_a_traceback_is_redacted(
    build: BuildConfig, orchestrator_logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    config = build()
    orchestrator_logger.addFilter(RedactionFilter(redactor(config, {"JIRA_TOKEN": "s3cr3t"})))

    try:
        raise ValueError("bad s3cr3t")
    except ValueError:
        orchestrator_logger.exception("failed")

    assert "s3cr3t" not in caplog.text
    assert caplog.records[0].exc_text is not None
    assert caplog.records[0].exc_text.splitlines()[-1] == "ValueError: bad [redacted]"


def test_a_record_with_a_malformed_format_is_redacted_and_does_not_raise(
    build: BuildConfig, orchestrator_logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    config = build()
    redaction = RedactionFilter(redactor(config, {"JIRA_TOKEN": "s3cr3t"}))
    record = orchestrator_logger.makeRecord(
        "orchestrator", logging.INFO, __file__, 1, "s3cr3t %d", ("s3cr3t",), None
    )

    assert redaction.filter(record) is True
    assert (record.msg, record.args) == ("[redacted] %d", ("[redacted]",))


def test_a_filter_on_a_handler_redacts_the_records_of_child_loggers(
    build: BuildConfig, caplog: pytest.LogCaptureFixture
) -> None:
    config = build()
    caplog.handler.addFilter(RedactionFilter(redactor(config, {"JIRA_TOKEN": "s3cr3t"})))
    caplog.set_level(logging.INFO)

    logging.getLogger("orchestrator.store").info("opened with %s", "s3cr3t")

    assert [r.getMessage() for r in caplog.records] == ["opened with [redacted]"]
    assert "s3cr3t" not in caplog.text


def test_a_malformed_record_with_mapping_arguments_is_redacted_and_does_not_raise(
    build: BuildConfig, orchestrator_logger: logging.Logger
) -> None:
    config = build()
    redaction = RedactionFilter(redactor(config, {"JIRA_TOKEN": "s3cr3t"}))
    record = orchestrator_logger.makeRecord(
        "orchestrator", logging.INFO, __file__, 1, "s3cr3t %(a)d %d", ({"a": "s3cr3t"},), None
    )

    assert redaction.filter(record) is True
    assert (record.msg, record.args) == ("[redacted] %(a)d %d", {"a": "[redacted]"})


def test_a_secret_in_the_stack_of_a_record_is_redacted(
    build: BuildConfig, orchestrator_logger: logging.Logger
) -> None:
    config = build()
    redaction = RedactionFilter(redactor(config, {"JIRA_TOKEN": "s3cr3t"}))
    record = orchestrator_logger.makeRecord(
        "orchestrator", logging.INFO, __file__, 1, "msg", (), None
    )
    record.stack_info = "frame calling with s3cr3t"

    assert redaction.filter(record) is True
    assert record.stack_info == "frame calling with [redacted]"


def test_adjacent_matches_are_each_replaced(build: BuildConfig) -> None:
    config = build()

    assert redactor(config, {"JIRA_TOKEN": "ab"}).redact("abab") == "[redacted][redacted]"


@dataclasses.dataclass
class _Node:
    token_env: str
    children: Any


def test_env_names_are_found_in_lists_and_tuples() -> None:
    node = {"a": [_Node("ONE", ()), (_Node("TWO", [_Node("THREE", None)]),)], "b": 3}

    assert sorted(_env_names(node)) == ["ONE", "THREE", "TWO"]
