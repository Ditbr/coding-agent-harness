"""Offline contract tests for the GitHub REST client."""

import io
import json
from email.message import Message
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPSHandler
from urllib.response import addinfourl
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from harness.ci import FailedJobLog, GitHubAPIError, GitHubClient, WorkflowRunInfo

TOKEN = "ghp_test_secret_123"
REPO = "example/project"
BASE = "https://api.github.com"
RUN_URL = f"{BASE}/repos/{REPO}/actions/runs/42"
JOBS_URL = f"{RUN_URL}/jobs?per_page=100"
LOG_URL = f"{BASE}/repos/{REPO}/actions/jobs/7/logs"


def response(body=b"", *, status=200, headers=None):
    if not isinstance(body, bytes):
        body = json.dumps(body).encode()
    fields = Message()
    for name, value in (headers or {}).items():
        fields[name] = value
    result = addinfourl(io.BytesIO(body), fields, BASE, status)
    result.msg = "mock response"
    return result


def job(job_id=7, conclusion="failure"):
    return {"id": job_id, "name": "unit", "conclusion": conclusion, "html_url": "https://example.org/job"}


def zip_body(entries):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return buffer.getvalue()


@pytest.fixture
def opener():
    return Mock(spec=["open"])


@pytest.fixture
def client(opener):
    return GitHubClient(TOKEN, opener=opener)


def requests(opener):
    return [call.args[0] for call in opener.call_args_list]


def test_get_workflow_run(client, opener):
    opener.open.return_value = response({
        "id": 42,
        "head_sha": "abc123",
        "head_branch": "main",
        "conclusion": "failure",
        "status": "completed",
        "html_url": "https://example.org/run",
        "name": "CI",
        "event": "push",
        "pull_requests": [{"number": 17}],
    })

    run = client.get_workflow_run(REPO, 42)

    assert isinstance(run, WorkflowRunInfo)
    assert run.to_dict() == {
        "run_id": 42, "repo": REPO, "head_sha": "abc123", "head_branch": "main",
        "conclusion": "failure", "status": "completed", "html_url": "https://example.org/run",
        "workflow_name": "CI", "event": "push", "pull_requests": [{"number": 17}],
    }
    request, = requests(opener.open)
    assert request.full_url == RUN_URL
    assert request.get_method() == "GET"
    assert request.get_header("Accept") == "application/vnd.github+json"
    assert request.get_header("X-github-api-version") == "2022-11-28"
    assert request.get_header("User-agent") == "coding-agent-harness"
    assert request.get_header("Authorization") == f"Bearer {TOKEN}"


def test_get_default_branch_without_token(opener):
    opener.open.return_value = response({"default_branch": "trunk"})

    assert GitHubClient(opener=opener).get_default_branch(REPO) == "trunk"
    request, = requests(opener.open)
    assert request.full_url == f"{BASE}/repos/{REPO}"
    assert not request.has_header("Authorization")


def test_fetch_only_failed_jobs_with_limit_and_utf8_replacement(client, opener):
    opener.open.side_effect = [
        response({"jobs": [job(1, "success"), job(2, "cancelled"), job(), job(8)]}),
        response(b"failure: \xff\n"),
    ]

    log, = client.fetch_failed_job_logs(REPO, 42, max_jobs=1)

    assert isinstance(log, FailedJobLog)
    assert log.to_dict() == {
        "job_id": 7, "name": "unit", "conclusion": "failure",
        "html_url": "https://example.org/job", "log_text": "failure: \ufffd\n",
    }
    assert [request.full_url for request in requests(opener.open)] == [JOBS_URL, LOG_URL]


def test_fetch_failed_jobs_follows_pagination_on_api_origin(client, opener):
    opener.open.side_effect = [
        response({"jobs": [job(1, "success")]}, headers={
            "Link": '<https://other.example/jobs?page=2>; rel="next"',
        }),
        response({"jobs": [job()]}),
        response(b"failure"),
    ]

    assert [log.job_id for log in client.fetch_failed_job_logs(REPO, 42)] == [7]
    assert [request.full_url for request in requests(opener.open)] == [
        JOBS_URL, f"{JOBS_URL}&page=2", LOG_URL,
    ]


