import importlib.util
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "record_fixtures.py"
_spec = importlib.util.spec_from_file_location("record_fixtures", SCRIPT)
assert _spec is not None and _spec.loader is not None
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

Origin = _module.Origin
discover = _module.discover
sanitise = _module.sanitise
leaks = _module.leaks
fixture_document = _module.fixture_document
missing_variables = _module.missing_variables
main = _module.main
Recorder = _module.Recorder
Request = _module.Request
Response = _module.Response
RecordingError = _module.RecordingError
record_jira = _module.record_jira
record_github = _module.record_github
run = _module.run
build = _module.build
Recording = _module.Recording
resanitise = _module.resanitise
origin_from = _module.origin_from
_basic = _module._basic
http_transport = _module.http_transport

ORIGIN = Origin(
    host="acme.atlassian.net",
    email="bot@acme.example",
    owner="acme-dev",
    repository="acme-sandbox",
)
ACCOUNT = "100000:aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb"
OTHER_ACCOUNT = "100000:cccccccc-4444-5555-6666-dddddddddddd"


def person(account: str, name: str, email: str | None = None) -> dict[str, Any]:
    return {
        "self": "https://acme.atlassian.net/rest/api/3/user?accountId="
        + account.replace(":", "%3A"),
        "accountId": account,
        **({"emailAddress": email} if email else {}),
        "displayName": name,
    }


def cleaned(*documents: Any) -> list[Any]:
    rules = discover(documents, ORIGIN)
    return [sanitise(document, rules) for document in documents]


def test_the_site_host_and_its_name_are_replaced_in_every_url() -> None:
    [document] = cleaned(
        {
            "self": "https://acme.atlassian.net/rest/api/3/issue/10001",
            "list": ["acme.atlassian.net"],
        }
    )

    assert document == {
        "self": "https://example.atlassian.net/rest/api/3/issue/10001",
        "list": ["example.atlassian.net"],
    }


def test_the_e_mail_of_the_service_account_becomes_the_placeholder_one() -> None:
    [document] = cleaned(person(ACCOUNT, "Bot", email="bot@acme.example"))

    assert document["emailAddress"] == "service@example.org"


def test_another_e_mail_becomes_a_numbered_placeholder() -> None:
    [document] = cleaned(person(OTHER_ACCOUNT, "Someone", email="someone@elsewhere.example"))

    assert document["emailAddress"] == "person-1@example.org"


def test_an_account_gets_the_same_placeholder_everywhere_in_its_plain_and_encoded_forms() -> None:
    first, second = cleaned(
        person(ACCOUNT, "Bot"),
        {"author": person(ACCOUNT, "Bot"), "reporter": person(OTHER_ACCOUNT, "Someone")},
    )

    assert (first, second) == (
        {
            "self": "https://example.atlassian.net/rest/api/3/user?accountId=account-1",
            "accountId": "account-1",
            "displayName": "Person 1",
        },
        {
            "author": {
                "self": "https://example.atlassian.net/rest/api/3/user?accountId=account-1",
                "accountId": "account-1",
                "displayName": "Person 1",
            },
            "reporter": {
                "self": "https://example.atlassian.net/rest/api/3/user?accountId=account-2",
                "accountId": "account-2",
                "displayName": "Person 2",
            },
        },
    )


def test_every_avatar_is_replaced_by_a_placeholder_url_of_the_same_size() -> None:
    [document] = cleaned(
        {"avatarUrls": {"16x16": "https://secure.gravatar.example/avatar/abc123?s=16"}}
    )

    assert document == {"avatarUrls": {"16x16": "https://example.atlassian.net/avatar/16x16"}}


def test_the_owner_the_repository_and_the_user_of_the_code_host_are_replaced() -> None:
    pull = {
        "html_url": "https://github.com/acme-dev/acme-sandbox/pull/5",
        "user": {
            "login": "acme-dev",
            "id": 41000017,
            "node_id": "MDQ6VXNlcjQxMDAwMDE3",
            "avatar_url": "https://avatars.githubusercontent.com/u/41000017?v=4",
        },
        "head": {"label": "acme-dev:milestone-m4"},
    }

    [document] = cleaned(pull)

    assert document == {
        "html_url": "https://github.com/example-org/alpha/pull/5",
        "user": {
            "login": "example-org",
            "id": 1,
            "node_id": "NODE-1",
            "avatar_url": "https://avatars.githubusercontent.com/u/1?v=4",
        },
        "head": {"label": "example-org:milestone-m4"},
    }


def test_a_page_token_gets_the_same_placeholder_where_it_is_sent_and_where_it_is_received() -> None:
    received, sent, later = cleaned(
        {"nextPageToken": "Q2Vyc29yQQ=="},
        {"body": {"nextPageToken": "Q2Vyc29yQQ=="}},
        {"nextPageToken": "Q2Vyc29yQg=="},
    )

    assert (received, sent, later) == (
        {"nextPageToken": "page-token-1"},
        {"body": {"nextPageToken": "page-token-1"}},
        {"nextPageToken": "page-token-2"},
    )


def test_text_that_holds_nothing_private_is_left_as_it_is() -> None:
    plain = {"key": "TEST-1", "labels": ["M1"], "total": 3, "ok": True, "none": None}

    assert cleaned(plain) == [plain]


def test_a_value_that_is_still_there_after_sanitising_is_reported() -> None:
    rules = discover([person(ACCOUNT, "Bot")], ORIGIN)

    still = {"note": f"kept for Acme.Atlassian.net and the account {ACCOUNT}"}

    assert leaks(still, rules) == ["acme.atlassian.net", "acme", ACCOUNT]


