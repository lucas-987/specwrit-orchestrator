import json
import re
from pathlib import Path

import pytest

from support.fixture_scan import CLEAN, GITHUB_HOSTS, findings

FIXTURES = Path(__file__).parent.parent / "fixtures" / "github"
FILES = sorted(FIXTURES.glob("*.json"))
ORGANISATIONS = {"example-org"}
REPOSITORY = re.compile(r"(?://github\.com/|/repos/)([\w.-]+)/")


def test_the_fixtures_are_found() -> None:
    assert FILES != []


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_a_fixture_holds_no_e_mail_token_or_name_of_a_real_organisation(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    assert findings(text, json.loads(text), GITHUB_HOSTS) == CLEAN
    assert sorted(set(REPOSITORY.findall(text)) - ORGANISATIONS) == []


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_a_fixture_is_a_recording_with_its_date_and_its_subject(path: Path) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))

    assert document["origin"] == "recorded"
    assert document["recorded_on"]
    assert document["note"]