def test_fetch_no_failed_jobs(client, opener):
    opener.open.return_value = response({"jobs": [job(1, "success")]})

    assert client.fetch_failed_job_logs(REPO, 42, max_jobs=0) == []
    opener.open.assert_not_called()
    assert client.fetch_failed_job_logs(REPO, 42) == []
    opener.open.assert_called_once()


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_default_opener_strips_token_on_cross_host_redirect(monkeypatch, status):
    signed_url = "https://log-storage.example/run?sig=a%2Fb"
    transport = Mock(side_effect=[
        response({"jobs": [job()]}),
        response(status=status, headers={"Location": signed_url}),
        response(b"redirected log"),
    ])
    monkeypatch.setattr(HTTPSHandler, "do_open", transport)

    log, = GitHubClient(TOKEN).fetch_failed_job_logs(REPO, 42)

    assert log.log_text == "redirected log"
    sent = [call.args[1] for call in transport.call_args_list]
    assert [request.full_url for request in sent] == [JOBS_URL, LOG_URL, signed_url]
    assert sent[1].get_header("Authorization") == f"Bearer {TOKEN}"
    assert not sent[2].has_header("Authorization")


def test_redirect_preserves_same_origin_token_and_drops_it_for_port_change(client, opener):
    opener.open.side_effect = [
        response({"jobs": [job()]}),
        response(status=302, headers={"Location": "/redirected"}),
        response(status=302, headers={"Location": f"{BASE}:443/same"}),
        response(status=302, headers={"Location": f"{BASE}:8443/different-port"}),
        response(status=302, headers={"Location": f"{BASE}/back"}),
        response(b"log"),
    ]

    assert client.fetch_failed_job_logs(REPO, 42)[0].log_text == "log"
    assert [request.get_header("Authorization") for request in requests(opener.open)] == [
        f"Bearer {TOKEN}", f"Bearer {TOKEN}", f"Bearer {TOKEN}", f"Bearer {TOKEN}", None, None,
    ]


@pytest.mark.parametrize("location", [
    "http://api.github.com/insecure", "ftp://storage.example/log", "https://user@storage.example/",
])
def test_rejects_unsafe_redirect(client, opener, location):
    opener.open.side_effect = [
        response({"jobs": [job()]}), response(status=302, headers={"Location": location}),
    ]

    with pytest.raises(GitHubAPIError) as error:
        client.fetch_failed_job_logs(REPO, 42)

    assert error.value.status_code == 302
    assert opener.open.call_count == 2


def test_http_api_base_allows_same_origin_http_and_strips_token_on_https(opener):
    def open_request(request, *, timeout):
        return opener.open(request, timeout=timeout)

    client = GitHubClient(TOKEN, api_base="http://localhost:8080", opener=open_request)
    opener.open.side_effect = [
        response({"jobs": [job()]}),
        response(status=302, headers={"Location": "/same-origin"}),
        response(status=302, headers={"Location": "https://localhost:8080/secure"}),
        response(b"log"),
    ]

    assert client.fetch_failed_job_logs(REPO, 42)[0].log_text == "log"
    sent = requests(opener.open)
    assert sent[2].full_url == "http://localhost:8080/same-origin"
    assert sent[2].get_header("Authorization") == f"Bearer {TOKEN}"
    assert sent[3].full_url == "https://localhost:8080/secure"
    assert not sent[3].has_header("Authorization")


def test_redirect_limit(client, opener):
    opener.open.side_effect = [response({"jobs": [job()]})] + [
        response(status=302, headers={"Location": "/loop"}) for _ in range(6)
    ]

    with pytest.raises(GitHubAPIError, match="redirect limit") as error:
        client.fetch_failed_job_logs(REPO, 42)

    assert error.value.status_code == 302
    assert opener.open.call_count == 7