def test_a_sanitised_document_has_no_leak() -> None:
    documents = [person(ACCOUNT, "Bot", email="bot@acme.example")]
    rules = discover(documents, ORIGIN)

    assert leaks(sanitise(documents[0], rules), rules) == []


def test_a_fixture_document_keeps_the_request_the_status_and_the_link_header_only() -> None:
    document = fixture_document(
        origin_note="Recorded for the test.",
        recorded_on="2026-10-30",
        method="GET",
        path="/repos/example-org/alpha/pulls",
        query={"page": "1"},
        request_body=None,
        status=200,
        headers={"Link": '<https://api.github.com/x?page=2>; rel="next"', "X-Secret": "no"},
        body=[],
    )

    assert document == {
        "origin": "recorded",
        "recorded_on": "2026-10-30",
        "note": "Recorded for the test.",
        "request": {
            "method": "GET",
            "path": "/repos/example-org/alpha/pulls",
            "query": {"page": "1"},
            "body": None,
        },
        "response": {
            "status": 200,
            "headers": {"link": '<https://api.github.com/x?page=2>; rel="next"'},
            "body": [],
        },
    }


def test_a_fixture_document_without_a_link_header_has_no_headers_entry() -> None:
    document = fixture_document(
        origin_note="n",
        recorded_on="2026-10-30",
        method="GET",
        path="/p",
        query={},
        request_body=None,
        status=404,
        headers={"Content-Type": "application/json"},
        body={"message": "Not Found"},
    )

    assert document["response"] == {"status": 404, "body": {"message": "Not Found"}}


@pytest.mark.parametrize(
    ("environ", "missing"),
    [
        pytest.param(
            {},
            [
                "SWO_RECORD_JIRA_SITE",
                "SWO_RECORD_JIRA_EMAIL",
                "SWO_RECORD_JIRA_TOKEN",
                "SWO_RECORD_GITHUB_TOKEN",
                "SWO_RECORD_GITHUB_REPOSITORY",
            ],
            id="none",
        ),
        pytest.param(
            {
                "SWO_RECORD_JIRA_SITE": "https://acme.atlassian.net",
                "SWO_RECORD_JIRA_EMAIL": "",
                "SWO_RECORD_JIRA_TOKEN": "t",
                "SWO_RECORD_GITHUB_TOKEN": "g",
                "SWO_RECORD_GITHUB_REPOSITORY": "acme-dev/acme-sandbox",
            },
            ["SWO_RECORD_JIRA_EMAIL"],
            id="one-empty",
        ),
    ],
)
def test_the_variables_that_are_unset_or_empty_are_named(
    environ: dict[str, str], missing: list[str]
) -> None:
    assert missing_variables(environ) == missing


def test_a_fixture_document_is_plain_json() -> None:
    document = fixture_document(
        origin_note="n",
        recorded_on="2026-10-30",
        method="POST",
        path="/p",
        query={},
        request_body={"a": 1},
        status=204,
        headers={},
        body=None,
    )

    assert json.loads(json.dumps(document)) == document


COMPLETE = {
    "SWO_RECORD_JIRA_SITE": "https://acme.atlassian.net",
    "SWO_RECORD_JIRA_EMAIL": "bot@acme.example",
    "SWO_RECORD_JIRA_TOKEN": "t0ken",
    "SWO_RECORD_GITHUB_TOKEN": "g0ken",
    "SWO_RECORD_GITHUB_REPOSITORY": "acme-dev/acme-sandbox",
}


