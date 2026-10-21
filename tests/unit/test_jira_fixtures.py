import json
import re
from pathlib import Path

import pytest

from support.jira_replay import FIXTURES

FILES = sorted(FIXTURES.glob("*.json"))
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
HOST = re.compile(r"https?://([\w.-]+)")
ACCOUNT_ID = re.compile(r"\b[0-9a-f]{24}\b|\b\d{5,6}:[0-9a-f-]{36}\b|accountId")
TOKEN = re.compile(r"ATATT|ghp_|Basic [A-Za-z0-9+/=]{12,}")


def test_the_fixtures_are_found() -> None:
    assert FILES != []


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_a_fixture_holds_no_real_site_account_id_e_mail_or_token(path: Path) -> None:
    text = path.read_text(encoding="utf-8")

    found = {
        "e-mails": [match.group(0) for match in EMAIL.finditer(text)],
        "hosts": sorted({host for host in HOST.findall(text) if host != "example.atlassian.net"}),
        "account ids": [match.group(0) for match in ACCOUNT_ID.finditer(text)],
        "tokens": [match.group(0) for match in TOKEN.finditer(text)],
    }

    assert found == {"e-mails": [], "hosts": [], "account ids": [], "tokens": []}


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_a_fixture_says_whether_it_was_recorded_or_written_by_hand(path: Path) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))

    assert (document["origin"], bool(document["note"])) == ("handwritten", True)