def test_zip_logs_read_entries_in_order_without_extracting(client, opener):
    archive = zip_body({"steps/": b"", "steps/01.txt": b"first", "../02.txt": b"second \xff"})
    opener.open.side_effect = [response({"jobs": [job()]}), response(archive)]

    assert client.fetch_failed_job_logs(REPO, 42)[0].log_text == "first\nsecond \ufffd"


def test_zip_bomb_above_cumulative_limit(opener):
    limit = 1024
    archive = zip_body({"one.txt": b"a" * 600, "two.txt": b"b" * 600})
    assert len(archive) < limit
    opener.open.side_effect = [response({"jobs": [job()]}), response(archive)]

    with pytest.raises(GitHubAPIError, match="Decompressed log exceeds 1024 bytes"):
        GitHubClient(opener=opener, max_log_bytes=limit).fetch_failed_job_logs(REPO, 42)


@pytest.mark.parametrize("size", [8, 9])
def test_wire_limit_bounds_read_and_accepts_exact_size(opener, size):
    log_response = response(b"x" * size)
    log_response.read = Mock(wraps=log_response.read)
    opener.open.side_effect = [response({"jobs": [job()]}), log_response]
    client = GitHubClient(opener=opener, max_log_bytes=8)

    if size == 8:
        assert client.fetch_failed_job_logs(REPO, 42)[0].log_text == "x" * size
    else:
        with pytest.raises(GitHubAPIError, match="response exceeds 8 bytes"):
            client.fetch_failed_job_logs(REPO, 42)
    log_response.read.assert_called_once_with(9)
    assert log_response.fp.closed


def test_invalid_zip_is_wrapped(client, opener):
    opener.open.side_effect = [response({"jobs": [job()]}), response(b"PK\x03\x04invalid")]

    with pytest.raises(GitHubAPIError, match="Invalid GitHub log archive"):
        client.fetch_failed_job_logs(REPO, 42)


def test_zip_decode_error_redacts_entry_name(client, opener):
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(f"{TOKEN}.txt", b"original payload")
    corrupt = buffer.getvalue().replace(b"original payload", b"modified payload")
    opener.open.side_effect = [response({"jobs": [job()]}), response(corrupt)]

    with pytest.raises(GitHubAPIError) as error:
        client.fetch_failed_job_logs(REPO, 42)

    assert "CRC" in str(error.value)
    assert TOKEN not in str(error.value)
    assert "[redacted].txt" in str(error.value)


@pytest.mark.parametrize("status", [401, 403, 404, 429])
def test_http_error_redacts_token(client, opener, status):
    body = io.BytesIO(TOKEN.encode())
    opener.open.side_effect = HTTPError(f"{BASE}/{TOKEN}", status, f"denied {TOKEN}", {}, body)

    with pytest.raises(GitHubAPIError) as error:
        client.get_default_branch(REPO)

    assert error.value.status_code == status
    assert TOKEN not in str(error.value)
    assert "[redacted]" in str(error.value)
    assert error.value.__suppress_context__
    assert body.closed


@pytest.mark.parametrize("failure", [URLError(f"network failure {TOKEN}"), TimeoutError(TOKEN)])
def test_network_error_redacts_token(client, opener, failure):
    opener.open.side_effect = failure

    with pytest.raises(GitHubAPIError) as error:
        client.get_default_branch(REPO)

    assert error.value.status_code is None
    assert TOKEN not in str(error.value)
    assert "[redacted]" in str(error.value)
    assert error.value.__suppress_context__


@pytest.mark.parametrize("body", [b"{invalid", b"\xff"])
def test_invalid_json_is_wrapped(client, opener, body):
    opener.open.return_value = response(body)

    with pytest.raises(GitHubAPIError, match="Invalid GitHub JSON response"):
        client.get_default_branch(REPO)


def test_repr_omits_token_even_when_in_api_base(opener):
    client = GitHubClient(TOKEN, api_base=f"{BASE}/{TOKEN}", opener=opener)

    assert TOKEN not in repr(client)


