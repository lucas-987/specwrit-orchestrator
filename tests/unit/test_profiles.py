import pytest
from hypothesis import given
from hypothesis import strategies as st

from orchestrator.core.profiles import (
    PLACEHOLDERS,
    MissingValue,
    UnknownPlaceholder,
    Value,
    placeholders_in,
    render,
    render_text,
)
from orchestrator.core.values import (
    Attempt,
    InvalidValue,
    Milestone,
    ProjectId,
    SessionId,
    SidecarName,
    TicketKey,
    WorkspacePath,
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
        with pytest.raises(InvalidValue, match="not a ticket key"):
            render(template, {"ticket": TicketKey(ticket)})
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
    with pytest.raises(MissingValue, match="session"):
        render(["{ticket}", "{session}"], {"ticket": TICKET})


def test_a_placeholder_outside_the_closed_set_is_an_error() -> None:
    with pytest.raises(UnknownPlaceholder, match="ticket_title"):
        render_text("{ticket_title}", ALL_VALUES)


def test_a_raw_string_is_not_a_value() -> None:
    with pytest.raises(InvalidValue, match="ticket"):
        render(["{ticket}"], {"ticket": "ALPHA-12 --resume"})  # type: ignore[dict-item]


def test_a_value_of_another_type_is_refused() -> None:
    with pytest.raises(InvalidValue, match="ticket"):
        render(["{ticket}"], {"ticket": MILESTONE})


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
