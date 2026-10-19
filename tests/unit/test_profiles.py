from datetime import timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from orchestrator.core.model.values import (
    Attempt,
    InvalidValue,
    Milestone,
    ProjectId,
    SessionId,
    SidecarName,
    TicketKey,
    WorkspacePath,
)
from orchestrator.core.session.profiles import (
    PLACEHOLDERS,
    SITUATIONS,
    MissingValue,
    NotASituation,
    Resolution,
    SituationSpec,
    SituationWithoutProfile,
    UnknownPlaceholder,
    UnknownProfile,
    Value,
    placeholders_in,
    render,
    render_text,
    resolve_situation,
)

TICKET = TicketKey("ALPHA-12")
MILESTONE = Milestone("M3")
ALL_VALUES: dict[str, Value] = {
    "ticket": TICKET,
    "project": ProjectId("alpha"),
    "milestone": MILESTONE,
    "session": SessionId("alpha-m3-1"),
    "attempt": Attempt(2),
    "workspace": WorkspacePath("/srv/ws"),
    "sidecar": SidecarName("db"),
}

ticket_keys = st.from_regex(r"[A-Z][A-Z0-9]+-[0-9]+", fullmatch=True).map(TicketKey)
milestones = st.from_regex(r"M[0-9]+", fullmatch=True).map(Milestone)


def test_the_placeholders_are_a_closed_set() -> None:
    assert {
        "ticket",
        "project",
        "milestone",
        "milestone_lower",
        "session",
        "attempt",
        "workspace",
        "sidecar",
    } == PLACEHOLDERS


@pytest.mark.parametrize(
    ("ticket", "expected"),
    [
        ("ALPHA-12", ["/implement-ticket", "ALPHA-12"]),
        ("ALPHA-12 --resume", None),
        ("ALPHA-12;rm -rf /", None),
    ],
)
@pytest.mark.scenario("M0-S08")
def test_a_value_fills_its_placeholder_and_never_adds_an_argument(
    ticket: str, expected: list[str] | None
) -> None:
    """A value fills its placeholder and never adds an argument."""
    template = ["/implement-ticket", "{ticket}"]

    if expected is None:
        with pytest.raises(InvalidValue) as refused:
            render(template, {"ticket": TicketKey(ticket)})

        assert (refused.value.value, refused.value.kind) == (ticket, TicketKey)
        assert str(refused.value) == f"{ticket!r} is not a valid TicketKey"
    else:
        assert render(template, {"ticket": TicketKey(ticket)}) == expected


def test_render_keeps_each_argument_in_place() -> None:
    result = render(
        ["run", "--session={session}", "{project}:{milestone_lower}", "plain"], ALL_VALUES
    )

    assert result == ["run", "--session=alpha-m3-1", "alpha:m3", "plain"]


def test_render_text_fills_a_repeated_placeholder() -> None:
    text = "{workspace}/{project}/{project}-{attempt}"

    assert render_text(text, ALL_VALUES) == "/srv/ws/alpha/alpha-2"


def test_render_text_fills_the_lowercase_milestone_and_the_milestone() -> None:
    assert render_text("{milestone}-{milestone_lower}", ALL_VALUES) == "M3-m3"


def test_render_returns_a_text_without_placeholder_unchanged() -> None:
    assert render_text("no placeholder; $HOME `x`", {}) == "no placeholder; $HOME `x`"
    assert render([], {}) == []


def test_a_placeholder_without_value_is_an_error() -> None:
    with pytest.raises(MissingValue) as refused:
        render(["{ticket}", "{session}"], {"ticket": TICKET})

    assert refused.value.name == "session"
    assert str(refused.value) == "no value for the placeholder {session}"


def test_a_placeholder_outside_the_closed_set_is_an_error() -> None:
    with pytest.raises(UnknownPlaceholder) as refused:
        render_text("{ticket_title}", ALL_VALUES)

    assert refused.value.name == "ticket_title"
    assert str(refused.value) == "unknown placeholder {ticket_title}"


def test_a_raw_string_is_not_a_value() -> None:
    with pytest.raises(InvalidValue) as refused:
        render(["{ticket}"], {"ticket": "ALPHA-12 --resume"})  # type: ignore[dict-item]

    assert (refused.value.value, refused.value.kind) == ("ALPHA-12 --resume", TicketKey)


def test_a_value_of_another_type_is_refused() -> None:
    with pytest.raises(InvalidValue) as refused:
        render(["{ticket}"], {"ticket": MILESTONE})

    assert (refused.value.value, refused.value.kind) == (MILESTONE, TicketKey)


