import json
from typing import Any

import pytest

from support.fixture_scan import CLEAN, GITHUB_HOSTS, JIRA_HOSTS, findings


def scan(document: Any, hosts: set[str] = JIRA_HOSTS) -> dict[str, list[str]]:
    return findings(json.dumps(document), document, hosts)


def test_a_document_with_placeholders_only_is_clean() -> None:
    document = {
        "self": "https://example.atlassian.net/rest/api/3/user?accountId=account-1",
        "accountId": "account-1",
        "emailAddress": "service@example.org",
        "other": "person-2@example.org",
        "ssh": "git@github.com:example-org/alpha.git",
    }

    assert scan(document, JIRA_HOSTS | GITHUB_HOSTS) == CLEAN


@pytest.mark.parametrize(
    ("document", "kind", "found"),
    [
        pytest.param(
            {"mail": "someone@elsewhere.test"}, "e-mails", ["someone@elsewhere.test"], id="e-mail"
        ),
        pytest.param({"url": "https://other.example/x"}, "hosts", ["other.example"], id="host"),
        pytest.param(
            {"header": "see acme.atlassian.net, not the placeholder"},
            "hosts",
            ["acme.atlassian.net"],
            id="bare-host",
        ),
        pytest.param({"accountId": "somebody"}, "account ids", ["somebody"], id="account-id-key"),
        pytest.param(
            {"self": "https://example.atlassian.net/user?accountId=somebody"},
            "account ids",
            ["somebody"],
            id="account-id-in-url",
        ),
        pytest.param(
            {"note": "100000:aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb"},
            "account ids",
            ["100000:aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb"],
            id="account-id-shape",
        ),
        pytest.param(
            {"note": "5b10a2844c20165700ede210"},
            "account ids",
            ["5b10a2844c20165700ede210"],
            id="legacy-account-id",
        ),
        pytest.param({"token": "ATATT3xFfGF0"}, "tokens", ["ATATT"], id="atlassian-token"),
        pytest.param({"token": "ghp_" + "a" * 36}, "tokens", ["ghp_"], id="github-token"),
        pytest.param(
            {"header": "Basic " + "QUJDREVGR0hJSktM"},
            "tokens",
            ["Basic QUJDREVGR0hJSktM"],
            id="basic",
        ),
    ],
)
def test_what_a_recording_must_not_hold_is_reported_under_its_kind(
    document: Any, kind: str, found: list[str]
) -> None:
    assert scan(document) == {**CLEAN, kind: found}
