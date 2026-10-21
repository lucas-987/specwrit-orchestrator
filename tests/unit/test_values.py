import dataclasses

import pytest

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


def assert_refused(kind: type, raw: object, hint: str | None = None) -> None:
    with pytest.raises(InvalidValue) as refused:
        kind(raw)

    detail = "" if hint is None else f" ({hint})"
    assert (refused.value.value, refused.value.kind, refused.value.hint) == (raw, kind, hint)
    assert str(refused.value) == f"{raw!r} is not a valid {kind.__name__}{detail}"


@pytest.mark.parametrize("text", ["ALPHA-12", "A1-1", "AB-0", "X9Y-100"])
def test_ticket_key_accepts_its_shape(text: str) -> None:
    assert str(TicketKey(text)) == text


@pytest.mark.parametrize(
    "text",
    [
        "ALPHA-12 --resume",
        "ALPHA-12;rm -rf /",
        "alpha-12",
        "A-1",
        "ALPHA-",
        "ALPHA-12\n",
        "-ALPHA-12",
        "ALPHA_1-2",
        "",
    ],
)
def test_ticket_key_refuses_other_shapes(text: str) -> None:
    assert_refused(TicketKey, text)


@pytest.mark.parametrize(
    ("text", "number"), [("ALPHA-12", 12), ("A1-1", 1), ("AB-0", 0), ("X9Y-100", 100)]
)
def test_ticket_key_has_the_number_after_its_dash(text: str, number: int) -> None:
    assert TicketKey(text).number == number


@pytest.mark.parametrize(
    ("text", "project"), [("ALPHA-12", "ALPHA"), ("A1-1", "A1"), ("X9Y-100", "X9Y")]
)
def test_ticket_key_has_the_project_before_its_dash(text: str, project: str) -> None:
    assert TicketKey(text).project == project


@pytest.mark.parametrize(("text", "number"), [("M3", 3), ("M0", 0), ("M12", 12)])
def test_milestone_has_its_number(text: str, number: int) -> None:
    assert Milestone(text).number == number


def test_milestone_has_a_lowercase_form() -> None:
    milestone = Milestone("M3")

    assert str(milestone) == "M3"
    assert milestone.lower == "m3"


@pytest.mark.parametrize("text", ["m3", "M", "M3a", "M-3", "M3\n", " M3", ""])
def test_milestone_refuses_other_shapes(text: str) -> None:
    assert_refused(Milestone, text)


@pytest.mark.parametrize("text", ["alpha", "a", "A.b_c-d", "0abc", "x.y"])
def test_project_id_accepts_configuration_ids(text: str) -> None:
    assert str(ProjectId(text)) == text


@pytest.mark.parametrize("text", ["", "-a", ".a", "_a", "a b", "a/b", "a;b", "a\n", "é"])
def test_project_id_refuses_other_shapes(text: str) -> None:
    assert_refused(ProjectId, text)


@pytest.mark.parametrize("text", ["alpha-m3-1", "s.1", "A"])
def test_session_id_accepts_its_shape(text: str) -> None:
    assert str(SessionId(text)) == text


@pytest.mark.parametrize("text", ["", "-s", "a b", "a/b", "a;b", "$(x)"])
def test_session_id_refuses_other_shapes(text: str) -> None:
    assert_refused(SessionId, text)


@pytest.mark.parametrize("number", [1, 2, 99])
def test_attempt_accepts_positive_integers(number: int) -> None:
    assert str(Attempt(number)) == str(number)


@pytest.mark.parametrize("number", [0, -1, True, "1", 1.5])
def test_attempt_refuses_other_values(number: object) -> None:
    assert_refused(Attempt, number, "a positive integer")


@pytest.mark.parametrize("text", ["/", "/srv/workspace", "/a/b.c_d-e", "/srv/ws/"])
def test_workspace_path_accepts_absolute_paths(text: str) -> None:
    assert str(WorkspacePath(text)) == text


@pytest.mark.parametrize(
    "text", ["", "srv/ws", "./ws", "/srv/ws with space", "/srv/$HOME", "/a;b", "/a\n"]
)
def test_workspace_path_refuses_other_shapes(text: str) -> None:
    assert_refused(WorkspacePath, text)


@pytest.mark.parametrize("text", ["/srv/..", "/../x"])
def test_workspace_path_refuses_a_parent_segment(text: str) -> None:
    assert_refused(WorkspacePath, text, "no '..' segment")


def test_a_refusal_says_the_value_the_type_and_what_the_shape_requires() -> None:
    with pytest.raises(InvalidValue) as refused:
        Attempt(0)

    assert str(refused.value) == "0 is not a valid Attempt (a positive integer)"


@pytest.mark.parametrize("text", ["db", "postgres-16", "a.b_c"])
def test_sidecar_name_accepts_its_shape(text: str) -> None:
    assert str(SidecarName(text)) == text


@pytest.mark.parametrize("text", ["", "-db", "a b", "a/b", "a;b"])
def test_sidecar_name_refuses_other_shapes(text: str) -> None:
    assert_refused(SidecarName, text)


def test_values_are_frozen() -> None:
    key = TicketKey("ALPHA-1")

    with pytest.raises(dataclasses.FrozenInstanceError):
        key.text = "ALPHA-2"  # type: ignore[misc]


def test_non_string_input_is_refused_as_invalid_value() -> None:
    assert_refused(TicketKey, 12)