def test_the_script_stops_naming_the_missing_variables_and_never_a_value(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    environ = {**COMPLETE, "SWO_RECORD_JIRA_TOKEN": ""}

    status = main(["--raw", str(tmp_path)], environ)

    captured = capsys.readouterr()
    assert (status, captured.out, captured.err) == (
        2,
        "",
        "missing from the environment: SWO_RECORD_JIRA_TOKEN\n",
    )


def test_the_script_refuses_to_keep_the_raw_answers_inside_the_repository(
    capsys: pytest.CaptureFixture[str],
) -> None:
    status = main(["--raw", str(SCRIPT.parent / "raw")], COMPLETE)

    assert (status, capsys.readouterr().err) == (2, "--raw must lie outside the repository\n")


def test_an_answer_with_another_status_than_expected_stops_the_recording() -> None:
    def refuse(request: Any) -> Any:
        return Response(403, {}, {"errorMessages": ["No."]})

    recorder = Recorder(jira=refuse, github=refuse, github_unauthenticated=refuse)

    with pytest.raises(RecordingError) as raised:
        recorder.read("jira", "project-test", Request("GET", "/rest/api/3/project/TEST"), "n")

    assert (str(raised.value), recorder.recordings) == (
        "project-test: GET /rest/api/3/project/TEST answered 403, 200 expected",
        [],
    )


def test_an_answer_read_to_prepare_the_next_one_is_not_kept() -> None:
    def answer(request: Any) -> Any:
        return Response(200, {}, {})

    recorder = Recorder(jira=answer, github=answer, github_unauthenticated=answer)

    recorder.read("jira", "unused", Request("GET", "/x"), "", keep=False)

    assert recorder.recordings == []


LEXORANK = "com.pyxis.greenhopper.jira:gh-lexo-rank"
OFFERED = {"Ready": ("3", "Start"), "In Progress": ("4", "Block"), "Blocked": ("6", "Unblock")}
AFTER = {"3": "In Progress", "4": "Blocked", "6": "Ready"}


SCHEME = {
    "name": "Acme scheme",
    "defaultWorkflow": "Acme flow",
    "issueTypeMappings": {"1": "Acme flow", "2": "Acme other", "3": "Acme flow"},
}


class FakeJira:
    """The few answers of a Jira site that the recording reads, with an issue to move."""

    def __init__(
        self,
        mover: str = "Ready",
        project: str = "TEST",
        refuse_comment: bool = False,
        refuse_start: bool = False,
        start_leads_to: str = "In Progress",
        offers_no: str | None = None,
        scheme: int = 403,
        workflows: int = 403,
    ) -> None:
        self.scheme = scheme
        self.workflows = workflows
        self.status = mover
        self.refuse_start = refuse_start
        self.start_leads_to = start_leads_to
        self.offers_no = offers_no
        self.project = project
        self.refuse_comment = refuse_comment
        self.sent: list[Any] = []

    def __call__(self, request: Any) -> Any:
        path = request.path
        if request.method == "POST":
            self.sent.append(request)
        if path.endswith("/issue/TEST-6/transitions") and request.method == "POST":
            if self.refuse_start and request.body["transition"]["id"] == "3":
                return Response(500, {}, None)
            identifier = request.body["transition"]["id"]
            self.status = self.start_leads_to if identifier == "3" else AFTER[identifier]
            return Response(204, {}, None)
        if path.endswith("/comment"):
            if self.refuse_comment:
                return Response(403, {}, {"errorMessages": ["No."]})
            return Response(201, {}, {"id": "1"})
        if path.endswith("/transitions"):
            identifier, name = OFFERED.get(self.status, ("9", "Other"))
            if name == self.offers_no:
                return Response(200, {}, {"transitions": []})
            return Response(200, {}, {"transitions": [{"id": identifier, "name": name}]})
        if path.endswith("/issue/TEST-99") or "/NOPE" in path:
            return Response(404, {}, {"errorMessages": ["No."]})
        if path.endswith("/workflowscheme/project"):
            if self.scheme == 200:
                return Response(200, {}, {"values": [{"workflowScheme": SCHEME}]})
            return Response(self.scheme, {}, {"errorMessages": ["No."]})
        if path.endswith("/workflows"):
            if self.workflows == 200:
                return Response(200, {}, {"statuses": [], "workflows": []})
            return Response(self.workflows, {}, {"errorMessages": ["No."]})
        if path.endswith("/search/jql"):
            return Response(200, {}, self.search(request.body))
        if path.endswith("/field"):
            return Response(
                200, {}, [{"id": "summary"}, {"id": "rank", "schema": {"custom": LEXORANK}}]
            )
        if path.endswith("/issue/TEST-6"):
            return Response(200, {}, {"fields": {"status": {"name": self.status}}})
        return Response(200, {}, {"id": "10036", "key": self.project})

    @staticmethod
    def search(body: Any) -> Any:
        if 'issuetype = "Epic"' not in body["jql"]:
            return {"issues": []}
        epics = {"TEST-3": ["M2"], "TEST-1": ["M1"]}
        issues = [{"key": key, "fields": {"labels": labels}} for key, labels in epics.items()]
        if body["maxResults"] == 100:
            return {"issues": issues}
        pages = {None: (issues[:1], "a"), "a": (issues[1:], "b"), "b": ([], None)}
        held, token = pages[body.get("nextPageToken")]
        return {"issues": held, **({"nextPageToken": token} if token else {})}


class FakeGithub:
    def __init__(self, unauthenticated: bool = False) -> None:
        self.unauthenticated = unauthenticated
        self.requests: list[Any] = []

    def __call__(self, request: Any) -> Any:
        self.requests.append(request)
        if self.unauthenticated:
            return Response(401, {}, {"message": "Bad credentials"})
        if "/hidden/" in request.path:
            return Response(404, {}, {"message": "Not Found"})
        return Response(200, {"Link": '<x>; rel="next"'}, [])


def recorder_of(jira: FakeJira, github: FakeGithub, refused: FakeGithub) -> Any:
    return Recorder(jira=jira, github=github, github_unauthenticated=refused)


def test_the_jira_reads_are_recorded_under_the_names_of_the_fixtures_in_order() -> None:
    recorder = recorder_of(FakeJira(), FakeGithub(), FakeGithub(True))

    record_jira(recorder)

    assert [recording.name for recording in recorder.recordings] == [
        "project-test",
        "project-test-statuses",
        "issuelinktype",
        "field-rank",
        "search-epics-test",
        "search-epics-test-first-page",
        "search-epics-test-second-page",
        "search-epics-test-third-page",
        "search-tickets-test",
        "search-tickets-test-m2",
        "search-blockers-test",
        "issue-test-2-in-review",
        "transitions-test-2-in-review",
        "issue-test-7-backlog",
        "changelog-test-2-from-the-second-entry",
        "issue-test-99-unknown",
        "project-unknown",
        "project-unknown-statuses",
        "workflowscheme-project-test-forbidden",
        "workflows-test-forbidden",
        "issue-test-6-ready",
        "transitions-test-6-ready",
        "transition-test-6-start",
        "issue-test-6-in-progress",
        "comment-test-6-posted",
    ]


def test_the_task_searches_use_the_rank_field_of_the_site_and_the_labelled_epics() -> None:
    recorder = recorder_of(FakeJira(), FakeGithub(), FakeGithub(True))

    record_jira(recorder)

    searches = {
        recording.name: recording.request.body
        for recording in recorder.recordings
        if recording.request.path.endswith("/search/jql")
    }
    assert (
        searches["search-tickets-test"],
        searches["search-blockers-test"],
        searches["search-epics-test-third-page"]["nextPageToken"],
    ) == (
        {
            "jql": 'project = "TEST" AND issuetype = "Task" AND parent in (TEST-3, TEST-1)'
            " ORDER BY Rank ASC",
            "fields": ["status", "issuelinks", "created", "parent", "rank"],
            "maxResults": 100,
            "expand": "changelog",
        },
        {"jql": "key in (TEST-2)", "fields": ["status", "parent"], "maxResults": 100},
        "b",
    )


def test_the_issue_that_is_moved_and_commented_is_put_back_in_ready() -> None:
    jira = FakeJira()

    record_jira(recorder_of(jira, FakeGithub(), FakeGithub(True)))

    assert (jira.status, [sent.path.rsplit("/", 1)[1] for sent in jira.sent[-4:]]) == (
        "Ready",
        ["transitions", "comment", "transitions", "transitions"],
    )


def test_an_issue_to_move_that_is_not_ready_stops_the_recording_before_any_write() -> None:
    jira = FakeJira(mover="Blocked")

    with pytest.raises(RecordingError) as raised:
        record_jira(recorder_of(jira, FakeGithub(), FakeGithub(True)))

    assert (str(raised.value), [sent.path for sent in jira.sent if "TEST-6" in sent.path]) == (
        "TEST-6 must be in Ready to be moved",
        [],
    )


def test_the_pull_requests_of_each_branch_are_listed_and_a_refused_token_is_used_once() -> None:
    github, refused = FakeGithub(), FakeGithub(True)
    recorder = recorder_of(FakeJira(), github, refused)

    record_github(recorder, "acme-dev/acme-sandbox")

    assert (
        [r.query["head"] for r in github.requests],
        [r.query for r in github.requests[6:8]],
        [r.path for r in refused.requests],
        [recording.name for recording in recorder.recordings],
    ) == (
        [
            "acme-dev:milestone-m1",
            "acme-dev:milestone-m2",
            "acme-dev:milestone-m3",
            "acme-dev:milestone-m4",
            "acme-dev:milestone-m5",
            "acme-dev:milestone-m9",
            "acme-dev:milestone-m4",
            "acme-dev:milestone-m4",
            "acme-dev:milestone-m2",
        ],
        [
            {
                "state": "all",
                "head": "acme-dev:milestone-m4",
                "per_page": "1",
                "page": page,
                "sort": "created",
                "direction": "asc",
            }
            for page in ("1", "2")
        ],
        ["/repos/acme-dev/acme-sandbox/pulls"],
        [
            "pulls-merged",
            "pulls-open",
            "pulls-closed-without-merge",
            "pulls-merged-and-open",
            "pulls-closed-and-open",
            "pulls-none",
            "pulls-merged-and-open-paged-1",
            "pulls-merged-and-open-paged-2",
            "pulls-not-found",
            "pulls-unauthorized",
        ],
    )


def test_the_raw_answers_keep_the_real_values_and_the_fixtures_hold_none(
    tmp_path: Path,
) -> None:
    class Located(FakeJira):
        def __call__(self, request: Any) -> Any:
            answer = super().__call__(request)
            if request.path.endswith("/issueLinkType"):
                return Response(
                    200, {}, {"self": "https://acme.atlassian.net/x", "mail": "bot@acme.example"}
                )
            return answer

    raw, fixtures = tmp_path / "raw", tmp_path / "fixtures"
    recorder = recorder_of(Located(), FakeGithub(), FakeGithub(True))

    status = run(recorder, ORIGIN, raw, fixtures, "2026-10-30")

    kept = json.loads((raw / "jira" / "issuelinktype.json").read_text(encoding="utf-8"))
    written = json.loads((fixtures / "jira" / "issuelinktype.json").read_text(encoding="utf-8"))
    assert (
        status,
        kept["response"]["body"],
        written["response"]["body"],
        written["recorded_on"],
    ) == (
        0,
        {"self": "https://acme.atlassian.net/x", "mail": "bot@acme.example"},
        {"self": "https://example.atlassian.net/x", "mail": "service@example.org"},
        "2026-10-30",
    )


def test_a_failed_recording_writes_no_fixture(tmp_path: Path) -> None:
    recorder = recorder_of(FakeJira(mover="Blocked"), FakeGithub(), FakeGithub(True))

    status = run(recorder, ORIGIN, tmp_path / "raw", tmp_path / "fixtures", "2026-10-30")

    assert (status, sorted(path.name for path in tmp_path.iterdir())) == (1, ["raw"])


class Echo(BaseHTTPRequestHandler):
    def _answer(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        received = self.rfile.read(length).decode()
        if self.path.startswith("/text"):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"not json")
            return
        if self.path.startswith("/empty"):
            self.send_response(204)
            self.end_headers()
            return
        status = 404 if self.path.startswith("/missing") else 200
        body = json.dumps(
            {
                "method": self.command,
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "content_type": self.headers.get("Content-Type"),
                "body": received,
            }
        ).encode()
        self.send_response(status)
        self.send_header("Link", "<next>")
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _answer

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def base() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), Echo)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()
    server.server_close()


