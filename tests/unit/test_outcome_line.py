import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from orchestrator.core.model.values import TicketKey
from orchestrator.core.session.outcome_line import (
    Blocked,
    DoneForTicket,
    DoneWithPullRequests,
    OutcomeLine,
    Stopped,
    Unparsable,
    parse_outcome_line,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("DONE: ALPHA-10 In Review", DoneForTicket(TicketKey("ALPHA-10")), id="done"),
        pytest.param(
            "DONE: ALPHA-10 In Review\nthe details follow",
            DoneForTicket(TicketKey("ALPHA-10")),
            id="done-with-body",
        ),
        pytest.param(
            "DONE: ALPHA-10 In Review\n\nmore\nlines",
            DoneForTicket(TicketKey("ALPHA-10")),
            id="done-with-several-lines",
        ),
        pytest.param(
            "BLOCKED: Which rounding applies?", Blocked("Which rounding applies?"), id="blocked"
        ),
        pytest.param("BLOCKED: first line\nsecond", Blocked("first line"), id="blocked-with-body"),
        pytest.param("BLOCKED:  a  q ", Blocked(" a  q "), id="blocked-text-kept-as-written"),
        pytest.param("STOPPED:  a  r ", Stopped(" a  r "), id="stopped-text-kept-as-written"),
        pytest.param(
            "STOPPED: the spec is ambiguous", Stopped("the spec is ambiguous"), id="stopped"
        ),
        pytest.param("DONE: 2 pull requests", DoneWithPullRequests(2), id="count-2"),
        pytest.param("DONE: 1 pull requests", DoneWithPullRequests(1), id="count-1"),
        pytest.param("DONE: 12 pull requests", DoneWithPullRequests(12), id="count-12"),
    ],
)
def test_a_line_of_the_grammar_is_parsed(text: str, expected: OutcomeLine) -> None:
    assert parse_outcome_line(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("", id="empty"),
        pytest.param("\n", id="newline-only"),
        pytest.param("   ", id="spaces-only"),
        pytest.param("ALPHA-10 is done and in review", id="free-text"),
        pytest.param("\nDONE: ALPHA-10 In Review", id="done-on-the-second-line"),
        pytest.param("Done.\nDONE: ALPHA-10 In Review", id="done-after-a-first-line"),
        pytest.param("done: ALPHA-10 In Review", id="lowercase-prefix"),
        pytest.param("Done: ALPHA-10 In Review", id="capitalised-prefix"),
        pytest.param("blocked: Which rounding?", id="lowercase-blocked"),
        pytest.param("stopped: no", id="lowercase-stopped"),
        pytest.param("DONE:ALPHA-10 In Review", id="missing-space-done"),
        pytest.param("BLOCKED:Which rounding?", id="missing-space-blocked"),
        pytest.param("STOPPED:reason", id="missing-space-stopped"),
        pytest.param("DONE:  ALPHA-10 In Review", id="two-spaces-after-colon"),
        pytest.param("DONE: ALPHA-10 In Review.", id="trailing-text"),
        pytest.param("DONE: ALPHA-10 In Review and tested", id="trailing-words"),
        pytest.param("DONE: ALPHA-10 In review", id="review-case"),
        pytest.param("DONE: ALPHA-10  In Review", id="double-space-before-in"),
        pytest.param("DONE: ALPHA-10 In Review ", id="trailing-space"),
        pytest.param("DONE: ALPHA-10 In Review\r", id="trailing-carriage-return"),
        pytest.param("BLOCKED: Which rounding?\r", id="blocked-trailing-carriage-return"),
        pytest.param("BLOCKED: Which\rrounding?", id="blocked-inner-carriage-return"),
        pytest.param("STOPPED: the spec is ambiguous\r", id="stopped-trailing-carriage-return"),
        pytest.param("STOPPED: the spec\ris ambiguous", id="stopped-inner-carriage-return"),
        pytest.param("DONE: 2 pull requests\r", id="count-trailing-carriage-return"),
        pytest.param(" DONE: ALPHA-10 In Review", id="leading-space"),
        pytest.param("\tDONE: ALPHA-10 In Review", id="leading-tab"),
        pytest.param("DONE: alpha-10 In Review", id="lowercase-key"),
        pytest.param("DONE: ALPHA10 In Review", id="key-without-number-part"),
        pytest.param("DONE: A-10 In Review", id="key-too-short"),
        pytest.param("DONE: ALPHA-10-11 In Review", id="key-with-two-numbers"),
        pytest.param("DONE:  In Review", id="empty-key"),
        pytest.param("DONE: ALPHA-10", id="done-without-in-review"),
        pytest.param("DONE: ALPHA-\uff11\uff10 In Review", id="fullwidth-digits-in-key"),
        pytest.param("DONE: 0 pull requests", id="count-0"),
        pytest.param("DONE: -1 pull requests", id="count-negative"),
        pytest.param("DONE: two pull requests", id="count-in-words"),
        pytest.param("DONE: 02 pull requests", id="count-leading-zero"),
        pytest.param("DONE: \u0662 pull requests", id="count-arabic-digit"),
        pytest.param("DONE: 2 pull request", id="count-singular"),
        pytest.param("DONE: 2 pull requests!", id="count-trailing-text"),
        pytest.param("DONE: 2 Pull Requests", id="count-case"),
        pytest.param("DONE: 2  pull requests", id="count-double-space"),
        pytest.param("DONE: 2 pull requests ", id="count-trailing-space"),
        pytest.param("STOPPED:", id="stopped-without-reason"),
        pytest.param("STOPPED: ", id="stopped-with-a-space"),
        pytest.param("BLOCKED:", id="blocked-without-question"),
        pytest.param("BLOCKED:    ", id="blocked-with-only-spaces"),
        pytest.param("BLOCKED: \t ", id="blocked-with-spaces-and-tab"),
        pytest.param("BLOCKED", id="blocked-without-colon"),
        pytest.param("DONE", id="done-alone"),
    ],
)
def test_a_line_outside_the_grammar_is_unparsable(text: str) -> None:
    assert parse_outcome_line(text) == Unparsable()


