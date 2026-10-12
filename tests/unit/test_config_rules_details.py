from pathlib import Path

import pytest

from orchestrator.config import ConfigError, Kind, Problem, load

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"
BETA = '\n[projects.beta]\ntracker_key = "BETA"\nrepositories = ["beta"]\n'


def example_with(tmp_path: Path, *changes: tuple[str, str], append: str = "") -> Path:
    text = EXAMPLE.read_text(encoding="utf-8")
    for old, new in changes:
        assert old in text
        text = text.replace(old, new, 1)
    path = tmp_path / "config.toml"
    path.write_text(text + append, encoding="utf-8")
    return path


def refused(path: Path) -> tuple[Problem, ...]:
    with pytest.raises(ConfigError) as caught:
        load(path)
    return caught.value.problems


def test_a_project_situation_may_prepare_with_a_global_maintenance_profile(
    tmp_path: Path,
) -> None:
    append = (
        "\n[projects.alpha.runner.situations]\n"
        'start_ticket = { profile = "implement", prepare = ["save-partial-state"] }\n'
    )

    load(example_with(tmp_path, append=append))


def test_a_situation_naming_a_missing_profile_says_it_is_not_a_runner_profile(
    tmp_path: Path,
) -> None:
    path = example_with(tmp_path, ('address_review = "address"', 'address_review = "adress"'))

    assert refused(path) == (
        Problem(
            "runner.situations.address_review",
            Kind.UNKNOWN_REFERENCE,
            "'adress' is not a runner profile",
        ),
    )


def test_a_prepare_entry_naming_a_missing_profile_says_it_is_not_a_maintenance_profile(
    tmp_path: Path,
) -> None:
    path = example_with(
        tmp_path,
        (
            'extra_argv = ["--resume"], prepare = ["save-partial-state"] }\naddress_review',
            'prepare = ["save-partial-state", "gone"] }\naddress_review',
        ),
    )

    assert refused(path) == (
        Problem(
            "runner.situations.resume_ticket.prepare.1",
            Kind.UNKNOWN_REFERENCE,
            "'gone' is not a maintenance profile",
        ),
    )


def test_every_project_missing_a_situation_is_reported(tmp_path: Path) -> None:
    path = example_with(tmp_path, ('address_review = "address"\n', ""), append=BETA)

    message = "no profile for this situation, globally or for the project"
    assert refused(path) == (
        Problem("projects.alpha.runner.situations.address_review", Kind.MISSING, message),
        Problem("projects.beta.runner.situations.address_review", Kind.MISSING, message),
    )


@pytest.mark.parametrize("group", ["profiles", "maintenance"])
def test_a_project_entry_without_an_image_says_it_replaces_the_global_one(
    tmp_path: Path, group: str
) -> None:
    path = example_with(tmp_path, append=f'\n[projects.alpha.runner.{group}.local]\nargv = ["a"]\n')

    assert refused(path) == (
        Problem(
            f"projects.alpha.runner.{group}.local.image",
            Kind.MISSING,
            "a project entry replaces the global one as a whole",
        ),
    )


def test_one_unknown_placeholder_is_named_in_the_singular(tmp_path: Path) -> None:
    path = example_with(tmp_path, ('"/implement-ticket", "{ticket}"', '"/x", "{a}"'))

    assert refused(path) == (
        Problem(
            "runner.profiles.implement.argv.1", Kind.UNKNOWN_PLACEHOLDER, "unknown placeholder {a}"
        ),
    )


def test_several_unknown_placeholders_are_named_in_the_plural_in_order(tmp_path: Path) -> None:
    path = example_with(tmp_path, ('"/implement-ticket", "{ticket}"', '"/x", "{a}-{b}"'))

    assert refused(path) == (
        Problem(
            "runner.profiles.implement.argv.1",
            Kind.UNKNOWN_PLACEHOLDER,
            "unknown placeholders {a}, {b}",
        ),
    )


def test_a_missing_sidecar_names_the_profiles_asking_for_it(tmp_path: Path) -> None:
    text = EXAMPLE.read_text(encoding="utf-8").replace('sidecar.image = "docker:dind"\n', "")
    append = '\n[projects.alpha.runner.profiles.big]\nimage = "x"\nsidecar = true\n'
    path = tmp_path / "config.toml"
    path.write_text(text + append, encoding="utf-8")

    assert refused(path) == (
        Problem(
            "runner.sidecar.image",
            Kind.MISSING,
            "needed by runner.profiles.implement, projects.alpha.runner.profiles.big",
        ),
    )


def test_telegram_without_its_variables_says_when_they_are_required(tmp_path: Path) -> None:
    path = example_with(
        tmp_path,
        ('telegram = { token_env = "TELEGRAM_TOKEN", chat_id_env = "TELEGRAM_CHAT_ID" }\n', ""),
    )

    message = "required when telegram is a channel"
    assert refused(path) == (
        Problem("notifications.telegram.chat_id_env", Kind.MISSING, message),
        Problem("notifications.telegram.token_env", Kind.MISSING, message),
    )