def test_a_get_sends_its_query_and_headers_and_a_post_its_json_body(base: str) -> None:
    send = http_transport(base, {"Authorization": "Bearer x"})

    got = send(Request("GET", "/a", {"b": "1 2"}))
    posted = send(Request("POST", "/a", body={"k": [1]}))

    assert (got.status, got.headers["Link"], got.body, posted.body) == (
        200,
        "<next>",
        {
            "method": "GET",
            "path": "/a?b=1+2",
            "authorization": "Bearer x",
            "content_type": None,
            "body": "",
        },
        {
            "method": "POST",
            "path": "/a",
            "authorization": "Bearer x",
            "content_type": "application/json",
            "body": '{"k": [1]}',
        },
    )


def test_a_refusal_is_an_answer_and_an_empty_body_is_none(base: str) -> None:
    send = http_transport(base, {})

    refused = send(Request("GET", "/missing"))
    empty = send(Request("POST", "/empty"))

    assert (refused.status, refused.body["path"], empty.status, empty.body) == (
        404,
        "/missing",
        204,
        None,
    )


def test_a_real_value_left_after_sanitising_refuses_the_whole_build() -> None:
    """The name is replaced where it is written as learned; another case of it is not."""
    answer = Response(200, {}, {**person(ACCOUNT, "Bot"), "note": "BOT"})
    recorder = recorder_of(FakeJira(), FakeGithub(), FakeGithub(True))
    recorder.recordings.append(
        Recording("jira", "user-test", "n", Request("GET", "/rest/api/3/myself"), answer)
    )

    with pytest.raises(RecordingError) as raised:
        build(recorder.recordings, ORIGIN, "2026-10-30")

    assert str(raised.value) == "user-test: 1 real value(s) left after sanitising"


