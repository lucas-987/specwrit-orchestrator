"""Records the answers of Jira and GitHub that the adapters read, sanitised, as test fixtures.

Run it by hand against throwaway targets, never in CI:

    python scripts/record_fixtures.py --raw <folder outside the repository>

The credentials come from the environment, never from an argument:

    SWO_RECORD_JIRA_SITE          site URL of the Jira instance holding the throwaway project
    SWO_RECORD_JIRA_EMAIL         e-mail of the service account
    SWO_RECORD_JIRA_TOKEN         API token of the service account
    SWO_RECORD_GITHUB_TOKEN       token able to read the pull requests of the repository below
    SWO_RECORD_GITHUB_REPOSITORY  `owner/name` of the throwaway repository

The raw answers go to `--raw`, which must lie outside this repository. They are sanitised
before anything is written to `--fixtures` (default `tests/fixtures`): the site host, the
e-mails, the account ids, the names and the repository are replaced by placeholders, the same
one everywhere. Nothing is written when a real value is left.

What the throwaway targets hold (set up once, by hand):

- Jira project `TEST`, issue types Epic and Task, a workflow with the statuses and
  transitions the tracker mapping names. `TEST-1` is the Epic of milestone M1 (label `M1`)
  and `TEST-3` the one of M2. `TEST-2` is a Task of M1 in `In Review`; `TEST-4` a Task of
  M2 in `In Progress`, blocked by `TEST-2`; `TEST-5` a Task of M2 in `Ready`, blocked by
  `TEST-4`; `TEST-6` a Task of M1 in `Ready`, the one the script moves and comments (it
  leaves it in `Ready`, through `Block` and `Unblock`); `TEST-7` a Task of M2 in `Backlog`
  that never changed status.
- GitHub: branches `milestone-m1` to `milestone-m5` with pull requests: m1 merged, m2 open,
  m3 closed without merge, m4 merged then a second one open, m5 closed without merge then a
  second one open. No branch `milestone-m9`.

The script writes to the throwaway Jira project only (a start transition and a comment on
`TEST-6`, then `Block` and `Unblock` to put it back in `Ready`, also when a step fails) and never
to GitHub. The raw answers collected are kept even when the recording fails.

`--resanitise` rebuilds the fixtures from the raw answers of an earlier run, with no network
access, to apply a changed sanitising rule; the `note` and the date of a fixture already
recorded are kept. A raw answer that has no recorded fixture yet (one that replaces a handwritten
fixture) is a file `{"note", "recorded_on", "request", "response"}` like the ones the script keeps.

The workflow scheme and the workflow definition can only be read by a Jira administrator. The
script tries both reads with the account it is given and keeps the answer under the name its
status gives: `workflowscheme-project-test` and `workflows-test` for a 200,
`workflowscheme-project-test-forbidden` and `workflows-test-forbidden` for a 403. The workflow
names posted are the ones the scheme answers. Any other status stops the recording.
"""

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

PLACEHOLDER_HOST = "example.atlassian.net"
SERVICE_EMAIL = "service@example.org"
PLACEHOLDER_OWNER = "example-org"
PLACEHOLDER_REPOSITORY = "alpha"
PLACEHOLDER_LABEL = "example"
WORKFLOW_NAME = "SWO workflow"
SCHEME_NAME = "SWO workflow scheme"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

VARIABLES = (
    "SWO_RECORD_JIRA_SITE",
    "SWO_RECORD_JIRA_EMAIL",
    "SWO_RECORD_JIRA_TOKEN",
    "SWO_RECORD_GITHUB_TOKEN",
    "SWO_RECORD_GITHUB_REPOSITORY",
)
GITHUB_API = "https://api.github.com"
PROJECT = "TEST"
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


# Sanitising


@dataclass(frozen=True)
class Origin:
    """What is real in the answers and must not reach the repository."""

    host: str
    email: str
    owner: str
    repository: str