@pytest.mark.parametrize("pulls, expected", [([{"number": 11}, {"number": 12}], {"number": 11}), ([], None)])
def test_find_existing_autofix_pr(client, opener, pulls, expected):
    opener.open.return_value = response(pulls)
    head = "ci-autofix/fix&state=closed"

    assert client.find_existing_autofix_pr(REPO, head_branch=head) == expected

    request, = requests(opener.open)
    url = urlsplit(request.full_url)
    assert request.get_method() == "GET"
    assert url.path == f"/repos/{REPO}/pulls"
    assert parse_qs(url.query) == {"state": ["open"], "head": [f"example:{head}"]}


def test_create_draft_pr_defaults_to_draft(client, opener):
    opener.open.return_value = response({"number": 11}, status=201)

    assert client.create_draft_pr(
        REPO, title="Fix CI", body="Summary", head="ci-autofix/run-42", base="main",
    ) == {"number": 11}

    request, = requests(opener.open)
    assert request.get_method() == "POST"
    assert request.full_url == f"{BASE}/repos/{REPO}/pulls"
    assert request.get_header("Content-type") == "application/json"
    assert json.loads(request.data) == {
        "title": "Fix CI", "body": "Summary", "head": "ci-autofix/run-42", "base": "main",
        "draft": True,
    }


@pytest.mark.parametrize("repo, head, base", [
    (REPO, "other/fix", "main"),
    (REPO, "ci-autofix/fix", "ci-autofix/fix"),
    (REPO, "ci-autofix/fix", ""),
    (REPO, "ci-autofix/fix", "main\r\n"),
    (REPO, "ci-autofix/fix", "main\x85"),
    ("example/project?admin=1", "ci-autofix/fix", "main"),
    ("example/..", "ci-autofix/fix", "main"),
    ("../project", "ci-autofix/fix", "main"),
    ("example/project\n", "ci-autofix/fix", "main"),
])
def test_create_draft_pr_rejects_invalid_inputs(client, opener, repo, head, base):
    with pytest.raises(ValueError):
        client.create_draft_pr(repo, title="Fix", body="", head=head, base=base)

    opener.open.assert_not_called()


def test_post_pr_comment(client, opener):
    opener.open.return_value = response({"id": 5}, status=201)

    assert client.post_pr_comment(REPO, 11, "已修复") == {"id": 5}

    request, = requests(opener.open)
    assert request.get_method() == "POST"
    assert request.full_url == f"{BASE}/repos/{REPO}/issues/11/comments"
    assert json.loads(request.data) == {"body": "已修复"}


def test_post_redirect_is_rejected_without_resending_payload(client, opener):
    opener.open.return_value = response(status=307, headers={"Location": "/redirected"})

    with pytest.raises(GitHubAPIError, match="redirect rejected for POST") as error:
        client.post_pr_comment(REPO, 11, "comment")

    assert error.value.status_code == 307
    opener.open.assert_called_once()


@pytest.mark.parametrize("invalid_id", [True, False, 0, -1, 1.5, "7", None])
def test_run_and_pr_ids_reject_nonpositive_or_noninteger_values(client, opener, invalid_id):
    with pytest.raises(ValueError, match="run_id"):
        client.get_workflow_run(REPO, invalid_id)
    with pytest.raises(ValueError, match="run_id"):
        client.fetch_failed_job_logs(REPO, invalid_id)
    with pytest.raises(ValueError, match="pr_number"):
        client.post_pr_comment(REPO, invalid_id, "comment")

    opener.open.assert_not_called()


@pytest.mark.parametrize("invalid_id", [True, 0, -1, "7/../../repos"])
def test_job_id_from_api_is_validated_before_fetching_log(client, opener, invalid_id):
    opener.open.return_value = response({"jobs": [job(invalid_id)]})

    with pytest.raises(ValueError, match="job_id"):
        client.fetch_failed_job_logs(REPO, 42)

    opener.open.assert_called_once()