REPOSITORY_ID = 2200300400
PULL_ID = 6100700800


def test_the_ids_and_node_ids_of_pull_requests_and_repositories_are_replaced_with_their_links() -> (
    None
):
    pull = {
        "id": PULL_ID,
        "node_id": "PR_kwDOabcdefM8AAAAB",
        "head": {
            "repo": {
                "id": REPOSITORY_ID,
                "node_id": "R_kgDOabcdefg",
                "full_name": "acme-dev/acme-sandbox",
            }
        },
    }
    link = {"link": f"<https://api.github.com/repositories/{REPOSITORY_ID}/pulls?page=2>"}

    cleaned_pull, cleaned_link = cleaned(pull, link)
    rules = discover([pull, link], ORIGIN)

    assert (cleaned_pull, cleaned_link) == (
        {
            "id": 1,
            "node_id": "NODE-1",
            "head": {"repo": {"id": 2, "node_id": "NODE-2", "full_name": "example-org/alpha"}},
        },
        {"link": "<https://api.github.com/repositories/2/pulls?page=2>"},
    )
    assert leaks([cleaned_pull, cleaned_link], rules) == []


def test_a_number_is_replaced_only_as_a_whole_not_inside_a_hash_or_a_longer_number() -> None:
    user = {"login": "someone", "id": 4100, "node_id": "U_x"}
    other = {"sha": "ab4100cd", "count": 41001, "avatar": "https://h/u/4100?v=4"}

    [_, cleaned_other] = cleaned(user, other)

    assert cleaned_other == {"sha": "ab4100cd", "count": 41001, "avatar": "https://h/u/1?v=4"}


def test_the_ids_left_in_a_document_are_reported_as_leaks() -> None:
    rules = discover([{"id": REPOSITORY_ID, "node_id": "R_kgDOabcdefg"}], ORIGIN)

    still = {"link": f"/repositories/{REPOSITORY_ID}/pulls", "node": "R_kgDOabcdefg"}

    assert leaks(still, rules) == [str(REPOSITORY_ID), "R_kgDOabcdefg"]


def test_the_site_name_is_replaced_as_a_word_and_not_inside_another_word() -> None:
    [document] = cleaned({"a": "the Acme team", "b": "acmeish"})

    assert document == {"a": "the example team", "b": "acmeish"}


def test_a_site_name_that_is_part_of_the_placeholders_is_refused() -> None:
    origin = Origin(host="example.atlassian.net", email="a@b.c", owner="o", repository="r")

    with pytest.raises(RecordingError) as raised:
        discover([], origin)

    assert str(raised.value) == 'the site name "example" is part of the placeholders'


def test_a_failure_after_the_start_puts_the_issue_back_in_ready() -> None:
    jira = FakeJira(refuse_comment=True)

    with pytest.raises(RecordingError) as raised:
        record_jira(recorder_of(jira, FakeGithub(), FakeGithub(True)))

    assert (str(raised.value), jira.status) == (
        "comment-test-6-posted: POST /rest/api/3/issue/TEST-6/comment answered 403, 201 expected",
        "Ready",
    )


def test_the_raw_answers_collected_are_kept_when_the_recording_fails(tmp_path: Path) -> None:
    recorder = recorder_of(FakeJira(refuse_comment=True), FakeGithub(), FakeGithub(True))

    status = run(recorder, ORIGIN, tmp_path / "raw", tmp_path / "fixtures", "2026-10-30")

    assert (status, (tmp_path / "raw" / "jira" / "issue-test-6-in-progress.json").exists()) == (
        1,
        True,
    )
    assert not (tmp_path / "fixtures").exists()


def test_a_project_read_that_is_not_the_throwaway_project_stops_before_any_write() -> None:
    jira = FakeJira(project="REAL")

    with pytest.raises(RecordingError) as raised:
        record_jira(recorder_of(jira, FakeGithub(), FakeGithub(True)))

    assert (str(raised.value), jira.sent) == (
        "the project read is not TEST: nothing is written",
        [],
    )