@dataclass
class Rules:
    texts: dict[str, str] = field(default_factory=dict)
    numbers: dict[int, int] = field(default_factory=dict)
    # Texts replaced only when they are a whole value, never inside a longer text.
    whole: dict[str, str] = field(default_factory=dict)
    # Real values to look for in a finished document, in the order they were met.
    hidden: list[str] = field(default_factory=list)
    # Numbers replaced as a whole word only, so a hash or a longer number is left alone.
    bounded: dict[str, str] = field(default_factory=dict)
    # The name of the site, which may stand alone in a text.
    label: str = ""

    def hide(self, real: str, placeholder: str) -> None:
        if real not in self.texts:
            self.texts[real] = placeholder
            self.hidden.append(real)

    def hide_word(self, real: str, placeholder: str) -> None:
        if real not in self.bounded:
            self.bounded[real] = placeholder
            self.hidden.append(real)


def _word(real: str) -> re.Pattern[str]:
    return re.compile(f"(?<![0-9A-Za-z]){re.escape(real)}(?![0-9A-Za-z])", re.IGNORECASE)


def discover(documents: Iterable[Any], origin: Origin) -> Rules:
    """The placeholder of every real value found in `documents`, numbered in the order met, so
    that the same value gets the same placeholder in every document."""
    rules = Rules(label=origin.host.split(".")[0])
    placeholders = " ".join(
        [PLACEHOLDER_HOST, SERVICE_EMAIL, PLACEHOLDER_OWNER, PLACEHOLDER_REPOSITORY]
    ).lower()
    if rules.label.lower() in placeholders:
        raise RecordingError(f'the site name "{rules.label}" is part of the placeholders')
    rules.hide(origin.host, PLACEHOLDER_HOST)
    rules.hidden.append(rules.label)
    rules.hide(origin.email, SERVICE_EMAIL)
    rules.hide(origin.owner, PLACEHOLDER_OWNER)
    rules.hide(origin.repository, PLACEHOLDER_REPOSITORY)
    accounts: dict[str, int] = {}
    entities: dict[int, int] = {}
    tokens: dict[str, int] = {}
    uuids: dict[str, int] = {}
    workflows: dict[str, int] = {}
    schemes: dict[str, int] = {}

    def numbered(base: str, known: dict[str, int], real: str) -> str:
        number = known.setdefault(real, len(known) + 1)
        return base if number == 1 else f"{base} {number}"

    stack = list(reversed(list(documents)))
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(reversed(node))
        elif isinstance(node, str) and UUID.fullmatch(node):
            # The identifier of a project, a workflow, a version or a rule on the site.
            number = uuids.setdefault(node, len(uuids) + 1)
            placeholder = f"00000000-0000-4000-8000-{number:012d}"
            rules.whole[node] = placeholder
            rules.hidden.append(node)
        elif isinstance(node, dict):
            if isinstance(node.get("accountId"), str):
                account = node["accountId"]
                number = accounts.setdefault(account, len(accounts) + 1)
                rules.hide(account, f"account-{number}")
                rules.hide(urllib.parse.quote(account, safe=""), f"account-{number}")
                if isinstance(node.get("displayName"), str):
                    rules.hide(node["displayName"], f"Person {number}")
                if isinstance(node.get("emailAddress"), str):
                    rules.hide(node["emailAddress"], f"person-{number}@example.org")
            if isinstance(node.get("nextPageToken"), str):
                # An opaque cursor, not a secret, but secret scanners take it for a key.
                number = tokens.setdefault(node["nextPageToken"], len(tokens) + 1)
                rules.whole[node["nextPageToken"]] = f"page-token-{number}"
            for name in _workflow_names(node):
                rules.hide(name, numbered(WORKFLOW_NAME, workflows, name))
            if isinstance(node.get("defaultWorkflow"), str) and isinstance(node.get("name"), str):
                # The name of a workflow or of a scheme can hold the name of a private project.
                rules.hide(node["name"], numbered(SCHEME_NAME, schemes, node["name"]))
            if isinstance(node.get("name"), str) and "transitions" in node and "statuses" in node:
                rules.hide(node["name"], numbered(WORKFLOW_NAME, workflows, node["name"]))
            if isinstance(node.get("node_id"), str) and isinstance(node.get("id"), int):
                # A user, a repository or a pull request of the code host: its ids identify it.
                number = entities.setdefault(node["id"], len(entities) + 1)
                rules.numbers[node["id"]] = number
                rules.hide_word(str(node["id"]), str(number))
                rules.hide(node["node_id"], f"NODE-{number}")
                if isinstance(node.get("login"), str):
                    rules.hide(node["login"], f"user-{number}")
            stack.extend(reversed(list(node.values())))
    return rules


