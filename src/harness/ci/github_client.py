"""Standard-library GitHub REST client for CI runs, logs, and pull requests."""

from __future__ import annotations

import io
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from dataclasses import asdict, dataclass
from http.client import HTTPException, HTTPMessage, HTTPResponse
from typing import IO, Any, Protocol, cast
from urllib.response import addinfourl

from harness.config import redact_api_keys

_DEFAULT_MAX_BYTES = 10 * 1024 * 1024
_MAX_REDIRECTS = 5
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_REPO = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_NEXT_PAGE = re.compile(r'<[^>]+>;\s*rel="next"')


class GitHubAPIError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code: int | None = status_code


@dataclass
class WorkflowRunInfo:
    run_id: int
    repo: str
    head_sha: str
    head_branch: str | None
    conclusion: str | None
    status: str
    html_url: str
    workflow_name: str
    event: str
    pull_requests: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FailedJobLog:
    job_id: int
    name: str
    conclusion: str
    html_url: str
    log_text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: urllib.request.Request, fp: IO[bytes], code: int, msg: str,
        headers: HTTPMessage, newurl: str,
    ) -> None:
        return None


def _origin(url: str) -> tuple[str, str, int]:
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("expected an HTTP(S) origin without user information")
    port = parsed.port
    default_port = 443 if parsed.scheme == "https" else 80
    return parsed.scheme, parsed.hostname, port if port is not None else default_port


def _validate_repo(repo: str) -> None:
    if not isinstance(repo, str) or not _REPO.fullmatch(repo):
        raise ValueError("repo must be in owner/name format")
    if {".", ".."}.intersection(repo.split("/")):
        raise ValueError("repo must not contain dot path segments")


