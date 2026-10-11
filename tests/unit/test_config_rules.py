from pathlib import Path

import pytest

from orchestrator.config import ConfigError, Kind, Problem, load

EXAMPLE = Path(__file__).resolve().parents[2] / "docs-example.toml"


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


def example_with(tmp_path: Path, *changes: tuple[str, str], append: str = "") -> Path:
    text = EXAMPLE.read_text(encoding="utf-8")
    for old, new in changes:
        assert old in text
        text = text.replace(old, new, 1)
    return write(tmp_path, text + append)


def refused(path: Path) -> tuple[Problem, ...]:
    with pytest.raises(ConfigError) as caught:
        load(path)
    return caught.value.problems


def named(path: Path) -> set[tuple[str, Kind]]:
    return {(problem.path, problem.kind) for problem in refused(path)}


def test_the_documented_example_satisfies_every_rule() -> None:
    load(EXAMPLE)


@pytest.mark.scenario("M0-S07")
def test_a_profile_using_an_unknown_placeholder_is_refused(tmp_path: Path) -> None:
    """A profile using an unknown placeholder is refused."""
    path = example_with(
        tmp_path,
        (
            'argv = ["/implement-ticket", "{ticket}"]',
            'argv = ["/implement-ticket", "{ticket_title}"]',
        ),
    )

    problems = refused(path)

    assert [(p.path, p.kind) for p in problems] == [
        ("runner.profiles.implement.argv.1", Kind.UNKNOWN_PLACEHOLDER)
    ]
    assert "{ticket_title}" in problems[0].message


def test_a_situation_naming_a_missing_profile_is_refused(tmp_path: Path) -> None:
    path = example_with(tmp_path, ('address_review = "address"', 'address_review = "adress"'))

    problems = refused(path)

    assert [(p.path, p.kind) for p in problems] == [
        ("runner.situations.address_review", Kind.UNKNOWN_REFERENCE)
    ]
    assert "adress" in problems[0].message


def test_a_situation_given_as_a_table_naming_a_missing_profile_is_refused(tmp_path: Path) -> None:
    path = example_with(
        tmp_path, ('{ profile = "implement", prepare', '{ profile = "nope", prepare')
    )

    assert ("runner.situations.start_ticket.profile", Kind.UNKNOWN_REFERENCE) in named(path)


def test_a_project_situation_may_name_a_profile_of_the_project(tmp_path: Path) -> None:
    append = (
        '\n[projects.alpha.runner.profiles.special]\nimage = "x"\n'
        '\n[projects.alpha.runner.situations]\nstart_ticket = "special"\n'
    )

    load(example_with(tmp_path, append=append))


def test_a_project_situation_naming_an_unknown_profile_is_refused(tmp_path: Path) -> None:
    append = '\n[projects.alpha.runner.situations]\nstart_ticket = "special"\n'

    path = example_with(tmp_path, append=append)

    assert named(path) == {
        ("projects.alpha.runner.situations.start_ticket", Kind.UNKNOWN_REFERENCE)
    }


def test_a_profile_of_another_project_is_not_visible(tmp_path: Path) -> None:
    append = (
        '\n[projects.beta]\ntracker_key = "BETA"\nrepositories = ["beta"]\n'
        '\n[projects.beta.runner.profiles.special]\nimage = "x"\n'
        '\n[projects.alpha.runner.situations]\nstart_ticket = "special"\n'
    )

    path = example_with(tmp_path, append=append)

    assert named(path) == {
        ("projects.alpha.runner.situations.start_ticket", Kind.UNKNOWN_REFERENCE)
    }


def test_a_prepare_entry_naming_a_missing_maintenance_profile_is_refused(tmp_path: Path) -> None:
    path = example_with(
        tmp_path,
        (
            'extra_argv = ["--resume"], prepare = ["save-partial-state"] }\naddress_review',
            'prepare = ["save-partial-state", "gone"] }\naddress_review',
        ),
    )

    assert named(path) == {("runner.situations.resume_ticket.prepare.1", Kind.UNKNOWN_REFERENCE)}


def test_a_prepare_entry_naming_a_session_profile_is_refused(tmp_path: Path) -> None:
    path = example_with(
        tmp_path, ('prepare = ["save-partial-state"] }\nresume', 'prepare = ["address"] }\nresume')
    )

    assert named(path) == {("runner.situations.start_ticket.prepare.0", Kind.UNKNOWN_REFERENCE)}


def test_a_project_prepare_entry_may_name_a_maintenance_profile_of_the_project(
    tmp_path: Path,
) -> None:
    append = (
        '\n[projects.alpha.runner.maintenance.local]\nimage = "x"\n'
        "\n[projects.alpha.runner.situations]\n"
        'start_ticket = { profile = "implement", prepare = ["local"] }\n'
    )

    load(example_with(tmp_path, append=append))