def _workflow_names(node: Mapping[str, Any]) -> list[str]:
    """The workflow names a workflow scheme holds, in the order they are listed. The names posted
    to read the workflows are not learnt here: a refused read posts a stand-in that is no name."""
    names = []
    if isinstance(node.get("defaultWorkflow"), str):
        names.append(node["defaultWorkflow"])
    mappings = node.get("issueTypeMappings")
    if isinstance(mappings, dict):
        names.extend(name for name in mappings.values() if isinstance(name, str))
    return names


def sanitise(value: Any, rules: Rules) -> Any:
    if isinstance(value, dict):
        return {
            _text(key, rules): (
                {size: f"https://{PLACEHOLDER_HOST}/avatar/{size}" for size in value[key]}
                if key == "avatarUrls"
                else sanitise(value[key], rules)
            )
            for key in value
        }
    if isinstance(value, list):
        return [sanitise(item, rules) for item in value]
    if isinstance(value, str):
        return _text(value, rules)
    if isinstance(value, int) and not isinstance(value, bool):
        return rules.numbers.get(value, value)
    return value


def _text(text: str, rules: Rules) -> str:
    if text in rules.whole:
        return rules.whole[text]
    for real in sorted(rules.texts, key=len, reverse=True):
        text = text.replace(real, rules.texts[real])
    for real, placeholder in rules.bounded.items():
        text = _word(real).sub(placeholder, text)
    return _word(rules.label).sub(PLACEHOLDER_LABEL, text)


def leaks(value: Any, rules: Rules) -> list[str]:
    """The real values that `value` still holds, whatever their case."""
    text = json.dumps(value, ensure_ascii=False)
    return [real for real in rules.hidden if _word(real).search(text)]


# Fixture files


def fixture_document(
    *,
    origin_note: str,
    recorded_on: str,
    method: str,
    path: str,
    query: Mapping[str, str],
    request_body: Any,
    status: int,
    headers: Mapping[str, str],
    body: Any,
) -> dict[str, Any]:
    """The fixture of one exchange. Only the `Link` header of the answer is kept: the adapters
    read no other."""
    kept = {name.lower(): value for name, value in headers.items() if name.lower() == "link"}
    return {
        "origin": "recorded",
        "recorded_on": recorded_on,
        "note": origin_note,
        "request": {"method": method, "path": path, "query": dict(query), "body": request_body},
        "response": {"status": status, **({"headers": kept} if kept else {}), "body": body},
    }


def missing_variables(environ: Mapping[str, str]) -> list[str]:
    return [name for name in VARIABLES if not environ.get(name)]


# Transport


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    query: Mapping[str, str] = field(default_factory=dict)
    body: Any = None


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]
    body: Any


Transport = Callable[[Request], Response]


def http_transport(base: str, headers: Mapping[str, str]) -> Transport:
    def send(request: Request) -> Response:
        url = base + request.path
        if request.query:
            url += "?" + urllib.parse.urlencode(request.query)
        data = None if request.body is None else json.dumps(request.body).encode()
        extra = {} if data is None else {"Content-Type": "application/json"}
        prepared = urllib.request.Request(
            url, data=data, method=request.method, headers={**headers, **extra}
        )
        try:
            try:
                with urllib.request.urlopen(prepared, timeout=60) as answer:
                    status, received, raw = answer.status, dict(answer.headers), answer.read()
            except urllib.error.HTTPError as refused:
                status, received, raw = refused.code, dict(refused.headers), refused.read()
            return Response(status, received, json.loads(raw) if raw else None)
        except (OSError, ValueError) as failed:
            raise RecordingError(
                f"{request.method} {request.path}: no usable answer ({type(failed).__name__})"
            ) from failed

    return send