def test_an_answer_that_is_not_json_and_a_connection_refused_are_recording_errors(
    base: str,
) -> None:
    send = http_transport(base, {})
    refused = http_transport("http://127.0.0.1:1", {})

    with pytest.raises(RecordingError) as not_json:
        send(Request("GET", "/text"))
    with pytest.raises(RecordingError) as unreachable:
        refused(Request("GET", "/a"))

    assert (str(not_json.value), str(unreachable.value)) == (
        "GET /text: no usable answer (JSONDecodeError)",
        "GET /a: no usable answer (URLError)",
    )


def write(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def raw_answer(body: Any) -> dict[str, Any]:
    return {
        "request": {"method": "GET", "path": "/p", "query": {}, "body": None},
        "response": {"status": 200, "headers": {}, "body": body},
    }


def test_resanitising_rebuilds_the_recorded_fixtures_and_keeps_their_note_and_date(
    tmp_path: Path,
) -> None:
    raw, fixtures = tmp_path / "raw", tmp_path / "fixtures"
    real = {"self": "https://acme.atlassian.net/x", "id": 77, "node_id": "N_abcdef"}
    write(raw / "jira" / "one.json", raw_answer(real))
    write(
        fixtures / "jira" / "one.json",
        {"origin": "recorded", "recorded_on": "2026-01-02", "note": "Kept note."},
    )
    handwritten = {"origin": "handwritten", "note": "Why."}
    write(fixtures / "jira" / "two.json", handwritten)

    status = resanitise(raw, fixtures, ORIGIN)

    rebuilt = json.loads((fixtures / "jira" / "one.json").read_text(encoding="utf-8"))
    assert (status, rebuilt["recorded_on"], rebuilt["note"], rebuilt["response"]["body"]) == (
        0,
        "2026-01-02",
        "Kept note.",
        {"self": "https://example.atlassian.net/x", "id": 1, "node_id": "NODE-1"},
    )
    assert json.loads((fixtures / "jira" / "two.json").read_text(encoding="utf-8")) == handwritten


def test_resanitising_names_a_recorded_fixture_that_has_no_raw_answer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(
        tmp_path / "fixtures" / "jira" / "one.json",
        {"origin": "recorded", "recorded_on": "2026-01-02", "note": "n"},
    )

    status = resanitise(tmp_path / "raw", tmp_path / "fixtures", ORIGIN)

    assert (status, capsys.readouterr().err) == (1, "no raw answer for jira/one.json\n")


def transitions_sent(jira: FakeJira) -> list[str]:
    return [
        sent.body["transition"]["id"] for sent in jira.sent if "transition" in (sent.body or {})
    ]


def test_a_start_that_fails_leaves_the_issue_alone_and_sends_nothing_more() -> None:
    jira = FakeJira(refuse_start=True)

    with pytest.raises(RecordingError) as raised:
        record_jira(recorder_of(jira, FakeGithub(), FakeGithub(True)))

    assert (str(raised.value), transitions_sent(jira), jira.status) == (
        "transition-test-6-start: POST /rest/api/3/issue/TEST-6/transitions answered 500, "
        "204 expected",
        ["3"],
        "Ready",
    )


def test_an_issue_left_in_a_state_the_script_cannot_leave_is_named_for_a_manual_fix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The restore error replaces the one that led to it, which stays its context."""
    monkeypatch.setattr(_module.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(_module, "SETTLE_TRIES", 2)
    jira = FakeJira(start_leads_to="Done")

    with pytest.raises(RecordingError) as raised:
        record_jira(recorder_of(jira, FakeGithub(), FakeGithub(True)))

    assert (str(raised.value), str(raised.value.__context__), jira.status) == (
        "TEST-6 is in 'Done': put it back in Ready by hand",
        "TEST-6 did not reach 'In Progress'",
        "Done",
    )


def test_a_transition_the_issue_does_not_offer_when_it_is_put_back_is_named() -> None:
    jira = FakeJira(refuse_comment=True, offers_no="Block")

    with pytest.raises(RecordingError) as raised:
        record_jira(recorder_of(jira, FakeGithub(), FakeGithub(True)))

    assert (str(raised.value), jira.status) == (
        "TEST-6 does not offer 'Block'",
        "In Progress",
    )


def leaking(body_note: str = "BOT") -> Any:
    class Leaking(FakeJira):
        def __call__(self, request: Any) -> Any:
            if request.path.endswith("/issueLinkType"):
                return Response(200, {}, {**person(ACCOUNT, "Bot"), "note": body_note})
            return super().__call__(request)

    return Leaking()


def test_a_real_value_left_stops_a_run_before_any_fixture_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorder = recorder_of(leaking(), FakeGithub(), FakeGithub(True))

    status = run(recorder, ORIGIN, tmp_path / "raw", tmp_path / "fixtures", "2026-10-30")

    assert (status, capsys.readouterr().err, (tmp_path / "fixtures").exists()) == (
        1,
        "issuelinktype: 1 real value(s) left after sanitising\n",
        False,
    )


def test_a_real_value_left_stops_a_resanitising_and_changes_no_fixture(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    raw, fixtures = tmp_path / "raw", tmp_path / "fixtures"
    write(raw / "jira" / "one.json", raw_answer({**person(ACCOUNT, "Bot"), "note": "BOT"}))
    old = {"origin": "recorded", "recorded_on": "2026-01-02", "note": "Kept note."}
    write(fixtures / "jira" / "one.json", old)

    status = resanitise(raw, fixtures, ORIGIN)

    assert (
        status,
        capsys.readouterr().err,
        json.loads((fixtures / "jira" / "one.json").read_text(encoding="utf-8")),
    ) == (1, "one: 1 real value(s) left after sanitising\n", old)


@pytest.mark.parametrize(
    ("site", "repository", "expected"),
    [
        pytest.param(
            "https://acme.atlassian.net/",
            "acme-dev/acme-sandbox",
            Origin("acme.atlassian.net", "bot@acme.example", "acme-dev", "acme-sandbox"),
            id="trailing-slash",
        ),
        pytest.param(
            "https://acme.atlassian.net/jira",
            "acme-dev/acme-sandbox",
            Origin("acme.atlassian.net", "bot@acme.example", "acme-dev", "acme-sandbox"),
            id="site-with-a-path",
        ),
        pytest.param(
            "https://acme.atlassian.net",
            "acme-dev",
            Origin("acme.atlassian.net", "bot@acme.example", "acme-dev", ""),
            id="repository-without-a-slash",
        ),
    ],
)
def test_the_origin_is_the_host_of_the_site_the_e_mail_and_the_owner_and_name_of_the_repository(
    site: str, repository: str, expected: Any
) -> None:
    environ = {
        **COMPLETE,
        "SWO_RECORD_JIRA_SITE": site,
        "SWO_RECORD_GITHUB_REPOSITORY": repository,
    }

    assert origin_from(environ) == expected


def test_the_resanitise_flag_rebuilds_the_fixtures_without_any_request(tmp_path: Path) -> None:
    raw, fixtures = tmp_path / "raw", tmp_path / "fixtures"
    write(raw / "jira" / "one.json", raw_answer({"self": "https://acme.atlassian.net/x"}))
    write(
        fixtures / "jira" / "one.json",
        {"origin": "recorded", "recorded_on": "2026-01-02", "note": "n"},
    )
    environ = {**COMPLETE, "SWO_RECORD_JIRA_SITE": "https://acme.atlassian.net/"}

    status = main(["--raw", str(raw), "--fixtures", str(fixtures), "--resanitise"], environ)

    rebuilt = json.loads((fixtures / "jira" / "one.json").read_text(encoding="utf-8"))
    assert (status, rebuilt["response"]["body"]) == (0, {"self": "https://example.atlassian.net/x"})


def test_the_basic_header_is_the_encoded_e_mail_and_token() -> None:
    assert _basic("bot@acme.example", "t0ken") == "Basic Ym90QGFjbWUuZXhhbXBsZTp0MGtlbg=="


def test_the_same_user_in_two_places_is_reported_once_when_it_leaks() -> None:
    user = {"login": "someone", "id": 4100, "node_id": "U_abcdef"}
    rules = discover([user, {"again": user}], ORIGIN)

    assert leaks({"left": user}, rules) == ["4100", "U_abcdef", "someone"]


def test_an_account_without_a_display_name_is_still_replaced() -> None:
    [document] = cleaned({"accountId": ACCOUNT})

    assert document == {"accountId": "account-1"}


def workflow_recordings(recorder: Any) -> list[tuple[str, int, str, Any]]:
    return [
        (recording.name, recording.response.status, recording.note, recording.request.body)
        for recording in recorder.recordings
        if "workflow" in recording.name
    ]


def test_an_account_that_is_refused_the_workflow_reads_gets_them_recorded_as_refusals() -> None:
    recorder = recorder_of(FakeJira(), FakeGithub(), FakeGithub(True))

    record_jira(recorder)

    assert workflow_recordings(recorder) == [
        (
            "workflowscheme-project-test-forbidden",
            403,
            "The workflow scheme of the project, refused to an account that does not administer "
            "Jira.",
            None,
        ),
        (
            "workflows-test-forbidden",
            403,
            "The definition of a workflow, refused to an account that does not administer Jira.",
            {"workflowNames": ["jira"]},
        ),
    ]


def test_an_administrator_gets_the_workflow_reads_recorded_with_the_names_its_scheme_answers() -> (
    None
):
    recorder = recorder_of(FakeJira(scheme=200, workflows=200), FakeGithub(), FakeGithub(True))

    record_jira(recorder)

    assert workflow_recordings(recorder) == [
        (
            "workflowscheme-project-test",
            200,
            "The workflow scheme of the project, read by a Jira administrator.",
            None,
        ),
        (
            "workflows-test",
            200,
            "The definition of the workflows of the project, read by a Jira administrator.",
            {"workflowNames": ["Acme flow", "Acme other"]},
        ),
    ]


def test_a_scheme_that_is_read_and_workflows_that_are_refused_are_each_named_by_their_status() -> (
    None
):
    recorder = recorder_of(FakeJira(scheme=200, workflows=403), FakeGithub(), FakeGithub(True))

    record_jira(recorder)

    assert [(name, status) for name, status, _, _ in workflow_recordings(recorder)] == [
        ("workflowscheme-project-test", 200),
        ("workflows-test-forbidden", 403),
    ]


@pytest.mark.parametrize(
    ("scheme", "workflows", "message"),
    [
        pytest.param(
            500,
            403,
            "GET /rest/api/3/workflowscheme/project answered 500, 200 or 403 expected",
            id="scheme",
        ),
        pytest.param(
            200,
            404,
            "POST /rest/api/3/workflows answered 404, 200 or 403 expected",
            id="workflows",
        ),
    ],
)
def test_a_workflow_read_that_is_neither_answered_nor_refused_stops_the_recording(
    scheme: int, workflows: int, message: str
) -> None:
    recorder = recorder_of(
        FakeJira(scheme=scheme, workflows=workflows), FakeGithub(), FakeGithub(True)
    )

    with pytest.raises(RecordingError) as raised:
        record_jira(recorder)

    assert str(raised.value) == message


SCHEME_ANSWER = {
    "values": [
        {
            "workflowScheme": {
                "id": 10002,
                "name": "PRIVATE: Software Simplified Workflow Scheme",
                "defaultWorkflow": "Software Simplified Workflow for Project PRIVATE",
                "issueTypeMappings": {"10001": "Other workflow of PRIVATE"},
            }
        }
    ]
}
WORKFLOW_ID = "aaaaaaaa-1111-4222-8333-444444444444"
VERSION_ID = "bbbbbbbb-1111-4222-8333-444444444444"
WORKFLOWS_ANSWER = {
    "statuses": [{"id": "10006", "name": "Blocked"}],
    "workflows": [
        {
            "id": WORKFLOW_ID,
            "name": "Software Simplified Workflow for Project PRIVATE",
            "version": {"versionNumber": 2, "id": VERSION_ID},
            "statuses": [],
            "transitions": [],
        },
        {
            "id": "11111111-2222-4333-8444-555555555555",
            "name": "Other workflow of PRIVATE",
            "version": {"versionNumber": 1, "id": VERSION_ID},
            "statuses": [],
            "transitions": [],
        },
    ],
}


def test_the_names_of_the_workflows_and_of_the_scheme_are_replaced_by_numbered_placeholders() -> (
    None
):
    scheme, workflows = cleaned(SCHEME_ANSWER, WORKFLOWS_ANSWER)

    assert (scheme, [workflow["name"] for workflow in workflows["workflows"]]) == (
        {
            "values": [
                {
                    "workflowScheme": {
                        "id": 10002,
                        "name": "SWO workflow scheme",
                        "defaultWorkflow": "SWO workflow",
                        "issueTypeMappings": {"10001": "SWO workflow 2"},
                    }
                }
            ]
        },
        ["SWO workflow", "SWO workflow 2"],
    )


def test_the_uuids_of_a_workflow_its_version_and_its_rules_are_numbered_in_the_order_met() -> None:
    [workflows] = cleaned(WORKFLOWS_ANSWER)

    assert [
        workflows["workflows"][0]["id"],
        workflows["workflows"][0]["version"]["id"],
        workflows["workflows"][1]["id"],
        workflows["workflows"][1]["version"]["id"],
    ] == [
        "00000000-0000-4000-8000-000000000001",
        "00000000-0000-4000-8000-000000000002",
        "00000000-0000-4000-8000-000000000003",
        "00000000-0000-4000-8000-000000000002",
    ]


def test_a_workflow_name_or_a_uuid_left_in_a_document_is_reported_as_a_leak() -> None:
    rules = discover([SCHEME_ANSWER, WORKFLOWS_ANSWER], ORIGIN)

    still = {"a": "see Other workflow of PRIVATE", "b": WORKFLOW_ID}

    assert leaks(still, rules) == ["Other workflow of PRIVATE", WORKFLOW_ID]


def test_a_raw_answer_with_no_fixture_yet_replaces_a_handwritten_one_with_its_own_note(
    tmp_path: Path,
) -> None:
    raw, fixtures = tmp_path / "raw", tmp_path / "fixtures"
    answer = {
        "note": "Read by an administrator.",
        "recorded_on": "2026-10-30",
        **raw_answer({"name": "Acme scheme", "defaultWorkflow": "Acme flow"}),
    }
    write(raw / "jira" / "workflows.json", answer)
    write(fixtures / "jira" / "workflows.json", {"origin": "handwritten", "note": "Why."})

    status = resanitise(raw, fixtures, ORIGIN)

    rebuilt = json.loads((fixtures / "jira" / "workflows.json").read_text(encoding="utf-8"))
    assert (status, rebuilt) == (
        0,
        {
            "origin": "recorded",
            "recorded_on": "2026-10-30",
            "note": "Read by an administrator.",
            "request": {"method": "GET", "path": "/p", "query": {}, "body": None},
            "response": {
                "status": 200,
                "body": {"name": "SWO workflow scheme", "defaultWorkflow": "SWO workflow"},
            },
        },
    )


def test_a_raw_answer_with_no_fixture_and_no_note_stops_the_resanitising(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(tmp_path / "raw" / "jira" / "new.json", raw_answer({}))

    status = resanitise(tmp_path / "raw", tmp_path / "fixtures", ORIGIN)

    assert (status, capsys.readouterr().err, (tmp_path / "fixtures").exists()) == (
        1,
        "no note or date for jira/new\n",
        False,
    )


def test_the_raw_answers_kept_carry_the_note_and_the_date_that_resanitising_needs(
    tmp_path: Path,
) -> None:
    recorder = recorder_of(FakeJira(scheme=200, workflows=200), FakeGithub(), FakeGithub(True))

    run(recorder, ORIGIN, tmp_path / "raw", tmp_path / "fixtures", "2026-10-30")

    kept = json.loads((tmp_path / "raw" / "jira" / "workflows-test.json").read_text("utf-8"))
    assert (kept["note"], kept["recorded_on"], kept["request"]["body"]) == (
        "The definition of the workflows of the project, read by a Jira administrator.",
        "2026-10-30",
        {"workflowNames": ["Acme flow", "Acme other"]},
    )
