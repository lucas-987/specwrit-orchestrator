import json
from pathlib import Path

import pytest

from support.fixture_scan import CLEAN, JIRA_HOSTS, findings
from support.jira_replay import FIXTURES

FILES = sorted(FIXTURES.glob("*.json"))

# The answers that cannot be recorded, with the reason each file gives: reading a workflow is
# reserved to Jira administrators, and a refused comment cannot be provoked in the throwaway
# project.
HANDWRITTEN = {"comment-test-6-forbidden", "workflows-test", "workflowscheme-project-test"}


def test_the_fixtures_are_found() -> None:
    assert FILES != []


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_a_fixture_holds_no_real_site_account_id_e_mail_or_token(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    assert findings(text, json.loads(text), JIRA_HOSTS) == CLEAN


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_a_fixture_is_recorded_or_handwritten_and_says_why(path: Path) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))

    assert document["origin"] in {"recorded", "handwritten"}
    assert document["note"]


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_a_recorded_fixture_has_its_date_and_a_handwritten_one_has_none(path: Path) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))

    assert ("recorded_on" in document) == (document["origin"] == "recorded")


def test_only_the_answers_that_cannot_be_provoked_or_recorded_are_handwritten() -> None:
    handwritten = {
        path.stem
        for path in FILES
        if json.loads(path.read_text(encoding="utf-8"))["origin"] == "handwritten"
    }

    assert handwritten == HANDWRITTEN