# Recording


class RecordingError(Exception):
    pass


@dataclass(frozen=True)
class Recording:
    folder: str
    name: str
    note: str
    request: Request
    response: Response


@dataclass
class Recorder:
    jira: Transport
    github: Transport
    github_unauthenticated: Transport
    recordings: list[Recording] = field(default_factory=list)

    def read(
        self,
        folder: str,
        name: str,
        request: Request,
        note: str,
        *,
        expect: int = 200,
        transport: Transport | None = None,
        keep: bool = True,
    ) -> Response:
        """Sends `request`; the exchange is kept as a fixture unless `keep` is false."""
        send = transport or (self.jira if folder == "jira" else self.github)
        response = send(request)
        if response.status != expect:
            raise RecordingError(
                f"{name}: {request.method} {request.path} answered {response.status}, "
                f"{expect} expected"
            )
        if keep:
            self.recordings.append(Recording(folder, name, note, request, response))
        return response

    def read_either(
        self, folder: str, request: Request, outcomes: Mapping[int, tuple[str, str]]
    ) -> Response:
        """Sends `request` and keeps the answer under the name and note that its status has in
        `outcomes`: an account is either allowed the read or refused it, and each answer is a
        fixture of its own."""
        send = self.jira if folder == "jira" else self.github
        response = send(request)
        if response.status not in outcomes:
            expected = " or ".join(str(status) for status in outcomes)
            raise RecordingError(
                f"{request.method} {request.path} answered {response.status}, {expected} expected"
            )
        name, note = outcomes[response.status]
        self.recordings.append(Recording(folder, name, note, request, response))
        return response


API = "/rest/api/3"
ISSUE_QUERY = {"fields": "status,created", "expand": "changelog"}
LEXORANK = "com.pyxis.greenhopper.jira:gh-lexo-rank"
MOVER = f"{PROJECT}-6"
SETTLE_TRIES = 15


def _search(
    jql: str,
    fields: Sequence[str],
    *,
    expand: str | None = None,
    size: int = 100,
    token: str | None = None,
) -> Request:
    body: dict[str, Any] = {"jql": jql, "fields": list(fields), "maxResults": size}
    if expand:
        body["expand"] = expand
    if token:
        body["nextPageToken"] = token
    return Request("POST", f"{API}/search/jql", body=body)


