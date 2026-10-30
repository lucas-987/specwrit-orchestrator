"""What a fixture must not hold, found in the text of a recording: the scan the fixture tests run
without naming any real value, since a real name written here would be published too."""

import re
from typing import Any

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# `git@github.com` is the user of the SSH clone URLs of a repository, not an address.
PLACEHOLDER_EMAIL = re.compile(r"(?:service|person-\d+)@example\.org|git@github\.com")
HOST = re.compile(r"https?://([\w.-]+)")
# A site host written without a scheme, in a text or a header.
BARE_HOST = re.compile(r"[\w-]+(?:\.[\w-]+)*\.atlassian\.net")
# A real Atlassian account id, plain or url-encoded, or the legacy form.
ACCOUNT_ID = re.compile(r"\b[0-9a-f]{24}\b|\b\d{5,6}(?::|%3A)[0-9a-f-]{36}\b")
PLACEHOLDER_ACCOUNT = re.compile(r"account-\d+")
ACCOUNT_REFERENCE = re.compile(r"accountId=([^&\"\\\s]+)")
TOKEN = re.compile(
    r"ATATT|ghp_|gho_|ghs_|github_pat_|Basic [A-Za-z0-9+/=]{12,}|Bearer [A-Za-z0-9_.-]{12,}"
)
JIRA_HOSTS = {"example.atlassian.net"}
GITHUB_HOSTS = {"api.github.com", "github.com", "docs.github.com", "avatars.githubusercontent.com"}


def account_ids(document: Any) -> list[str]:
    """Every value held by an `accountId` key."""
    if isinstance(document, dict):
        own = [value for key, value in document.items() if key == "accountId"]
        return [*own, *(found for value in document.values() for found in account_ids(value))]
    if isinstance(document, list):
        return [found for value in document for found in account_ids(value)]
    return []


PLACEHOLDER_LOGIN = re.compile(r"example-org|user-\d+")
REPOSITORY_REFERENCE = re.compile(r"repositories/(\d+)")
# The placeholders are counted from one; a real id has many digits.
SMALL = 1000


def ids_not_replaced(document: Any, text: str) -> list[str]:
    """The ids of the code host that are not the placeholders the sanitiser gives: a node id is
    `NODE-<id>`, a login is the owner or `user-<n>`, a repository in a URL has a small number."""
    found: list[str] = []
    pending = [document]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            if "node_id" in node and node["node_id"] != f"NODE-{node.get('id')}":
                found.append(f"node_id {node['node_id']}")
            login = node.get("login")
            if isinstance(login, str) and not PLACEHOLDER_LOGIN.fullmatch(login):
                found.append(f"login {login}")
            pending.extend(node.values())
    found.extend(
        f"repositories/{number}"
        for number in REPOSITORY_REFERENCE.findall(text)
        if int(number) >= SMALL
    )
    return found


def findings(text: str, document: Any, hosts: set[str]) -> dict[str, list[str]]:
    """What the recording holds that it must not; every list is empty for a clean one."""
    return {
        "e-mails": [
            found for found in EMAIL.findall(text) if not PLACEHOLDER_EMAIL.fullmatch(found)
        ],
        "hosts": sorted(
            {host for host in [*HOST.findall(text), *BARE_HOST.findall(text)] if host not in hosts}
        ),
        "account ids": [
            *ACCOUNT_ID.findall(text),
            *(found for found in account_ids(document) if not PLACEHOLDER_ACCOUNT.fullmatch(found)),
            *(
                found
                for found in ACCOUNT_REFERENCE.findall(text)
                if not PLACEHOLDER_ACCOUNT.fullmatch(found)
            ),
        ],
        "tokens": TOKEN.findall(text),
        "ids": ids_not_replaced(document, text),
    }


CLEAN: dict[str, list[str]] = {
    "e-mails": [],
    "hosts": [],
    "account ids": [],
    "tokens": [],
    "ids": [],
}