def test_a_very_long_line_is_parsed_whole() -> None:
    question = "q" * 100_000

    assert parse_outcome_line(f"BLOCKED: {question}") == Blocked(question)


_GRAMMAR = re.compile(
    r"(?:DONE: [A-Z][A-Z0-9]+-[0-9]+ In Review"
    r"|DONE: [1-9][0-9]{0,8} pull requests"
    r"|(?:BLOCKED|STOPPED): [^\n\r]*[^\s][^\n\r]*)"
)


@given(st.text())
def test_the_parser_never_raises(text: str) -> None:
    parse_outcome_line(text)


@given(st.text())
def test_only_a_first_line_of_the_grammar_gives_a_parsed_line(text: str) -> None:
    first_line = text.split("\n")[0]
    parsed = parse_outcome_line(text)

    assert isinstance(parsed, Unparsable) == (_GRAMMAR.fullmatch(first_line) is None)


@given(st.text().filter(lambda text: not text.startswith(("DONE: ", "BLOCKED: ", "STOPPED: "))))
def test_a_text_without_an_exact_prefix_is_unparsable(text: str) -> None:
    assert parse_outcome_line(text) == Unparsable()


@given(st.text(alphabet=st.characters(blacklist_characters="\n")), st.text())
def test_only_the_first_line_counts(first: str, rest: str) -> None:
    assert parse_outcome_line(f"{first}\n{rest}") == parse_outcome_line(first)


def test_a_count_of_nine_digits_is_parsed() -> None:
    assert parse_outcome_line("DONE: 999999999 pull requests") == DoneWithPullRequests(999_999_999)


@pytest.mark.parametrize("digits", [10, 5000], ids=["ten-digits", "beyond-int-conversion-limit"])
def test_a_count_too_long_to_be_a_count_is_unparsable(digits: int) -> None:
    assert parse_outcome_line(f"DONE: {'9' * digits} pull requests") == Unparsable()