def record_jira(recorder: Recorder) -> None:
    read = recorder.read
    project = read(
        "jira",
        "project-test",
        Request("GET", f"{API}/project/{PROJECT}", {"expand": "issueTypes"}),
        "The project with its issue types.",
    )
    if project.body.get("key") != PROJECT:
        raise RecordingError(f"the project read is not {PROJECT}: nothing is written")
    read(
        "jira",
        "project-test-statuses",
        Request("GET", f"{API}/project/{PROJECT}/statuses"),
        "The statuses of the project, per issue type.",
    )
    read(
        "jira",
        "issuelinktype",
        Request("GET", f"{API}/issueLinkType"),
        "The link types of the site.",
    )
    fields = read(
        "jira",
        "field-rank",
        Request("GET", f"{API}/field"),
        "The fields of the site, among which the rank.",
    )
    rank = next(
        item["id"] for item in fields.body if (item.get("schema") or {}).get("custom") == LEXORANK
    )
    epics = read(
        "jira",
        "search-epics-test",
        _search(f'project = "{PROJECT}" AND issuetype = "Epic"', ["labels"]),
        "The Epics of the project, with their labels.",
    )
    first_page = read(
        "jira",
        "search-epics-test-first-page",
        _search(f'project = "{PROJECT}" AND issuetype = "Epic"', ["labels"], size=1),
        "The Epics of the project, one per page: the first page, which announces the next. The "
        "adapter asks for more per page; a throwaway project cannot fill one.",
    )
    second_page = read(
        "jira",
        "search-epics-test-second-page",
        _search(
            f'project = "{PROJECT}" AND issuetype = "Epic"',
            ["labels"],
            size=1,
            token=first_page.body["nextPageToken"],
        ),
        "The Epics of the project, one per page: the second page, which still announces a next "
        "one.",
    )
    read(
        "jira",
        "search-epics-test-third-page",
        _search(
            f'project = "{PROJECT}" AND issuetype = "Epic"',
            ["labels"],
            size=1,
            token=second_page.body["nextPageToken"],
        ),
        "The Epics of the project, one per page: the empty last page.",
    )
    parents = [epic["key"] for epic in epics.body["issues"] if epic["fields"]["labels"]]
    tasks = ["status", "issuelinks", "created", "parent", rank]

    def tickets(keys: Sequence[str]) -> Request:
        jql = (
            f'project = "{PROJECT}" AND issuetype = "Task" AND parent in ({", ".join(keys)})'
            " ORDER BY Rank ASC"
        )
        return _search(jql, tasks, expand="changelog")

    read(
        "jira",
        "search-tickets-test",
        tickets(parents),
        "The Tasks of every labelled Epic, with the first page of their changelog.",
    )
    read(
        "jira",
        "search-tickets-test-m2",
        tickets([f"{PROJECT}-3"]),
        "The Tasks of the Epic of milestone M2, whose blocker lies in milestone M1.",
    )
    read(
        "jira",
        "search-blockers-test",
        _search(f"key in ({PROJECT}-2)", ["status", "parent"]),
        "The blocker of a Task of M2, which lies outside the Tasks read.",
    )
    read(
        "jira",
        "issue-test-2-in-review",
        Request("GET", f"{API}/issue/{PROJECT}-2", ISSUE_QUERY),
        "An issue in review, with its changelog.",
    )
    read(
        "jira",
        "transitions-test-2-in-review",
        Request("GET", f"{API}/issue/{PROJECT}-2/transitions"),
        "The transitions offered to an issue in review.",
    )
    read(
        "jira",
        "issue-test-7-backlog",
        Request("GET", f"{API}/issue/{PROJECT}-7", ISSUE_QUERY),
        "An issue that never changed status, with its changelog.",
    )
    read(
        "jira",
        "changelog-test-2-from-the-second-entry",
        Request("GET", f"{API}/issue/{PROJECT}-2/changelog", {"startAt": "1", "maxResults": "100"}),
        "The changelog of an issue from its second entry on, as read when the first page of the "
        "issue held one entry of the whole.",
    )
    read(
        "jira",
        "issue-test-99-unknown",
        Request("GET", f"{API}/issue/{PROJECT}-99", ISSUE_QUERY),
        "An issue that does not exist.",
        expect=404,
    )
    read(
        "jira",
        "project-unknown",
        Request("GET", f"{API}/project/NOPE", {"expand": "issueTypes"}),
        "A project that does not exist.",
        expect=404,
    )
    read(
        "jira",
        "project-unknown-statuses",
        Request("GET", f"{API}/project/NOPE/statuses"),
        "The statuses of a project that does not exist.",
        expect=404,
    )
    _record_workflow(recorder, str(project.body["id"]))
    _record_move(recorder)


def _record_workflow(recorder: Recorder, project_id: str) -> None:
    """The workflow scheme of the project and the workflows it names. Only a Jira administrator
    is answered; any other account gets a 403, which is recorded under its own name. The workflows
    read are the ones the scheme names, so what is posted is what the adapter would post."""
    scheme = recorder.read_either(
        "jira",
        Request("GET", f"{API}/workflowscheme/project", {"projectId": project_id}),
        {
            200: (
                "workflowscheme-project-test",
                "The workflow scheme of the project, read by a Jira administrator.",
            ),
            403: (
                "workflowscheme-project-test-forbidden",
                "The workflow scheme of the project, refused to an account that does not "
                "administer Jira.",
            ),
        },
    )
    names = ["jira"]
    if scheme.status == 200:
        names = _workflow_names(scheme.body["values"][0]["workflowScheme"])
    recorder.read_either(
        "jira",
        Request("POST", f"{API}/workflows", body={"workflowNames": list(dict.fromkeys(names))}),
        {
            200: (
                "workflows-test",
                "The definition of the workflows of the project, read by a Jira administrator.",
            ),
            403: (
                "workflows-test-forbidden",
                "The definition of a workflow, refused to an account that does not administer "
                "Jira.",
            ),
        },
    )