def test_a_project_prepare_entry_naming_an_unknown_profile_is_refused(tmp_path: Path) -> None:
    append = (
        "\n[projects.alpha.runner.situations]\n"
        'start_ticket = { profile = "implement", prepare = ["local"] }\n'
    )

    path = example_with(tmp_path, append=append)

    assert named(path) == {
        ("projects.alpha.runner.situations.start_ticket.prepare.0", Kind.UNKNOWN_REFERENCE)
    }


@pytest.mark.parametrize(
    ("old", "new", "path"),
    [
        (
            'workdir = "{workspace}"\nmounts',
            'workdir = "{bogus}"\nmounts',
            "runner.profiles.implement.workdir",
        ),
        (
            'mounts = [{ source = "{workspace}", target = "{workspace}" }]\nenv',
            'mounts = [{ source = "{a}", target = "{workspace}" }]\nenv',
            "runner.profiles.implement.mounts.0.source",
        ),
        (
            'target = "{workspace}" }]\nenv',
            'target = "{b}" }]\nenv',
            "runner.profiles.implement.mounts.0.target",
        ),
        (
            'env = { DOCKER_HOST = "tcp://{sidecar}:2375" }',
            'env = { DOCKER_HOST = "tcp://{host}:2375" }',
            "runner.profiles.implement.env.DOCKER_HOST",
        ),
        (
            '"git -C code status; git -C code diff"]',
            '"git -C {dir}"]',
            "runner.maintenance.save-partial-state.argv.1",
        ),
        (
            'milestones/{project}-{milestone_lower}"',
            'milestones/{x}"',
            "runner.maintenance.save-partial-state.workdir",
        ),
        (
            'extra_argv = ["--resume"]',
            'extra_argv = ["--{mode}"]',
            "runner.situations.resume_ticket.extra_argv.0",
        ),
        (
            'sidecar.env = { DOCKER_TLS_CERTDIR = "" }',
            'sidecar.env = { A = "{c}" }',
            "runner.sidecar.env.A",
        ),
        (
            '"tcp://{sidecar}:2375", "info"]',
            '"tcp://{d}:2375", "info"]',
            "runner.sidecar.readiness.argv.2",
        ),
    ],
)
def test_an_unknown_placeholder_is_refused_in_every_template(
    tmp_path: Path, old: str, new: str, path: str
) -> None:
    problems = refused(example_with(tmp_path, (old, new)))

    assert [(p.path, p.kind) for p in problems] == [(path, Kind.UNKNOWN_PLACEHOLDER)]


def test_an_unknown_placeholder_is_refused_in_the_container_and_sidecar_names(
    tmp_path: Path,
) -> None:
    path = example_with(
        tmp_path,
        (
            'network = "agents"\n',
            'network = "agents"\ncontainer_name = "r-{run}"\nsidecar.name = "s-{id}"\n',
        ),
    )

    assert named(path) == {
        ("runner.container_name", Kind.UNKNOWN_PLACEHOLDER),
        ("runner.sidecar.name", Kind.UNKNOWN_PLACEHOLDER),
    }


def test_an_unknown_placeholder_is_refused_in_a_branch_pattern(tmp_path: Path) -> None:
    path = example_with(
        tmp_path,
        (
            'repositories = ["alpha", "alpha-spec"]',
            'repositories = ["a"]\nbranch_pattern = "m-{n}"',
        ),
    )

    assert named(path) == {("projects.alpha.branch_pattern", Kind.UNKNOWN_PLACEHOLDER)}


def test_an_unknown_placeholder_is_refused_in_a_project_profile(tmp_path: Path) -> None:
    append = '\n[projects.alpha.runner.profiles.implement]\nimage = "x"\nargv = ["{nope}"]\n'

    path = example_with(tmp_path, append=append)

    assert named(path) == {
        ("projects.alpha.runner.profiles.implement.argv.0", Kind.UNKNOWN_PLACEHOLDER)
    }


def test_every_unknown_placeholder_of_one_element_is_named(tmp_path: Path) -> None:
    path = example_with(tmp_path, ('"{ticket}"]', '"{one}-{ticket}-{two}"]'))

    problems = refused(path)

    assert [(p.path, p.kind) for p in problems] == [
        ("runner.profiles.implement.argv.1", Kind.UNKNOWN_PLACEHOLDER)
    ]
    assert "{one}" in problems[0].message
    assert "{two}" in problems[0].message
    assert "{ticket}" not in problems[0].message


def test_a_profile_asking_for_a_sidecar_without_an_image_is_refused(tmp_path: Path) -> None:
    path = example_with(tmp_path, ('sidecar.image = "docker:dind"\n', ""))

    problems = refused(path)

    assert [(p.path, p.kind) for p in problems] == [("runner.sidecar.image", Kind.MISSING)]
    assert "implement" in problems[0].message


def test_a_profile_asking_for_a_sidecar_without_a_readiness_probe_is_refused(
    tmp_path: Path,
) -> None:
    text = EXAMPLE.read_text(encoding="utf-8").splitlines(keepends=True)
    path = write(tmp_path, "".join(line for line in text if "sidecar.readiness" not in line))

    assert named(path) == {("runner.sidecar.readiness", Kind.MISSING)}


