import json
import re
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent.parent / "fixtures" / "github"
FILES = sorted(FIXTURES.glob("*.json"))
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
HOST = re.compile(r"https?://([\w.-]+)")
TOKEN = re.compile(r"ghp_|gho_|ghs_|github_pat_|Bearer [A-Za-z0-9_.-]{12,}")
PUBLIC_HOSTS = {"api.github.com", "github.com", "docs.github.com"}
ORGANISATIONS = {"example-org", "forker"}
REPOSITORY = re.compile(r"(?://github\.com/|/repos/)([\w.-]+)/")


def test_the_fixtures_are_found() -> None:
    assert FILES != []


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_a_fixture_holds_no_e_mail_token_or_name_of_a_real_organisation(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    found = {
        "e-mails": [match.group(0) for match in EMAIL.finditer(text)],
        "hosts": sorted({host for host in HOST.findall(text) if host not in PUBLIC_HOSTS}),
        "tokens": [match.group(0) for match in TOKEN.finditer(text)],
        "organisations": sorted(set(REPOSITORY.findall(text)) - ORGANISATIONS),
    }

    assert found == {"e-mails": [], "hosts": [], "tokens": [], "organisations": []}


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_a_fixture_says_whether_it_was_recorded_or_written_by_hand(path: Path) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))

    assert (document["origin"], bool(document["note"])) == ("handwritten", True)