def _status_of(recorder: Recorder, key: str) -> str:
    answer = recorder.read(
        "jira", "unused", Request("GET", f"{API}/issue/{key}", ISSUE_QUERY), "", keep=False
    )
    return str(answer.body["fields"]["status"]["name"])


def _settled(recorder: Recorder, key: str, status: str) -> None:
    """Waits until Jira shows `status` for the issue: right after a transition, a read may still
    answer the previous state."""
    for _ in range(SETTLE_TRIES):
        if _status_of(recorder, key) == status:
            return
        time.sleep(1)
    raise RecordingError(f"{key} did not reach {status!r}")


def _offered(recorder: Recorder, key: str, name: str) -> str:
    answer = recorder.read(
        "jira", "unused", Request("GET", f"{API}/issue/{key}/transitions"), "", keep=False
    )
    for offered in answer.body["transitions"]:
        if offered["name"] == name:
            return str(offered["id"])
    raise RecordingError(f"{key} does not offer {name!r}")


def _record_move(recorder: Recorder) -> None:
    """Starts and comments the issue to move, then puts it back in `Ready`."""
    read = recorder.read
    path = f"{API}/issue/{MOVER}"
    if _status_of(recorder, MOVER) != "Ready":
        raise RecordingError(f"{MOVER} must be in Ready to be moved")
    try:
        read(
            "jira",
            "issue-test-6-ready",
            Request("GET", path, ISSUE_QUERY),
            "An issue ready to start, with its changelog.",
        )
        offered = read(
            "jira",
            "transitions-test-6-ready",
            Request("GET", f"{path}/transitions"),
            "The transitions offered to an issue ready to start.",
        )
        start = next(item["id"] for item in offered.body["transitions"] if item["name"] == "Start")
        read(
            "jira",
            "transition-test-6-start",
            Request("POST", f"{path}/transitions", body={"transition": {"id": start}}),
            "The start of an issue.",
            expect=204,
        )
        _settled(recorder, MOVER, "In Progress")
        read(
            "jira",
            "issue-test-6-in-progress",
            Request("GET", path, ISSUE_QUERY),
            "The issue after its start.",
        )
        read(
            "jira",
            "comment-test-6-posted",
            Request(
                "POST",
                f"{path}/comment",
                body={
                    "body": {
                        "type": "doc",
                        "version": 1,
                        "content": [
                            {
                                "type": "paragraph",
                                "content": [{"type": "text", "text": "Picked up"}],
                            }
                        ],
                    }
                },
            ),
            "A comment of one paragraph.",
            expect=201,
        )
    finally:
        _restore(recorder)


def _restore(recorder: Recorder) -> None:
    """Puts the issue that was moved back in `Ready`, whatever the state a failure left it in."""
    steps = {"In Progress": ("Block", "Blocked"), "Blocked": ("Unblock", "Ready")}
    for _ in range(len(steps)):
        status = _status_of(recorder, MOVER)
        if status == "Ready":
            return
        if status not in steps:
            raise RecordingError(f"{MOVER} is in {status!r}: put it back in Ready by hand")
        name, settles = steps[status]
        recorder.read(
            "jira",
            "unused",
            Request(
                "POST",
                f"{API}/issue/{MOVER}/transitions",
                body={"transition": {"id": _offered(recorder, MOVER, name)}},
            ),
            "",
            expect=204,
            keep=False,
        )
        _settled(recorder, MOVER, settles)


BRANCHES = {
    "pulls-merged": ("milestone-m1", "A branch whose pull request is merged."),
    "pulls-open": ("milestone-m2", "A branch whose pull request is open."),
    "pulls-closed-without-merge": (
        "milestone-m3",
        "A branch whose only pull request is closed without merge.",
    ),
    "pulls-merged-and-open": (
        "milestone-m4",
        "A branch with a merged pull request and an open one.",
    ),
    "pulls-closed-and-open": (
        "milestone-m5",
        "A branch with a pull request closed without merge and an open one.",
    ),
    "pulls-none": ("milestone-m9", "A branch that has no pull request."),
}