def _validate_id(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


class _OpenRequest(Protocol):
    def __call__(self, request: urllib.request.Request, /, *, timeout: float) -> HTTPResponse | addinfourl: ...


class _RequestOpener(Protocol):
    @property
    def open(self) -> _OpenRequest: ...


class GitHubClient:
    """Accept an optional single-request opener, either callable or with an open method.

    The opener returns a response or raises HTTPError for HTTP failures, including redirects.
    """

    def __init__(
        self,
        token: str = "",
        *,
        api_base: str = "https://api.github.com",
        opener: _RequestOpener | _OpenRequest | None = None,
        max_log_bytes: int = _DEFAULT_MAX_BYTES,
        timeout: float = 30,
    ):
        _validate_id("max_log_bytes", max_log_bytes)
        self._api_base = api_base.rstrip("/")
        self._api_origin = _origin(self._api_base)
        self._token = token
        self._max_log_bytes = max_log_bytes
        self._timeout = timeout
        if opener is None:
            opener = urllib.request.build_opener(_NoRedirect())
        self._open = cast(_OpenRequest, getattr(opener, "open", opener))

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"

    def _error(self, message: str, status_code: int | None = None) -> GitHubAPIError:
        if self._token:
            message = redact_api_keys(message, (self._token,))
        return GitHubAPIError(message, status_code)

    def _request(
        self,
        path: str,
        *,
        payload: dict[str, object] | None = None,
        max_bytes: int = _DEFAULT_MAX_BYTES,
    ) -> tuple[bytes, str]:
        url = f"{self._api_base}{path}"
        origin = self._api_origin
        send_token = bool(self._token)
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "coding-agent-harness",
        }
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        for redirects in range(_MAX_REDIRECTS + 1):
            status = None
            try:
                request = urllib.request.Request(url, data=data, headers=headers)
                if send_token:
                    request.add_unredirected_header("Authorization", f"Bearer {self._token}")
                try:
                    response: HTTPResponse | addinfourl = self._open(request, timeout=self._timeout)
                except urllib.error.HTTPError as exc:
                    if exc.code not in _REDIRECT_STATUSES:
                        try:
                            raise self._error(f"GitHub HTTP error: {exc}", exc.code) from None
                        finally:
                            exc.close()
                    response = exc
                with response:
                    status = response.getcode()
                    if status in _REDIRECT_STATUSES:
                        location = response.headers.get("Location")
                    else:
                        if status is not None and not 200 <= status < 300:
                            raise self._error(f"GitHub HTTP error: {status}", status)
                        body = response.read(max_bytes + 1)
                        if len(body) > max_bytes:
                            raise self._error(f"GitHub response exceeds {max_bytes} bytes", status)
                        return body, response.headers.get("Link", "")
                if data is not None:
                    raise self._error("GitHub redirect rejected for POST", status)
                if not location:
                    raise self._error("GitHub redirect missing Location", status)
                if redirects == _MAX_REDIRECTS:
                    raise self._error("GitHub redirect limit exceeded", status)
                target_url = urllib.parse.urljoin(url, location)
                target_origin = _origin(target_url)
                if target_origin[0] == "http" and target_origin != self._api_origin:
                    raise self._error("GitHub redirect requires HTTPS", status)
                send_token = send_token and target_origin == origin
                url, origin = target_url, target_origin
            except (OSError, ValueError, HTTPException) as exc:
                raise self._error(f"GitHub request failed: {exc}", status) from None
        raise AssertionError("redirect loop exhausted")

    def _json(self, path: str, *, payload: dict[str, object] | None = None) -> tuple[Any, str]:
        body, link = self._request(path, payload=payload)
        try:
            return json.loads(body.decode("utf-8")), link
        except (ValueError, RecursionError) as exc:
            raise self._error(f"Invalid GitHub JSON response: {exc}") from None

    def get_workflow_run(self, repo: str, run_id: int) -> WorkflowRunInfo:
        _validate_repo(repo)
        _validate_id("run_id", run_id)
        run, _ = self._json(f"/repos/{repo}/actions/runs/{run_id}")
        return WorkflowRunInfo(
            run_id=run["id"],
            repo=repo,
            head_sha=run["head_sha"],
            head_branch=run.get("head_branch"),
            conclusion=run.get("conclusion"),
            status=run["status"],
            html_url=run["html_url"],
            workflow_name=run["name"],
            event=run["event"],
            pull_requests=run.get("pull_requests", []),
        )

    def get_default_branch(self, repo: str) -> str:
        _validate_repo(repo)
        data, _ = self._json(f"/repos/{repo}")
        return cast(str, data["default_branch"])

    def _decode_log(self, body: bytes) -> str:
        if not body.startswith(b"PK\x03\x04"):
            return body.decode("utf-8", errors="replace")

        remaining = self._max_log_bytes
        parts = []
        try:
            with zipfile.ZipFile(io.BytesIO(body)) as archive:
                for entry in archive.infolist():
                    if entry.is_dir():
                        continue
                    if entry.file_size > remaining:
                        raise self._error(f"Decompressed log exceeds {self._max_log_bytes} bytes")
                    with archive.open(entry) as stream:
                        raw = stream.read(remaining + 1)
                    remaining -= len(raw)
                    if remaining < 0:
                        raise self._error(f"Decompressed log exceeds {self._max_log_bytes} bytes")
                    if raw:
                        parts.append(raw.decode("utf-8", errors="replace"))
        except GitHubAPIError:
            raise
        except (zipfile.BadZipFile, OSError, EOFError, ValueError, RuntimeError, zlib.error) as exc:
            raise self._error(f"Invalid GitHub log archive: {exc}") from None
        return "\n".join(parts)

    def fetch_failed_job_logs(
        self, repo: str, run_id: int, *, max_jobs: int = 5
    ) -> list[FailedJobLog]:
        _validate_repo(repo)
        _validate_id("run_id", run_id)
        if isinstance(max_jobs, bool) or not isinstance(max_jobs, int) or max_jobs < 0:
            raise ValueError("max_jobs must be a non-negative integer")
        logs: list[FailedJobLog] = []
        page = 1
        while len(logs) < max_jobs:
            path = f"/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"
            if page > 1:
                path += f"&page={page}"
            data, link = self._json(path)
            for job in data["jobs"]:
                if job.get("conclusion") != "failure":
                    continue
                job_id = job["id"]
                _validate_id("job_id", job_id)
                body, _ = self._request(
                    f"/repos/{repo}/actions/jobs/{job_id}/logs", max_bytes=self._max_log_bytes
                )
                logs.append(FailedJobLog(
                    job_id=job_id,
                    name=job["name"],
                    conclusion=job["conclusion"],
                    html_url=job["html_url"],
                    log_text=self._decode_log(body),
                ))
                if len(logs) == max_jobs:
                    return logs
            if not _NEXT_PAGE.search(link):
                break
            page += 1
        return logs

    def find_existing_autofix_pr(self, repo: str, *, head_branch: str) -> dict[str, Any] | None:
        _validate_repo(repo)
        owner, _ = repo.split("/")
        query = urllib.parse.urlencode({"state": "open", "head": f"{owner}:{head_branch}"})
        pulls, _ = self._json(f"/repos/{repo}/pulls?{query}")
        return cast(dict[str, Any] | None, pulls[0] if pulls else None)

    def create_draft_pr(
        self, repo: str, *, title: str, body: str, head: str, base: str, draft: bool = True
    ) -> dict[str, Any]:
        _validate_repo(repo)
        if not isinstance(head, str) or not head.startswith("ci-autofix/"):
            raise ValueError("head must start with ci-autofix/")
        if not isinstance(base, str) or not base or _CONTROL.search(base) or head == base:
            raise ValueError("base must be non-empty, free of control characters, and differ from head")
        pr, _ = self._json(f"/repos/{repo}/pulls", payload={
            "title": title, "body": body, "head": head, "base": base, "draft": draft,
        })
        return cast(dict[str, Any], pr)

    def post_pr_comment(self, repo: str, pr_number: int, body: str) -> dict[str, Any]:
        _validate_repo(repo)
        _validate_id("pr_number", pr_number)
        comment, _ = self._json(f"/repos/{repo}/issues/{pr_number}/comments", payload={"body": body})
        return cast(dict[str, Any], comment)
