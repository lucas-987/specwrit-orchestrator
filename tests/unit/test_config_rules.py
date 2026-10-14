import copy
from collections.abc import Callable
from typing import Any

import pytest

from orchestrator.config import Kind, Problem, from_mapping

type ProblemsOf = Callable[[dict[str, Any]], list[tuple[str, Kind]]]
type Refused = Callable[[dict[str, Any]], tuple[Problem, ...]]

READINESS = {"image": "agent-runner", "argv": ["docker", "-H", "tcp://{sidecar}:2375", "info"]}


def with_beta(document: dict[str, Any], **runner: Any) -> dict[str, Any]:
    beta_runner = copy.deepcopy(document["projects"]["alpha"]["runner"])
    for key, value in runner.items():
        beta_runner[key] |= value
    document["projects"]["beta"] = {
        "tracker_key": "BETA",
        "repositories": ["beta"],
        "runner": beta_runner,
    }
    return document


@pytest.mark.scenario("M0-S07")
def test_a_profile_using_an_unknown_placeholder_is_refused(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    """A profile using an unknown placeholder is refused."""
    minimal_config["runner"]["profiles"] = {
        "implement": {"image": "agent-runner", "argv": ["/implement-ticket", "{ticket_title}"]}
    }

    problems = refused(minimal_config)

    assert [(p.path, p.kind) for p in problems] == [
        ("runner.profiles.implement.argv.1", Kind.UNKNOWN_PLACEHOLDER)
    ]
    assert "{ticket_title}" in problems[0].message


def test_a_situation_naming_a_missing_profile_is_refused(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"]["situations"] = {"address_review": "adress"}

    problems = refused(minimal_config)

    assert [(p.path, p.kind) for p in problems] == [
        ("runner.situations.address_review", Kind.UNKNOWN_REFERENCE)
    ]
    assert "adress" in problems[0].message


def test_a_situation_given_as_a_table_naming_a_missing_profile_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["runner"]["situations"] = {"start_ticket": {"profile": "nope"}}

    assert ("runner.situations.start_ticket.profile", Kind.UNKNOWN_REFERENCE) in problems_of(
        minimal_config
    )


def test_a_project_situation_may_name_a_profile_of_the_project(
    minimal_config: dict[str, Any],
) -> None:
    alpha = minimal_config["projects"]["alpha"]["runner"]
    alpha["profiles"]["special"] = {"image": "x"}
    alpha["situations"]["start_ticket"] = "special"

    from_mapping(minimal_config)


def test_a_project_situation_may_name_a_global_profile(minimal_config: dict[str, Any]) -> None:
    minimal_config["runner"]["profiles"] = {"implement": {"image": "x"}}
    minimal_config["projects"]["alpha"]["runner"]["situations"]["start_ticket"] = "implement"

    from_mapping(minimal_config)


def test_a_project_situation_naming_an_unknown_profile_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["projects"]["alpha"]["runner"]["situations"]["start_ticket"] = "special"

    assert problems_of(minimal_config) == [
        ("projects.alpha.runner.situations.start_ticket", Kind.UNKNOWN_REFERENCE)
    ]


def test_a_profile_of_another_project_is_not_visible(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    with_beta(minimal_config, profiles={"special": {"image": "x"}})
    minimal_config["projects"]["alpha"]["runner"]["situations"]["start_ticket"] = "special"

    assert problems_of(minimal_config) == [
        ("projects.alpha.runner.situations.start_ticket", Kind.UNKNOWN_REFERENCE)
    ]


def test_a_prepare_entry_naming_a_missing_maintenance_profile_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["runner"] |= {
        "profiles": {"implement": {"image": "x"}},
        "maintenance": {"save-partial-state": {"image": "x"}},
        "situations": {
            "resume_ticket": {"profile": "implement", "prepare": ["save-partial-state", "gone"]}
        },
    }

    assert problems_of(minimal_config) == [
        ("runner.situations.resume_ticket.prepare.1", Kind.UNKNOWN_REFERENCE)
    ]


def test_a_prepare_entry_naming_a_session_profile_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["runner"] |= {
        "profiles": {"implement": {"image": "x"}, "address": {"image": "x"}},
        "situations": {"start_ticket": {"profile": "implement", "prepare": ["address"]}},
    }

    assert problems_of(minimal_config) == [
        ("runner.situations.start_ticket.prepare.0", Kind.UNKNOWN_REFERENCE)
    ]


def test_a_project_prepare_entry_may_name_a_maintenance_profile_of_the_project(
    minimal_config: dict[str, Any],
) -> None:
    alpha = minimal_config["projects"]["alpha"]["runner"]
    alpha["maintenance"] = {"local": {"image": "x"}}
    alpha["situations"]["start_ticket"] = {"profile": "work", "prepare": ["local"]}

    from_mapping(minimal_config)


def test_a_project_prepare_entry_naming_an_unknown_profile_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    alpha = minimal_config["projects"]["alpha"]["runner"]
    alpha["situations"]["start_ticket"] = {"profile": "work", "prepare": ["local"]}

    assert problems_of(minimal_config) == [
        ("projects.alpha.runner.situations.start_ticket.prepare.0", Kind.UNKNOWN_REFERENCE)
    ]


@pytest.mark.parametrize(
    ("runner", "path"),
    [
        (
            {"profiles": {"implement": {"image": "x", "workdir": "{bogus}"}}},
            "runner.profiles.implement.workdir",
        ),
        (
            {
                "profiles": {
                    "implement": {"image": "x", "mounts": [{"source": "{a}", "target": "/w"}]}
                }
            },
            "runner.profiles.implement.mounts.0.source",
        ),
        (
            {
                "profiles": {
                    "implement": {"image": "x", "mounts": [{"source": "/w", "target": "{b}"}]}
                }
            },
            "runner.profiles.implement.mounts.0.target",
        ),
        (
            {
                "profiles": {
                    "implement": {"image": "x", "env": {"DOCKER_HOST": "tcp://{host}:2375"}}
                }
            },
            "runner.profiles.implement.env.DOCKER_HOST",
        ),
        (
            {"maintenance": {"save-partial-state": {"image": "x", "argv": ["-c", "git -C {dir}"]}}},
            "runner.maintenance.save-partial-state.argv.1",
        ),
        (
            {"maintenance": {"save-partial-state": {"image": "x", "workdir": "milestones/{x}"}}},
            "runner.maintenance.save-partial-state.workdir",
        ),
        (
            {
                "profiles": {"implement": {"image": "x"}},
                "situations": {
                    "resume_ticket": {"profile": "implement", "extra_argv": ["--{mode}"]}
                },
            },
            "runner.situations.resume_ticket.extra_argv.0",
        ),
        ({"sidecar": {"env": {"A": "{c}"}}}, "runner.sidecar.env.A"),
        (
            {
                "sidecar": {
                    "image": "docker:dind",
                    "readiness": {**READINESS, "argv": ["docker", "-H", "tcp://{d}:2375", "info"]},
                }
            },
            "runner.sidecar.readiness.argv.2",
        ),
    ],
)
def test_an_unknown_placeholder_is_refused_in_every_template(
    minimal_config: dict[str, Any], problems_of: ProblemsOf, runner: dict[str, Any], path: str
) -> None:
    minimal_config["runner"] |= runner

    assert problems_of(minimal_config) == [(path, Kind.UNKNOWN_PLACEHOLDER)]


def test_an_unknown_placeholder_is_still_named_when_a_later_profile_has_a_command(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["runner"]["profiles"] = {
        "first": {"image": "x", "workdir": "{bogus}"},
        "second": {"image": "x", "argv": ["/run"]},
    }

    assert problems_of(minimal_config) == [
        ("runner.profiles.first.workdir", Kind.UNKNOWN_PLACEHOLDER)
    ]


def test_an_unknown_placeholder_is_refused_in_the_container_and_sidecar_names(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["runner"] |= {"container_name": "r-{run}", "sidecar": {"name": "s-{id}"}}

    assert problems_of(minimal_config) == [
        ("runner.container_name", Kind.UNKNOWN_PLACEHOLDER),
        ("runner.sidecar.name", Kind.UNKNOWN_PLACEHOLDER),
    ]


def test_an_unknown_placeholder_is_refused_in_a_branch_pattern(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["projects"]["alpha"]["branch_pattern"] = "m-{n}"

    assert problems_of(minimal_config) == [
        ("projects.alpha.branch_pattern", Kind.UNKNOWN_PLACEHOLDER)
    ]


def test_an_unknown_placeholder_is_refused_in_a_project_profile(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["projects"]["alpha"]["runner"]["profiles"]["implement"] = {
        "image": "x",
        "argv": ["{nope}"],
    }

    assert problems_of(minimal_config) == [
        ("projects.alpha.runner.profiles.implement.argv.0", Kind.UNKNOWN_PLACEHOLDER)
    ]


def test_every_unknown_placeholder_of_one_element_is_named(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"]["profiles"] = {
        "implement": {"image": "x", "argv": ["/implement-ticket", "{one}-{ticket}-{two}"]}
    }

    problems = refused(minimal_config)

    assert [(p.path, p.kind) for p in problems] == [
        ("runner.profiles.implement.argv.1", Kind.UNKNOWN_PLACEHOLDER)
    ]
    assert "{one}" in problems[0].message
    assert "{two}" in problems[0].message
    assert "{ticket}" not in problems[0].message


def test_a_profile_asking_for_a_sidecar_without_an_image_is_refused(
    minimal_config: dict[str, Any], refused: Refused
) -> None:
    minimal_config["runner"] |= {
        "profiles": {"implement": {"image": "x", "sidecar": True}},
        "sidecar": {"readiness": READINESS},
    }

    problems = refused(minimal_config)

    assert [(p.path, p.kind) for p in problems] == [("runner.sidecar.image", Kind.MISSING)]
    assert "implement" in problems[0].message


def test_a_profile_asking_for_a_sidecar_without_a_readiness_probe_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["runner"] |= {
        "profiles": {"implement": {"image": "x", "sidecar": True}},
        "sidecar": {"image": "docker:dind"},
    }

    assert problems_of(minimal_config) == [("runner.sidecar.readiness", Kind.MISSING)]


def test_a_project_profile_asking_for_a_sidecar_needs_the_sidecar_too(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["runner"]["sidecar"] = {"readiness": READINESS}
    minimal_config["projects"]["alpha"]["runner"]["profiles"]["address"] = {
        "image": "x",
        "sidecar": True,
    }

    assert problems_of(minimal_config) == [("runner.sidecar.image", Kind.MISSING)]


def test_no_sidecar_is_needed_when_no_profile_asks_for_one(minimal_config: dict[str, Any]) -> None:
    assert "sidecar" not in minimal_config["runner"]

    from_mapping(minimal_config)


def test_telegram_as_a_channel_needs_its_variables(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["notifications"] = {"channels": ["telegram"]}

    assert problems_of(minimal_config) == [
        ("notifications.telegram.chat_id_env", Kind.MISSING),
        ("notifications.telegram.token_env", Kind.MISSING),
    ]


def test_telegram_variables_are_not_needed_without_the_channel(
    minimal_config: dict[str, Any],
) -> None:
    minimal_config["notifications"] = {"channels": []}

    from_mapping(minimal_config)


def test_a_file_breaking_several_rules_reports_them_all_with_the_key_level_faults(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["reconcile"] = {"interval": "10s"}
    minimal_config["runner"] |= {
        "profiles": {"implement": {"image": "x", "argv": ["{ticket_title}"], "sidecar": True}},
        "sidecar": {"readiness": READINESS},
        "situations": {
            "start_ticket": {"profile": "implement", "prepare": ["gone"]},
            "address_review": "adress",
        },
    }
    minimal_config["notifications"] = {"channels": ["telegram"]}

    assert set(problems_of(minimal_config)) == {
        ("reconcile.interval", Kind.OUT_OF_RANGE),
        ("runner.profiles.implement.argv.0", Kind.UNKNOWN_PLACEHOLDER),
        ("runner.situations.address_review", Kind.UNKNOWN_REFERENCE),
        ("runner.situations.start_ticket.prepare.0", Kind.UNKNOWN_REFERENCE),
        ("runner.sidecar.image", Kind.MISSING),
        ("notifications.telegram.token_env", Kind.MISSING),
        ("notifications.telegram.chat_id_env", Kind.MISSING),
    }


def test_a_situation_resolving_for_no_profile_in_one_project_is_refused_with_its_path(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    with_beta(minimal_config)
    del minimal_config["projects"]["beta"]["runner"]["situations"]["address_review"]

    assert problems_of(minimal_config) == [
        ("projects.beta.runner.situations.address_review", Kind.MISSING)
    ]


def test_a_situation_left_to_each_project_may_be_missing_from_the_global_table(
    minimal_config: dict[str, Any],
) -> None:
    assert "situations" not in minimal_config["runner"]

    from_mapping(minimal_config)


def test_a_global_situation_may_be_missing_while_no_project_needs_it(
    minimal_config: dict[str, Any],
) -> None:
    del minimal_config["projects"]

    assert from_mapping(minimal_config).projects == {}


def test_a_project_profile_without_an_image_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["projects"]["alpha"]["runner"]["profiles"]["implement"] = {"timeout": "1h"}

    assert problems_of(minimal_config) == [
        ("projects.alpha.runner.profiles.implement.image", Kind.MISSING)
    ]


def test_a_project_maintenance_profile_without_an_image_is_refused(
    minimal_config: dict[str, Any], problems_of: ProblemsOf
) -> None:
    minimal_config["projects"]["alpha"]["runner"]["maintenance"] = {
        "save-partial-state": {"timeout": "1m"}
    }

    assert problems_of(minimal_config) == [
        ("projects.alpha.runner.maintenance.save-partial-state.image", Kind.MISSING)
    ]