def record_github(recorder: Recorder, repository: str) -> None:
    owner, _, name = repository.partition("/")

    def listing(branch: str, repo: str = name, **extra: str) -> Request:
        query = {"state": "all", "head": f"{owner}:{branch}", "per_page": "100", "page": "1"}
        return Request("GET", f"/repos/{owner}/{repo}/pulls", {**query, **extra})

    for fixture, (branch, note) in BRANCHES.items():
        recorder.read(
            "github", fixture, listing(branch), f"The pull requests of {note[0].lower()}{note[1:]}"
        )
    # The adapter asks for 100 per page: a throwaway repository cannot fill one, so the pages
    # are recorded with one entry each, oldest first, which shows the same `Link` header.
    for page in ("1", "2"):
        recorder.read(
            "github",
            f"pulls-merged-and-open-paged-{page}",
            listing("milestone-m4", per_page="1", page=page, sort="created", direction="asc"),
            "A branch with a merged pull request and an open one, listed one per page, oldest "
            "first.",
        )
    recorder.read(
        "github",
        "pulls-not-found",
        listing("milestone-m2", repo="hidden"),
        "A repository that does not exist.",
        expect=404,
    )
    recorder.read(
        "github",
        "pulls-unauthorized",
        listing("milestone-m2"),
        "A request whose token is refused.",
        expect=401,
        transport=recorder.github_unauthenticated,
    )


def build(recordings: Sequence[Recording], origin: Origin, today: str) -> dict[str, dict[str, Any]]:
    """The sanitised fixtures by `folder/name`; raises when a real value is left in one."""
    documents = [
        (recording, [recording.request.body, recording.response.body, recording.request.query])
        for recording in recordings
    ]
    rules = discover([part for _, parts in documents for part in parts], origin)
    result: dict[str, dict[str, Any]] = {}
    for recording, _ in documents:
        document = sanitise(
            fixture_document(
                origin_note=recording.note,
                recorded_on=today,
                method=recording.request.method,
                path=recording.request.path,
                query=recording.request.query,
                request_body=recording.request.body,
                status=recording.response.status,
                headers=recording.response.headers,
                body=recording.response.body,
            ),
            rules,
        )
        left = leaks(document, rules)
        if left:
            raise RecordingError(
                f"{recording.name}: {len(left)} real value(s) left after sanitising"
            )
        result[f"{recording.folder}/{recording.name}"] = document
    return result


def origin_from(environ: Mapping[str, str]) -> Origin:
    """What is real, from the environment: the host of the site, the e-mail, the owner and the
    name of the repository."""
    repository = environ["SWO_RECORD_GITHUB_REPOSITORY"]
    return Origin(
        host=urllib.parse.urlparse(environ["SWO_RECORD_JIRA_SITE"]).netloc,
        email=environ["SWO_RECORD_JIRA_EMAIL"],
        owner=repository.partition("/")[0],
        repository=repository.partition("/")[2],
    )