def test_placeholders_in_reports_unknown_tokens_too() -> None:
    assert placeholders_in("{ticket_title}") == ("ticket_title",)
    assert "ticket_title" not in PLACEHOLDERS


def test_placeholders_in_lists_each_name_once_in_order() -> None:
    text = "{b} x {ticket} {b} {milestone_lower}"

    assert placeholders_in(text) == ("b", "ticket", "milestone_lower")


def test_placeholders_in_finds_none_in_plain_text() -> None:
    assert placeholders_in("plain } { text") == ()


@given(ticket=ticket_keys, milestone=milestones)
def test_render_keeps_element_count(ticket: TicketKey, milestone: Milestone) -> None:
    template = ["tool", "{ticket}", "--m={milestone}", "{ticket}{milestone_lower}", "fixed"]

    result = render(template, {"ticket": ticket, "milestone": milestone})

    assert len(result) == len(template)


@given(ticket=ticket_keys, milestone=milestones)
def test_render_never_leaks_another_value(ticket: TicketKey, milestone: Milestone) -> None:
    template = ["fixed", "{ticket}", "<{ticket}>", "[{milestone}]", "{milestone_lower}"]

    result = render(template, {"ticket": ticket, "milestone": milestone})

    assert result == ["fixed", str(ticket), f"<{ticket}>", f"[{milestone}]", milestone.lower]


DEFAULT_TIMEOUT = timedelta(hours=3)
SPECS = {name: SituationSpec(profile="implement") for name in SITUATIONS}


def test_the_four_situations_are_known() -> None:
    assert SITUATIONS == ("start_ticket", "resume_ticket", "address_review", "publish_milestone")


def test_a_situation_resolves_to_its_profile_with_defaults() -> None:
    resolved = resolve_situation("start_ticket", SPECS, {"implement": None}, DEFAULT_TIMEOUT)

    assert resolved == Resolution(
        profile="implement", extra_argv=(), prepare=(), timeout=DEFAULT_TIMEOUT
    )


def test_the_timeout_is_the_situation_one_then_the_profile_one_then_the_default() -> None:
    profiles = {"implement": timedelta(hours=2)}
    own = {"start_ticket": SituationSpec(profile="implement", timeout=timedelta(hours=1))}

    from_situation = resolve_situation("start_ticket", own, profiles, DEFAULT_TIMEOUT)
    from_profile = resolve_situation("start_ticket", SPECS, profiles, DEFAULT_TIMEOUT)
    from_default = resolve_situation("start_ticket", SPECS, {"implement": None}, DEFAULT_TIMEOUT)

    assert from_situation.timeout == timedelta(hours=1)
    assert from_profile.timeout == timedelta(hours=2)
    assert from_default.timeout == DEFAULT_TIMEOUT


def test_extra_arguments_and_maintenance_steps_are_kept_in_order() -> None:
    specs = {
        "resume_ticket": SituationSpec(
            profile="implement", extra_argv=("--resume", "--fast"), prepare=("save", "clean")
        )
    }

    resolved = resolve_situation("resume_ticket", specs, {"implement": None}, DEFAULT_TIMEOUT)

    assert resolved.extra_argv == ("--resume", "--fast")
    assert resolved.prepare == ("save", "clean")


def test_a_situation_without_a_spec_does_not_resolve() -> None:
    with pytest.raises(SituationWithoutProfile) as refused:
        resolve_situation("address_review", {}, {"implement": None}, DEFAULT_TIMEOUT)

    assert refused.value.situation == "address_review"
    assert str(refused.value) == "the situation address_review names no profile"


def test_a_situation_naming_an_unknown_profile_does_not_resolve() -> None:
    with pytest.raises(UnknownProfile) as refused:
        resolve_situation(
            "start_ticket", {"start_ticket": SituationSpec(profile="ghost")}, {}, DEFAULT_TIMEOUT
        )

    assert (refused.value.situation, refused.value.profile) == ("start_ticket", "ghost")
    assert str(refused.value) == "the situation start_ticket names the unknown profile 'ghost'"


def test_an_unknown_situation_does_not_resolve() -> None:
    with pytest.raises(NotASituation) as refused:
        resolve_situation("deploy", SPECS, {"implement": None}, DEFAULT_TIMEOUT)

    assert refused.value.situation == "deploy"
    assert str(refused.value) == "'deploy' is not a situation"