def test_a_project_profile_asking_for_a_sidecar_needs_the_sidecar_too(tmp_path: Path) -> None:
    text = EXAMPLE.read_text(encoding="utf-8").replace("sidecar = true", "sidecar = false", 1)
    text = text.replace('sidecar.image = "docker:dind"\n', "")
    append = '\n[projects.alpha.runner.profiles.address]\nimage = "x"\nsidecar = true\n'
    path = write(tmp_path, text + append)

    assert named(path) == {("runner.sidecar.image", Kind.MISSING)}


def test_no_sidecar_is_needed_when_no_profile_asks_for_one(tmp_path: Path) -> None:
    text = EXAMPLE.read_text(encoding="utf-8").replace("sidecar = true\n", "")
    text = "".join(
        line for line in text.splitlines(keepends=True) if not line.startswith("sidecar.")
    )

    load(write(tmp_path, text.replace("{sidecar}", "x")))


def test_telegram_as_a_channel_needs_its_variables(tmp_path: Path) -> None:
    path = example_with(
        tmp_path,
        ('telegram = { token_env = "TELEGRAM_TOKEN", chat_id_env = "TELEGRAM_CHAT_ID" }\n', ""),
    )

    assert named(path) == {
        ("notifications.telegram.token_env", Kind.MISSING),
        ("notifications.telegram.chat_id_env", Kind.MISSING),
    }


def test_telegram_variables_are_not_needed_without_the_channel(tmp_path: Path) -> None:
    path = example_with(
        tmp_path,
        ('channels = ["telegram"]\n', "channels = []\n"),
        ('telegram = { token_env = "TELEGRAM_TOKEN", chat_id_env = "TELEGRAM_CHAT_ID" }\n', ""),
    )

    load(path)


def test_a_file_breaking_several_rules_reports_them_all_with_the_key_level_faults(
    tmp_path: Path,
) -> None:
    path = example_with(
        tmp_path,
        ('"{ticket}"]\nuser', '"{ticket_title}"]\nuser'),
        ('address_review = "address"', 'address_review = "adress"'),
        ('prepare = ["save-partial-state"] }\nresume', 'prepare = ["gone"] }\nresume'),
        ('sidecar.image = "docker:dind"\n', ""),
        ('telegram = { token_env = "TELEGRAM_TOKEN", chat_id_env = "TELEGRAM_CHAT_ID" }\n', ""),
        ('interval = "3m"', 'interval = "10s"'),
    )

    assert named(path) == {
        ("reconcile.interval", Kind.OUT_OF_RANGE),
        ("runner.profiles.implement.argv.1", Kind.UNKNOWN_PLACEHOLDER),
        ("runner.situations.address_review", Kind.UNKNOWN_REFERENCE),
        ("runner.situations.start_ticket.prepare.0", Kind.UNKNOWN_REFERENCE),
        ("runner.sidecar.image", Kind.MISSING),
        ("notifications.telegram.token_env", Kind.MISSING),
        ("notifications.telegram.chat_id_env", Kind.MISSING),
    }


PROJECT_ADDRESS = (
    '\n[projects.alpha.runner.profiles.address-alpha]\nimage = "x"\n'
    '\n[projects.alpha.runner.situations]\naddress_review = "address-alpha"\n'
)
BETA = '\n[projects.beta]\ntracker_key = "BETA"\nrepositories = ["beta"]\n'


def test_a_situation_resolving_for_no_profile_in_one_project_is_refused_with_its_path(
    tmp_path: Path,
) -> None:
    path = example_with(
        tmp_path, ('address_review = "address"\n', ""), append=PROJECT_ADDRESS + BETA
    )

    assert named(path) == {("projects.beta.runner.situations.address_review", Kind.MISSING)}


def test_a_situation_left_to_each_project_may_be_missing_from_the_global_table(
    tmp_path: Path,
) -> None:
    load(example_with(tmp_path, ('address_review = "address"\n', ""), append=PROJECT_ADDRESS))


def test_a_global_situation_may_be_missing_while_no_project_needs_it(tmp_path: Path) -> None:
    text = EXAMPLE.read_text(encoding="utf-8").replace('address_review = "address"\n', "")
    project = text.index("[projects.alpha]")
    notifications = text.index("[notifications]")

    config = load(write(tmp_path, text[:project] + text[notifications:]))

    assert config.projects == {}


def test_a_project_profile_without_an_image_is_refused(tmp_path: Path) -> None:
    path = example_with(
        tmp_path, append='\n[projects.alpha.runner.profiles.implement]\ntimeout = "1h"\n'
    )

    assert named(path) == {("projects.alpha.runner.profiles.implement.image", Kind.MISSING)}


def test_a_project_maintenance_profile_without_an_image_is_refused(tmp_path: Path) -> None:
    path = example_with(
        tmp_path,
        append='\n[projects.alpha.runner.maintenance.save-partial-state]\ntimeout = "1m"\n',
    )

    assert named(path) == {
        ("projects.alpha.runner.maintenance.save-partial-state.image", Kind.MISSING)
    }