def _basic(email: str, token: str) -> str:
    return "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    parser = argparse.ArgumentParser(description="Records sanitised fixtures of Jira and GitHub.")
    parser.add_argument("--raw", type=Path, required=True, help="folder for the raw answers")
    parser.add_argument(
        "--resanitise",
        action="store_true",
        help="rebuild the recorded fixtures from the raw answers, without any request",
    )
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=REPOSITORY_ROOT / "tests" / "fixtures",
        help="fixtures folder",
    )
    arguments = parser.parse_args(argv)
    missing = missing_variables(environ)
    if missing:
        print(f"missing from the environment: {', '.join(missing)}", file=sys.stderr)
        return 2
    raw = arguments.raw.resolve()
    if raw.is_relative_to(REPOSITORY_ROOT):
        print("--raw must lie outside the repository", file=sys.stderr)
        return 2
    site = environ["SWO_RECORD_JIRA_SITE"].rstrip("/")
    origin = origin_from(environ)
    if arguments.resanitise:
        return resanitise(raw, arguments.fixtures, origin)
    github_headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    recorder = Recorder(
        jira=http_transport(
            site,
            {
                "Accept": "application/json",
                "Authorization": _basic(
                    environ["SWO_RECORD_JIRA_EMAIL"], environ["SWO_RECORD_JIRA_TOKEN"]
                ),
            },
        ),
        github=http_transport(
            GITHUB_API,
            {**github_headers, "Authorization": f"Bearer {environ['SWO_RECORD_GITHUB_TOKEN']}"},
        ),
        github_unauthenticated=http_transport(
            GITHUB_API, {**github_headers, "Authorization": "Bearer invalid"}
        ),
    )
    return run(recorder, origin, raw, arguments.fixtures, datetime.now(UTC).date().isoformat())


def run(recorder: Recorder, origin: Origin, raw: Path, fixtures: Path, today: str) -> int:
    """Records, keeps the raw answers, then writes the sanitised fixtures."""
    repository = f"{origin.owner}/{origin.repository}"
    try:
        record_jira(recorder)
        record_github(recorder, repository)
    except RecordingError as failed:
        _keep_raw(recorder, raw, today)
        print(str(failed), file=sys.stderr)
        return 1
    _keep_raw(recorder, raw, today)
    try:
        built = build(recorder.recordings, origin, today)
    except RecordingError as failed:
        print(str(failed), file=sys.stderr)
        return 1
    for key, document in built.items():
        target = fixtures / f"{key}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    print(f"{len(built)} fixtures written")
    return 0


def resanitise(raw: Path, fixtures: Path, origin: Origin) -> int:
    """Rebuilds the recorded fixtures from the raw answers of an earlier run, with no request. The
    note and the date of a fixture already recorded are kept; a raw answer with no recorded
    fixture (a handwritten one it replaces, or a new one) brings its own `note` and
    `recorded_on`. A recorded fixture with no raw answer stops the run; a handwritten fixture
    with no raw answer is left alone."""
    recordings: list[Recording] = []
    kept: dict[str, tuple[str, str]] = {}
    old: dict[str, dict[str, Any]] = {}
    for path in sorted(fixtures.glob("*/*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        old[f"{path.parent.name}/{path.stem}"] = document
        if document["origin"] == "recorded" and not (raw / path.parent.name / path.name).exists():
            print(f"no raw answer for {path.parent.name}/{path.name}", file=sys.stderr)
            return 1
    for source in sorted(raw.glob("*/*.json")):
        key = f"{source.parent.name}/{source.stem}"
        answer = json.loads(source.read_text(encoding="utf-8"))
        before = old.get(key)
        if before is not None and before["origin"] == "recorded":
            note, date = before["note"], before["recorded_on"]
        elif "note" in answer and "recorded_on" in answer:
            note, date = answer["note"], answer["recorded_on"]
        else:
            print(f"no note or date for {key}", file=sys.stderr)
            return 1
        recordings.append(
            Recording(
                source.parent.name,
                source.stem,
                note,
                Request(**answer["request"]),
                Response(**answer["response"]),
            )
        )
        kept[key] = (note, date)
    try:
        built = build(recordings, origin, "")
    except RecordingError as failed:
        print(str(failed), file=sys.stderr)
        return 1
    for key, document in built.items():
        document["recorded_on"] = kept[key][1]
        (fixtures / f"{key}.json").write_text(
            json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    print(f"{len(built)} fixtures written")
    return 0


def _keep_raw(recorder: Recorder, raw: Path, today: str) -> None:
    for recording in recorder.recordings:
        target = raw / recording.folder / f"{recording.name}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {
                    "note": recording.note,
                    "recorded_on": today,
                    "request": recording.request.__dict__,
                    "response": {
                        "status": recording.response.status,
                        "headers": dict(recording.response.headers),
                        "body": recording.response.body,
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )


if __name__ == "__main__":
    sys.exit(main())
