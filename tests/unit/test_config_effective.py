import dataclasses
import json
import logging
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from orchestrator.config import Config, load
from orchestrator.config.effective import Origin, effective, resolve, view
from orchestrator.config.model import Maintenance, Profile
from orchestrator.core.profiles import UnresolvedSituation

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"
BETA = '\n[projects.beta]\ntracker_key = "BETA"\nrepositories = ["beta"]\n'


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def load_example(tmp_path: Path, *changes: tuple[str, str], append: str = "") -> Config:
    text = EXAMPLE.read_text(encoding="utf-8")
    for old, new in changes:
        assert old in text
        text = text.replace(old, new, 1)
    return load(write(tmp_path, text + append))


def flat(view_: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    leaves: dict[str, Any] = {}
    for key, node in view_.items():
        if isinstance(node, dict) and "origin" in node:
            leaves[prefix + key] = node
        elif isinstance(node, dict):
            leaves.update(flat(node, f"{prefix}{key}."))
    return leaves


@pytest.mark.scenario("M0-S03")
def test_a_project_value_wins_over_the_global_value(tmp_path: Path) -> None:
    """A project value wins over the global value."""
    config = load_example(
        tmp_path,
        (
            '[reconcile]\ninterval = "3m"',
            '[sessions]\ndefault_timeout = "3h"\n\n[reconcile]\ninterval = "3m"',
        ),
        (
            'repositories = ["alpha", "alpha-spec"]',
            'repositories = ["alpha", "alpha-spec"]\n\n'
            '[projects.alpha.sessions]\ndefault_timeout = "5h"',
        ),
        append=BETA,
    )

    alpha = effective(config, "alpha").settings[("sessions", "default_timeout")]
    beta = effective(config, "beta").settings[("sessions", "default_timeout")]

    assert (alpha.value, alpha.origin) == (timedelta(hours=5), Origin.PROJECT)
    assert (beta.value, beta.origin) == (timedelta(hours=3), Origin.GLOBAL)


def test_a_value_the_file_does_not_set_has_the_origin_default(tmp_path: Path) -> None:
    config = load_example(tmp_path)

    settings = effective(config, "alpha").settings

    assert settings[("reconcile", "max_duration")].origin is Origin.DEFAULT
    assert settings[("reconcile", "interval")].origin is Origin.GLOBAL


def test_a_value_equal_to_its_default_but_written_in_the_file_is_global(tmp_path: Path) -> None:
    config = load_example(tmp_path, ('interval = "3m"', 'interval = "3m"\nmax_duration = "2m"'))

    setting = effective(config, "alpha").settings[("reconcile", "max_duration")]

    assert (setting.value, setting.origin) == (timedelta(minutes=2), Origin.GLOBAL)


def test_a_project_table_is_merged_key_by_key(tmp_path: Path) -> None:
    config = load_example(
        tmp_path,
        append='\n[projects.alpha.tracker]\nmodel = { ticket_issue_type = "Story" }\n'
        'states = { finished = ["Closed"] }\n',
    )

    settings = effective(config, "alpha").settings

    assert settings[("tracker", "model", "ticket_issue_type")].value == "Story"
    assert settings[("tracker", "model", "ticket_issue_type")].origin is Origin.PROJECT
    assert settings[("tracker", "model", "milestone_issue_type")].value == "Epic"
    assert settings[("tracker", "model", "milestone_issue_type")].origin is Origin.GLOBAL
    assert settings[("tracker", "states", "finished")].value == ("Closed",)
    assert settings[("tracker", "states", "finished")].origin is Origin.PROJECT
    assert settings[("tracker", "states", "ready_to_pick")].value == ("Ready",)
    assert settings[("tracker", "states", "ready_to_pick")].origin is Origin.GLOBAL


def test_a_project_list_replaces_the_global_list_as_a_whole(tmp_path: Path) -> None:
    config = load_example(
        tmp_path,
        append='\n[projects.alpha.preconditions]\ncontainers = ["db"]\n',
    )

    settings = effective(config, "alpha").settings

    assert settings[("preconditions", "containers")].value == ("db",)
    assert settings[("preconditions", "containers")].origin is Origin.PROJECT


def test_a_project_profile_replaces_the_global_profile_of_the_same_name_as_a_whole(
    tmp_path: Path,
) -> None:
    config = load_example(
        tmp_path,
        append='\n[projects.alpha.runner.profiles.implement]\nimage = "alpha-runner"\n',
    )

    alpha = effective(config, "alpha").settings[("runner", "profiles", "implement")]
    beta = effective(load_example(tmp_path, append=BETA), "beta").settings[
        ("runner", "profiles", "implement")
    ]

    assert alpha.origin is Origin.PROJECT
    assert alpha.value == Profile(image="alpha-runner")
    assert beta.origin is Origin.GLOBAL
    assert beta.value.sidecar is True


def test_a_project_without_overrides_sees_the_global_situations(tmp_path: Path) -> None:
    config = load_example(tmp_path, append=BETA)

    settings = effective(config, "beta").settings

    assert settings[("runner", "situations", "address_review")].origin is Origin.GLOBAL


def test_the_effective_values_cannot_be_changed(tmp_path: Path) -> None:
    result = effective(load_example(tmp_path), "alpha")

    with pytest.raises(TypeError):
        result.settings[("x",)] = None  # type: ignore[index]
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.settings[("reconcile", "interval")].origin = Origin.PROJECT  # type: ignore[misc]


def test_an_unknown_project_is_refused(tmp_path: Path) -> None:
    with pytest.raises(KeyError, match="gamma"):
        effective(load_example(tmp_path), "gamma")


ADDRESS_ALPHA = (
    '\n[projects.alpha.runner.profiles.address-alpha]\nimage = "agent-runner-gh"\n'
    'argv = ["/address-ticket-review", "{ticket}"]\n'
    '\n[projects.alpha.runner.situations]\naddress_review = "address-alpha"\n'
)


@pytest.mark.scenario("M0-S09")
def test_a_project_uses_its_own_profile_for_one_situation(tmp_path: Path) -> None:
    """A project uses its own profile for one situation."""
    config = load_example(tmp_path, append=ADDRESS_ALPHA)

    commands = resolve(effective(config, "alpha"))

    assert commands["address_review"].profile_name == "address-alpha"
    assert commands["address_review"].profile.image == "agent-runner-gh"
    assert commands["start_ticket"].profile_name == "implement"
    assert commands["start_ticket"].profile == config.runner.profiles["implement"]


def test_a_situation_resolves_with_its_steps_arguments_and_timeout(tmp_path: Path) -> None:
    config = load_example(tmp_path, append=BETA)

    resume = resolve(effective(config, "beta"))["resume_ticket"]

    assert resume.extra_argv == ("--resume",)
    assert [step.image for step in resume.prepare] == ["agent-runner"]
    assert isinstance(resume.prepare[0], Maintenance)
    assert resume.timeout == timedelta(hours=3)


def test_the_timeout_falls_back_to_the_session_default(tmp_path: Path) -> None:
    config = load_example(
        tmp_path,
        (
            'timeout = "1h"\noutput_format = "claude-stream-json"\n\n[runner.maintenance',
            'output_format = "claude-stream-json"\n\n[runner.maintenance',
        ),
        append='\n[projects.alpha.sessions]\ndefault_timeout = "5h"\n',
    )

    commands = resolve(effective(config, "alpha"))

    assert commands["publish_milestone"].timeout == timedelta(hours=5)
    assert commands["start_ticket"].timeout == timedelta(hours=3)


def test_a_situation_set_for_every_project_may_be_left_out_of_the_global_table(
    tmp_path: Path,
) -> None:
    config = load_example(tmp_path, ('address_review = "address"\n', ""), append=ADDRESS_ALPHA)

    assert resolve(effective(config, "alpha"))["address_review"].profile_name == "address-alpha"


def test_resolving_a_configuration_built_by_hand_without_a_situation_fails(tmp_path: Path) -> None:
    config = load_example(tmp_path, append=BETA)
    runner = dataclasses.replace(
        config.runner, situations=dataclasses.replace(config.runner.situations, address_review=None)
    )

    with pytest.raises(UnresolvedSituation, match="address_review"):
        resolve(effective(dataclasses.replace(config, runner=runner), "beta"))


@pytest.mark.scenario("M0-S02")
def test_secrets_are_referenced_by_variable_name_and_never_shown(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Secrets are referenced by variable name and never shown."""
    config = load_example(tmp_path, ('token_env = "JIRA_TOKEN"', 'token_env = "TRACKER_TOKEN"'))
    environ = {"TRACKER_TOKEN": "s3cr3t-value"}

    with caplog.at_level(logging.DEBUG):
        answer = view(effective(config, "alpha"), environ)

    leaves = flat(answer)
    assert leaves["tracker.token_env"] == {
        "variable": "TRACKER_TOKEN",
        "set": True,
        "origin": "global",
    }
    assert "s3cr3t-value" not in json.dumps(answer)
    assert all("s3cr3t-value" not in record.getMessage() for record in caplog.records)
    assert all("s3cr3t-value" not in str(record.__dict__) for record in caplog.records)


def test_a_secret_whose_variable_is_absent_is_shown_as_not_set(tmp_path: Path) -> None:
    config = load_example(tmp_path)

    leaves = flat(view(effective(config, "alpha"), {}))

    assert leaves["tracker.email_env"]["set"] is False
    assert leaves["notifications.telegram.chat_id_env"]["variable"] == "TELEGRAM_CHAT_ID"
    assert leaves["health.heartbeat_url_env"]["set"] is False


def test_an_unconfigured_secret_variable_is_shown_as_nothing(tmp_path: Path) -> None:
    config = load_example(tmp_path, ('heartbeat_url_env = "HEARTBEAT_URL"', "degraded_after = 3"))

    leaves = flat(view(effective(config, "alpha"), {}))

    assert leaves["health.heartbeat_url_env"] == {"value": None, "origin": "default"}


def test_the_view_is_plain_serialisable_data_with_an_origin_per_value(tmp_path: Path) -> None:
    config = load_example(tmp_path, append=ADDRESS_ALPHA)

    answer = view(effective(config, "alpha"), {})

    assert json.loads(json.dumps(answer)) == answer
    leaves = flat(answer)
    assert leaves["reconcile.interval"] == {"value": "3m", "origin": "global"}
    assert leaves["sessions.default_timeout"] == {"value": "3h", "origin": "default"}
    assert leaves["runner.situations.address_review"]["origin"] == "project"
    assert leaves["runner.situations.address_review"]["value"]["profile"] == "address-alpha"
    assert leaves["runner.profiles.implement"]["value"]["image"] == "agent-runner"
    assert leaves["notifications.channels"] == {"value": ["telegram"], "origin": "global"}


@st.composite
def global_files(draw: st.DrawFn) -> str:
    interval = draw(st.integers(30, 3600))
    timeout = draw(st.integers(5, 1440))
    resume = draw(st.integers(0, 5))
    containers = draw(st.lists(st.from_regex(r"[a-z][a-z0-9-]{0,8}", fullmatch=True), max_size=3))
    patterns = draw(st.lists(st.sampled_from(["a", "b+", "c.d"]), max_size=3))
    text = EXAMPLE.read_text(encoding="utf-8")
    text = text.replace('interval = "3m"', f'interval = "{interval}s"', 1)
    text = text.replace(
        '[preconditions]\ncontainers = ["egress-proxy"]',
        f"[preconditions]\ncontainers = {json.dumps(containers)}",
        1,
    )
    text = text.replace(
        "[projects.alpha.metrics]\nbuild_patterns = ['\\./mvnw\\b.*\\bverify\\b']\n", ""
    )
    return text.replace(
        "[reconcile]",
        f'[sessions]\ndefault_timeout = "{timeout}m"\nauto_resume = {resume}\n\n'
        f"[metrics]\nbuild_patterns = {json.dumps(patterns)}\n\n[reconcile]",
        1,
    )


def settings_of(config: Config) -> dict[tuple[str, ...], Any]:
    found: dict[tuple[str, ...], Any] = {}

    def walk(node: object, path: tuple[str, ...]) -> None:
        if dataclasses.is_dataclass(node) and len(path) < 3:
            for field in dataclasses.fields(node):
                if field.name not in ("projects", "declared"):
                    walk(getattr(node, field.name), (*path, field.name))
        elif isinstance(node, Mapping):
            for key, item in node.items():
                found[(*path, key)] = item
        else:
            found[path] = node

    walk(config, ())
    return found


@given(global_files())
def test_merge_is_identity_without_overrides(text: str) -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        config = load(write(Path(folder), text))

    result = effective(config, "alpha").settings

    for path, value in settings_of(config).items():
        assert result[path].value == value, path
        assert result[path].origin in (Origin.DEFAULT, Origin.GLOBAL), path
