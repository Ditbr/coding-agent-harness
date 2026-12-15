from __future__ import annotations

import json
import os
import selectors
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import tomllib
from contextlib import ExitStack, closing, contextmanager
from http.client import BadStatusLine, HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Barrier, Event, Lock, Thread
from types import SimpleNamespace
from urllib.parse import quote, urlencode

import pytest

from harness.__main__ import build_parser, main
from harness.config import redact_diagnostic_text
from harness.context.manager import ContextManager
from harness.desktop import DesktopStudioService, SolveConflictError, create_desktop_server
from harness.desktop import server as desktop_http
from harness.desktop import service as desktop_service
from harness.desktop.budget import RECONCILIATION_MARKER, BudgetLedger, BudgetReconciliationError
from harness.events.schema import Observation, TokenUsage, ToolCallRequest
from harness.events.stream import JsonlTrajectoryLogger
from harness.llm.client import LLMResponse, MockLLMClient
from harness.runtime.health import TunnelHealthMonitor, ZombieReaper
from harness.tools.registry import ToolSpec

TOKEN = "synthetic-desktop-token"
KEY = "synthetic-gateway-primary"
OTHER_KEY = "synthetic-gateway-secondary"
MCP_SECRET = "synthetic-mcp-secret"
MCP_ARG = "synthetic-mcp-arg-secret"
GITHUB_TOKEN = "synthetic-github-credential"
INSTANCE = "example__project-1"
JOB_PATH = "/api/studio/solve/jobs"
HISTORY_CLEAR = "/api/studio/solve/history/clear"
START = "/api/studio/solve/start"
SETTINGS = "/api/studio/settings"
PROBE = SETTINGS + "/test"
GIT_CHECK = "/api/studio/git/check"
FILES = "/api/studio/files"
TERMINAL = "/api/studio/terminal"
APPROVALS = "/api/studio/approvals"
CREDENTIALS = "/api/studio/credentials"
RESTRICTED_ERROR = "Workspace is in restricted mode; trust the workspace to run code or modify files"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    setting_names = {
        f"{'HARNESS' if section == 'context' else section.upper()}_{field.upper()}"
        for section, fields in desktop_service._SETTING_FIELDS.items()
        for field in fields
    }
    setting_names.update({"DOCKER_CONTEXT", "HARNESS_TRAJECTORIES_DIR", "SANDBOX_CMD_TIMEOUT"})
    setting_names.update(f"LLM_{rate.upper()}_USD" for rate in desktop_service._RATE_FIELDS)
    setting_names.update(
        name for name in os.environ if name.startswith(("LLM_", "HARNESS_", "SANDBOX_"))
        or desktop_service._SECRET_ENV_NAME.search(name)
    )
    for name in setting_names:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("LLM_MODEL", "synthetic-model")
    monkeypatch.setenv("HARNESS_TRAJECTORIES_DIR", str(tmp_path / "trajectories"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "number.py").write_text("value = 1\n")
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "number.py"], check=True)
    subprocess.run(
        [*git, "-c", "user.name=Desktop Test", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "Synthetic baseline"], check=True,
    )
    return repo


@pytest.fixture
def studio(workspace, tmp_path):
    service = DesktopStudioService(workspace, tmp_path / "runs")
    yield service
    service.shutdown()


@contextmanager
def running(service, *, token=None, host="127.0.0.1"):
    with create_desktop_server(service=service, host=host, auth_token=token) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(timeout=5)


def request(port, path, method="GET", data=None, *, token=None, headers=None, host="127.0.0.1"):
    headers = dict(headers or {})
    if token is not None:
        headers["X-Harness-Token"] = token
    with connection(port, host) as client:
        client.request(method, path, json.dumps(data) if data is not None else None, headers)
        response = client.getresponse()
        return response.status, dict(response.getheaders()), response.read()


@contextmanager
def connection(port, host="127.0.0.1"):
    client = HTTPConnection(host, port, timeout=5)
    try:
        yield client
    finally:
        client.close()


def api(port, path, method="GET", data=None, *, token=TOKEN):
    code, _, payload = request(port, path, method, data, token=token)
    return code, json.loads(payload)


def assert_restricted_http(port):
    code, status = api(port, "/api/studio/status")
    assert code == 200 and status["restricted"] is True
    for route, body in (
        (START, {"task": "Inspect the synthetic workspace"}),
        (HISTORY_CLEAR, {}),
        (TERMINAL + "/exec", {"command": "touch terminal-fixture"}),
        (FILES + "/write", {"path": "number.py", "content": "value = 2\n"}),
        (FILES + "/mkdir", {"path": "fixture-folder"}),
        (FILES + "/rename", {"path": "number.py", "new_path": "renamed.py"}),
        (FILES + "/delete", {"path": "number.py"}),
        ("/api/studio/mcp/discover", {"config_path": "fixture-mcp.json"}),
        ("/api/studio/pool/gc", {"dry_run": False}),
        (SETTINGS, {"sandbox": {"docker_context": "synthetic-context"}}),
    ):
        assert api(port, route, "POST", body) == (403, {"error": RESTRICTED_ERROR})
    code, listing = api(port, FILES + "/list")
    assert code == 200 and "number.py" in [entry["path"] for entry in listing["entries"]]
    code, source = api(port, FILES + "/read?path=number.py")
    assert code == 200 and source["content"] == "value = 1\n"
    assert api(port, SETTINGS)[0] == 200
    assert api(port, JOB_PATH) == (200, {"jobs": []})
    assert api(port, JOB_PATH + "/missing")[0] == 404
    assert request(port, "/dashboard")[0] == 200


def test_restricted_service_preserves_read_only_access(workspace, tmp_path, monkeypatch):
    def unexpected_read(_repo):
        pytest.fail("Restricted service attempted to load workspace dotenv")

    monkeypatch.setattr(desktop_service, "_dotenv", unexpected_read)
    settings_path = workspace / "harness-config.json"
    service = DesktopStudioService(workspace, tmp_path / "runs", restricted=True, settings_path=settings_path)
    with running(service, token=TOKEN) as port:
        assert_restricted_http(port)
        assert api(port, SETTINGS, "POST", {"llm": {"model": "synthetic-restricted-model"}}) == (
            403, {"error": RESTRICTED_ERROR},
        )
    assert {entry.name for entry in workspace.iterdir()} == {".git", "number.py"}


def test_permission_error_response_redacts_credentials(studio, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", KEY)

    def fail(_path):
        raise PermissionError(f"Synthetic path denied for {KEY} and {TOKEN}")

    monkeypatch.setattr(studio, "read_file", fail)
    with running(studio, token=TOKEN) as port:
        assert api(port, FILES + "/read?path=number.py") == (
            403, {"error": "Synthetic path denied for [redacted] and [redacted]"},
        )


def raw_post(port, headers, body=b"", path="/api/studio/pool/gc"):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as client:
        client.sendall(
            f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n".encode()
            + headers + b"\r\n" + body,
        )
        client.shutdown(socket.SHUT_WR)
        with client.makefile("rb") as response:
            return int(response.readline().split()[1])


@pytest.mark.parametrize("host", ["0.0.0.0", "example.invalid", "127.0.0.2", ""])
def test_non_loopback_rejected(host, studio):
    with pytest.raises(ValueError, match="Desktop host"):
        create_desktop_server(service=studio, host=host)


def test_loopback_alias_and_ipv6(studio):
    with running(studio, host="localhost") as port:
        assert request(port, "/api/studio/status")[0] == 200
    with socket.socket(socket.AF_INET6) as test_socket:
        try:
            test_socket.bind(("::1", 0))
        except OSError:
            pytest.skip("IPv6 loopback unavailable")
    with running(studio, host="::1") as port:
        assert request(port, "/api/studio/status", host="::1")[0] == 200


def test_token_auth_status_and_browser_boundaries(studio, workspace, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", KEY)
    monkeypatch.setenv("LLM_API_KEYS", OTHER_KEY)
    monkeypatch.setenv("LLM_BASE_URL", f"http://127.0.0.1:1/v1?key={KEY}")
    sample = workspace / ".mcp.json.example"
    sample.touch()
    assert studio.status()["default_mcp_config"] == str(sample)
    primary = workspace / ".mcp.json"
    primary.touch()
    calls = []
    compare = desktop_http.hmac.compare_digest

    def record(candidate, expected):
        calls.append((candidate, expected))
        return compare(candidate, expected)

    monkeypatch.setattr(desktop_http.hmac, "compare_digest", record)
    with running(studio, token=TOKEN) as port:
        for method, path in (
            ("GET", "/api/studio/status"), ("GET", GIT_CHECK), ("GET", JOB_PATH),
            ("GET", f"{JOB_PATH}/missing/events"), ("HEAD", f"{JOB_PATH}/missing"),
            ("POST", START), ("POST", f"{JOB_PATH}/missing/cancel"),
            ("POST", "/api/studio/mcp/discover"), ("GET", "/api/studio/mcp/config-example"),
            ("GET", "/api/studio/pool/status"), ("POST", "/api/studio/pool/gc"),
            ("GET", SETTINGS), ("POST", SETTINGS), ("POST", PROBE),
            ("POST", HISTORY_CLEAR),
            ("OPTIONS", "/api/studio/status"), ("GET", "/api/st%75dio/status"),
        ):
            assert request(port, path, method)[0] == 401
        code, _, body = request(port, "/api/studio/status?token=" + TOKEN, token="wrong")
        assert code == 401 and json.loads(body) == {
            "error": "Invalid or missing X-Harness-Token", "error_code": "workspace_session_expired",
        }
        assert calls[-1] == (b"wrong", TOKEN.encode())
        code, data = api(port, "/api/studio/status")
        assert code == 200
        assert calls[-1] == (TOKEN.encode(), TOKEN.encode())
        git = data.pop("git")
        assert git["status"] == "ready" and git["is_repo"] is True and git["installed"] is True
        assert git["version"].startswith("git version ") and git["message"] == ""
        assert api(port, GIT_CHECK) == (200, git)
        assert request(port, GIT_CHECK, token=TOKEN, headers={"Host": "example.invalid"})[0] == 403
        assert api(port, GIT_CHECK, "POST", {})[0] == 404
        assert data == {
            "version": desktop_service.__version__,
            "restricted": False,
            "default_repo": str(workspace), "default_runs_dir": str(studio.runs_dir),
            "default_mcp_config": str(primary), "llm_configured": True,
            "llm_model": "synthetic-model", "llm_base_url": "http://127.0.0.1:1/v1?key=[redacted]",
            "model": "synthetic-model",
            "usd_to_cny": 7.2, "active_job": None,
            "active_jobs": [], "active_job_count": 0, "max_concurrent_jobs": 4,
            "history": {"persisted_count": 0, "degraded": False, "degraded_reason": ""},
            "budget": {
                "daily_spent_usd": 0, "monthly_spent_usd": 0, "daily_reserved_usd": 0, "monthly_reserved_usd": 0,
                "daily_limit_usd": None, "monthly_limit_usd": None,
            },
        }
        assert all(value not in json.dumps(data) for value in (KEY, OTHER_KEY, TOKEN))
        assert request(port, "/dashboard")[0] == 200
        assert request(port, "/dashboard", headers={"Host": "example.invalid"})[0] == 403
        assert request(port, SETTINGS, token=TOKEN, headers={"Host": "example.invalid"})[0] == 403
        assert request(port, f"{JOB_PATH}/missing/events", token=TOKEN)[0] == 404
        assert request(port, "/api/studio/unknown", token=TOKEN)[0] == 404
        assert request(port, "/api/studio/status", "PUT", token=TOKEN)[0] == 405
    with running(studio) as port:
        assert request(port, START, "POST", {}, headers={"Origin": "http://example.invalid"})[0] == 403
        assert api(port, SETTINGS)[0] == 401
        assert api(port, PROBE, "POST", {})[0] == 401


@pytest.mark.parametrize("unborn", [False, True])
def test_git_probe_reports_current_branch(studio, unborn):
    git = ["git", "-C", str(studio.repo)]
    branch = "fixture-current"
    if unborn:
        subprocess.run([*git, "symbolic-ref", "HEAD", f"refs/heads/{branch}"], check=True)
    else:
        subprocess.run([*git, "checkout", "-qb", branch], check=True)

    result = studio.check_git()
    assert result["status"] == "ready" and result["is_repo"] is True
    assert result["branch"] == branch


def test_git_probe_reports_detached_head(studio):
    git = ["git", "-C", str(studio.repo)]
    subprocess.run([*git, "checkout", "--quiet", "--detach"], check=True)
    sha = subprocess.check_output([*git, "rev-parse", "--short", "HEAD"], text=True).strip()

    result = studio.check_git()
    assert result["status"] == "ready" and result["is_repo"] is True
    assert result["branch"] == f"HEAD@{sha}"


def test_git_probe_redacts_branch(studio, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", KEY)
    subprocess.run(["git", "-C", str(studio.repo), "checkout", "-qb", f"fixture-{KEY}"], check=True)

    assert studio.check_git()["branch"] == "fixture-[redacted]"


@pytest.mark.parametrize("branch_commands", [("symbolic-ref",), ("symbolic-ref", "rev-parse")])
def test_git_probe_keeps_ready_status_when_branch_lookup_times_out(studio, monkeypatch, branch_commands):
    run = subprocess.run
    calls = []

    def run_with_timeout(args, **kwargs):
        calls.append((args, kwargs))
        if args[-1] == "HEAD":
            if args[3] == branch_commands[-1]:
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return subprocess.CompletedProcess(args, 0, " \n", "")
        return run(args, **kwargs)

    monkeypatch.setattr(desktop_service.subprocess, "run", run_with_timeout)
    result = studio.check_git()
    assert result["status"] == "ready" and result["is_repo"] is True
    assert result["branch"] is None and result["message"] == ""
    assert tuple(args[3] for args, _ in calls[2:]) == branch_commands
    env = calls[0][1]["env"]
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["LC_ALL"] == "C"
    for _, kwargs in calls[2:]:
        assert kwargs["env"] is env and kwargs["stdin"] == subprocess.DEVNULL and kwargs["timeout"] == 5


def test_git_probe_never_executes_in_restricted_mode_and_reports_missing_git(workspace, tmp_path, monkeypatch):
    restricted = DesktopStudioService(workspace, tmp_path / "runs", restricted=True)
    trusted = DesktopStudioService(workspace, tmp_path / "runs")

    def unexpected(*args, **kwargs):
        pytest.fail("The Git probe must not run a subprocess in restricted mode or when Git is missing")

    monkeypatch.setattr(desktop_service.subprocess, "run", unexpected)
    monkeypatch.setattr(desktop_service.shutil, "which", lambda _: "/fixture/bin/git")
    with running(restricted, token=TOKEN) as port:
        expected = {
            "installed": True, "version": None, "is_repo": None, "status": "restricted", "message": "", "branch": None,
        }
        assert api(port, GIT_CHECK) == (200, expected)
        assert api(port, "/api/studio/status")[1]["git"] == expected
    monkeypatch.setattr(desktop_service.shutil, "which", lambda _: None)
    git = trusted.check_git()
    assert git["status"] == "missing_git" and git["installed"] is False
    assert git["version"] is None and git["is_repo"] is None and git["branch"] is None


@pytest.mark.parametrize(("probe_error", "status", "is_repo"), [
    ("fatal: not a git repository", "not_a_repo", False),
    ("fatal: detected dubious ownership. See safe.directory", "permission_denied", None),
    (PermissionError(), "permission_denied", None),
    (subprocess.TimeoutExpired("synthetic-git", 5), "permission_denied", None),
])
def test_trusted_git_probe_handles_errors_without_leaking_output(studio, monkeypatch, probe_error, status, is_repo):
    executable = "/fixture/bin/git"
    calls = []
    monkeypatch.setenv("GIT_DIR", "/fixture/unrelated")
    monkeypatch.setenv("HARNESS_DESKTOP_TOKEN", TOKEN)
    monkeypatch.setattr(desktop_service.shutil, "which", lambda _: executable)

    def run(args, *, env, stdin, timeout, **kwargs):
        calls.append(args)
        assert stdin == subprocess.DEVNULL and timeout == 5 and env["GIT_TERMINAL_PROMPT"] == "0"
        assert "HARNESS_DESKTOP_TOKEN" not in env and "GIT_DIR" not in env
        if args == [executable, "--version"]:
            return subprocess.CompletedProcess(args, 0, "git version 2.50.0\n", "")
        if isinstance(probe_error, Exception):
            raise probe_error
        return subprocess.CompletedProcess(args, 128, "", f"{probe_error} {TOKEN}")

    monkeypatch.setattr(desktop_service.subprocess, "run", run)
    git = studio.check_git()
    assert calls == [[executable, "--version"], [executable, "-C", str(studio.repo), "rev-parse", "--is-inside-work-tree"]]
    assert git["installed"] is True and git["version"] == "git version 2.50.0"
    assert git["status"] == status and git["is_repo"] is is_repo
    assert git["branch"] is None
    assert TOKEN not in git["message"] and str(studio.repo) not in git["message"]


@pytest.mark.parametrize(("headers", "body", "code"), [
    (b"", b"", 400),
    (b"Content-Length: 0\r\nContent-Length: 0\r\n", b"", 400),
    (b"Content-Length: 0, 0\r\n", b"", 400),
    (b"Content-Length: +0\r\n", b"", 400),
    (b"Content-Length: -1\r\n", b"", 400),
    (b"Content-Length: 262145\r\n", b"", 413),
    (b"Content-Length: " + b"9" * 5000 + b"\r\n", b"", 413),
    (b"Content-Length: 0\r\nTransfer-Encoding: chunked\r\n", b"", 400),
    (b"Transfer-Encoding: identity\r\n", b"", 400),
    (b"Content-Length: 0\r\nbad line\r\nTransfer-Encoding: chunked\r\n", b"", 400),
    (b"Content-Length: 10\r\n", b"{}", 400),
    (b"Content-Length: 2\r\n", b"[]", 400),
    (b"Content-Length: 1\r\n", b"\xff", 400),
    (b"Content-Length: 262144\r\n", b"{}" + b" " * 262142, 200),
])
def test_post_framing(studio, monkeypatch, headers, body, code):
    monkeypatch.setattr(studio, "pool_gc", lambda **kwargs: {"dry_run": True})
    with running(studio, token=TOKEN) as port:
        token_header = f"X-Harness-Token: {TOKEN}\r\n".encode()
        assert raw_post(port, token_header + headers, body) == code
        assert raw_post(port, b"Transfer-Encoding: chunked\r\n", path="/dashboard") == 400
        assert raw_post(port, b"Content-Length: 0\r\n", path="/dashboard") == 405


def test_dashboard_routes_share_store_and_existing_urls(studio):
    run_id = "synthetic/day/a"
    data = studio.runs_dir / run_id / "agent"
    (data / "trajectories").mkdir(parents=True)
    (data / "results.jsonl").write_text(json.dumps({"instance_id": INSTANCE, "steps": 1}) + "\n")
    (data / "predictions.jsonl").write_text(
        json.dumps({"instance_id": INSTANCE, "model_patch": "-synthetic before\n+synthetic after"}) + "\n",
    )
    (data / "trajectories" / f"{INSTANCE}.jsonl").write_text(
        json.dumps({"step": 1, "event_type": "llm_response", "payload": {"content": "Synthetic"}}) + "\n",
    )
    with running(studio) as port:
        code, headers, html = request(port, "/dashboard")
        assert code == 200 and b"Ablation Overview" in html
        csp = headers["Content-Security-Policy"]
        assert [part.strip() for part in csp.split(";") if "frame-ancestors" in part] == [
            "frame-ancestors harness-studio://workbench",
        ]
        assert request(port, "/")[2] == request(port, "/index.html")[2] == html
        assert request(port, "/dashboard", "HEAD")[2] == b""
        code, runs = api(port, "/api/runs")
        assert code == 200 and [row["run_id"] for row in runs["runs"]] == [run_id]
        path = f"/api/runs/{run_id}"
        assert api(port, path + "/instances")[1]["instances"][0]["instance_id"] == INSTANCE
        code, detail = api(port, f"{path}/instances/{INSTANCE}")
        assert code == 200 and detail["model_patch"].endswith("+synthetic after")
        assert api(port, f"{path}/trajectories/{INSTANCE}") == (200, detail["trajectory"])
        legacy = urlencode({"run": run_id, "instance": INSTANCE})
        assert api(port, f"/api/instance?{legacy}") == (200, detail)
        assert api(port, f"/api/compare?runs={run_id}")[1]["rows"][0]["instance_id"] == INSTANCE
        assert api(port, "/api/compare?runs=")[0] == 400
        assert api(port, f"{path}/instances/absent")[0] == 404
        assert api(port, f"{path}/instances/{INSTANCE}%2Fextra")[0] == 400
        assert api(port, f"{path}/instances/")[0] == 400
        assert api(port, "/api/runs/synthetic/missing/instances")[0] == 404
        assert api(port, "/api/runs/%2e%2e/instances")[0] == 400
        assert api(port, "/%FF")[0] == 400


@pytest.fixture
def mcp_config(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHETIC_MCP_CREDENTIAL", MCP_SECRET)
    script = tmp_path / "mcp_fixture.py"
    pid_file = tmp_path / "child.pid"
    script.write_text(
        """import json, os, pathlib, sys
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
secret = os.environ["AUTH_TOKEN"]
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    method = message["method"]
    if method == "initialize":
        result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}}
    elif method == "tools/list":
        result = {"tools": [{"name": "echo", "description": secret + " " + sys.argv[3],
                            "inputSchema": {"type": "object"}}]}
    else:
        result = {"content": [{"type": "text", "text": "tool echo " + secret + " " + sys.argv[3]}]}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
""",
    )
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": {"test": {
        "command": sys.executable,
        "args": ["-I", str(script), str(pid_file), "--api-key", MCP_ARG],
        "env": {"AUTH_TOKEN": "${SYNTHETIC_MCP_CREDENTIAL}"},
        "timeout_seconds": 2,
    }}}))
    return config, pid_file


def assert_reaped(pid_file):
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_mcp_stdio_discovery_close_errors_and_exports(studio, mcp_config, workspace):
    cfg, pid_file = mcp_config
    with running(studio, token=TOKEN) as port:
        discover = "/api/studio/mcp/discover"
        code, data = api(port, discover, "POST", {"config_path": str(cfg), "strict": True})
        assert code == 200 and data["server_count"] == 1 and data["errors"] == {}
        assert data["tools"][0]["function"]["name"] == "mcp__test__echo"
        assert data["tools"][0]["function"]["description"] == "[redacted] [redacted]"
        assert_reaped(pid_file)

        data = json.loads(cfg.read_text())
        data["mcpServers"]["broken"] = {"command": str(studio.repo / "missing-program")}
        cfg.write_text(json.dumps(data))
        code, data = api(port, discover, "POST", {"config_path": str(cfg)})
        assert code == 200 and data["server_count"] == 2 and list(data["errors"]) == ["broken"]
        assert_reaped(pid_file)
        code, body = api(port, discover, "POST", {"config_path": str(cfg), "strict": True})
        assert code == 400 and "MCP server broken failed" in body["error"]
        cfg.write_text(f'invalid {{ "Authorization": "{MCP_SECRET}"')
        code, body = api(port, discover, "POST", {"config_path": str(cfg)})
        assert code == 400 and MCP_SECRET not in body["error"]
        assert api(port, discover, "POST", {"config_path": str(cfg), "strict": 1})[0] == 400

        exporter = "/api/studio/mcp/config-example"
        code, data = api(port, exporter)
        assert code == 200
        assert data["mcpServers"]["harness"]["args"] == ["mcp", "serve", "--repo", str(workspace)]
        code, headers, raw = request(port, exporter + "?format=codex-toml&allow_write=true", token=TOKEN)
        assert code == 200 and headers["Content-Type"].startswith("application/toml")
        assert tomllib.loads(raw.decode())["mcp_servers"]["coding_harness"]["args"][-1] == "--allow-write"
        assert api(port, exporter + "?format=xml")[0] == 400
        assert api(port, exporter + "?allow_write=1")[0] == 400


def sse_packet(response):
    lines = []
    while line := response.readline():
        line = line.decode().rstrip("\r\n")
        if not line:
            return lines
        lines.append(line)
    return None


def sse_data(packet):
    return json.loads(next(line[6:] for line in packet if line.startswith("data: ")))


@pytest.mark.parametrize("cancel", [False, True])
def test_solve_end_to_end_live_progress_cleanup_and_conflict(
    cancel, workspace, tmp_path, mcp_config, monkeypatch,
):
    cfg, pid_file = mcp_config
    monkeypatch.setenv("LLM_API_KEY", KEY)
    monkeypatch.setenv("LLM_API_KEYS", OTHER_KEY)
    monkeypatch.setenv("GITHUB_TOKEN", GITHUB_TOKEN)
    monkeypatch.setattr(desktop_http, "_HEARTBEAT", .03)
    gate, waiting = Event(), Event()
    closed_loggers = []

    class TrackedLogger(JsonlTrajectoryLogger):
        def close(self):
            was_open = self._file is not None
            super().close()
            if was_open:
                closed_loggers.append(self.output_path)

    monkeypatch.setattr(desktop_service, "JsonlTrajectoryLogger", TrackedLogger)
    edit = ToolCallRequest("1", "edit_file", {
        "path": "number.py", "old_str": "value = 1", "new_str": f"value = 2  # {KEY}",
    })
    last = (
        ToolCallRequest("3", "edit_file", {
            "path": "number.py", "old_str": "value = 2", "new_str": "value = 3",
        }) if cancel else ToolCallRequest("3", "finish", {"summary": f"Updated {OTHER_KEY}"})
    )

    class GatedLLM(MockLLMClient):
        def chat(self, messages, tools=None):
            if self.calls:
                waiting.set()
                assert gate.wait(5)
            return super().chat(messages, tools)

    mock = GatedLLM([
        LLMResponse(
            content=f"{KEY} {OTHER_KEY} {TOKEN} {MCP_SECRET} {MCP_ARG} {GITHUB_TOKEN}",
            tool_calls=[edit, ToolCallRequest("2", "mcp__test__echo", {})],
            usage=TokenUsage(prompt_tokens=10, cached_tokens=5, completion_tokens=2, cost_usd=.02),
        ),
        LLMResponse(
            tool_calls=[last],
            usage=TokenUsage(prompt_tokens=30, cached_tokens=5, completion_tokens=4, cost_usd=.03),
        ),
    ])
    configs = []

    def factory(config):
        configs.append(config)
        return mock

    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=factory, max_concurrent_jobs=1)
    with running(service, token=TOKEN) as port:
        try:
            code, starting = api(port, START, "POST", {
                "task": "x" * 295 + KEY + " repair", "repo": str(workspace),
                "thinking": "enabled", "max_steps": 4, "max_cost_usd": .4,
                "with_repomap_tool": True, "with_compaction": True, "with_loop_recovery": True,
                "mcp_config": str(cfg), "mcp_strict": True,
            })
            assert code == 202 and starting["status"] == "running"
            path = f"{JOB_PATH}/{starting['job_id']}"
            with connection(port) as client:
                client.request("GET", path + "/events", headers={"X-Harness-Token": TOKEN})
                response = client.getresponse()
                assert response.status == 200 and response.headers["Content-Type"].startswith("text/event-stream")
                packets = []
                while not waiting.is_set() or not any(
                    "tool echo" in " ".join(packet) for packet in packets
                ):
                    packet = sse_packet(response)
                    assert packet is not None
                    packets.append(packet)
                observed = api(port, path)[1]
                assert observed["status"] == "running"
                assert observed["patch"].endswith("+value = 2  # [redacted]\n")
                assert observed["steps"] == 1 and observed["cost_cny"] == .144
                assert observed["cache_hit_rate"] == .5
                assert api(port, "/api/studio/status")[1]["active_job"]["job_id"] == starting["job_id"]
                assert api(port, JOB_PATH)[1]["jobs"][0]["status"] == "running"
                assert api(port, START, "POST", {"task": "competing edit"})[0] == 409
                assert sse_packet(response) == [": heartbeat"]
                if cancel:
                    assert api(port, path + "/cancel", "POST", {})[1]["status"] == "cancelling"
                    assert api(port, START, "POST", {"task": "still competing"})[0] == 409
                gate.set()
                while (packet := sse_packet(response)) is not None:
                    packets.append(packet)
        finally:
            gate.set()

        terminal = api(port, path)[1]
        assert terminal == sse_data(packets[-1])
        assert packets[-1][0] == "event: done"
        assert terminal["status"] == ("cancelled" if cancel else "finished")
        assert terminal["summary"] == ("Solve cancelled" if cancel else "Updated [redacted]")
        assert terminal["steps"] == 2 and terminal["prompt_tokens"] == 40
        assert terminal["cached_tokens"] == 10 and terminal["completion_tokens"] == 6
        assert terminal["cost_usd"] == .05 and terminal["cost_cny"] == .36
        assert terminal["cache_hit_rate"] == .25 and terminal["errors"] == []
        assert api(port, "/api/studio/status")[1]["active_job"] is None
        assert api(port, path + "/cancel", "POST", {}) == (200, terminal)
        assert (workspace / "number.py").read_text() == f"value = 2  # {KEY}\n"
        assert closed_loggers == [tmp_path / "trajectories/desktop" / f"{starting['job_id']}.jsonl"]
        records = JsonlTrajectoryLogger.load(closed_loggers[0])
        assert records == [sse_data(packet) for packet in packets if packet[0].startswith("id: ")]
        assert records[0]["event_type"] == "task_started"
        assert records[-1]["event_type"] == "task_finished"
        assert records[-1]["payload"]["status"] == terminal["status"]
        first_response = next(record for record in records if record["event_type"] == "llm_response")
        assert first_response["payload"]["content"] == " ".join(["[redacted]"] * 6)
        combined = json.dumps([packets, terminal, records])
        assert all(secret not in combined for secret in (KEY, OTHER_KEY, TOKEN, MCP_SECRET, MCP_ARG, GITHUB_TOKEN))
        assert "synthetic-gateway" not in records[0]["payload"]["task_preview"]
        assert_reaped(pid_file)
        code, _, replay = request(
            port, path + "/events", token=TOKEN, headers={"Last-Event-ID": str(len(records) - 1)},
        )
        assert code == 200 and replay.count(b"\nid: ") == 0 and b"event: done" in replay
        assert replay.startswith(f"id: {len(records)}\n".encode())
        assert request(port, path + "/events", token=TOKEN, headers={"Last-Event-ID": "-1"})[0] == 400
    assert len(mock.calls) == 2
    assert configs[0].llm.thinking == "enabled"
    assert configs[0].context.auto_compact and configs[0].recover_tool_loops
    assert any(tool["function"]["name"] == "get_repo_map" for tool in mock.calls[0]["tools"])


@pytest.mark.parametrize("params", [
    {"repo": "missing"}, {"repo": "repo/number.py"}, {"repo": 42}, {"repo": ""},
    {"task": " \n"}, {"task": 1}, {"max_steps": 0}, {"max_steps": 101}, {"max_steps": True},
    {"max_steps": 1.0}, {"max_cost_usd": 0}, {"max_cost_usd": -1}, {"max_cost_usd": True},
    {"max_cost_usd": "1"}, {"max_cost_usd": "nan"}, {"max_cost_usd": 10**350},
    {"explorer_mode": []}, {"explorer_mode": "write"}, {"thinking": "auto"},
    {"thinking": None}, {"with_verification": "true"}, {"with_compaction": 0},
    {"with_loop_recovery": None}, {"with_repomap_tool": 1}, {"mcp_strict": ""},
    {"mcp_config": "absent.json"}, {"mcp_config": 5}, {"unexpected": "parameter"},
    {"repo": None}, {"max_steps": None}, {"max_cost_usd": None},
])
def test_invalid_solve_inputs(workspace, tmp_path, params):
    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=lambda _: MockLLMClient([]))
    with running(service, token=TOKEN) as port:
        assert api(port, START, "POST", {"task": "test", **params})[0] == 400
        assert api(port, JOB_PATH) == (200, {"jobs": []})


def test_no_llm_configuration_fails_before_enqueuing(studio, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/v1")
    assert not studio.status()["llm_configured"]
    assert studio.status()["default_mcp_config"] is None
    with running(studio, token=TOKEN) as port:
        assert api(port, START, "POST", {"task": "test"}) == (
            400, {"error": "LLM_API_KEY is not configured"},
        )
        assert api(port, f"{JOB_PATH}/unknown/cancel", "POST", {})[0] == 404
        assert api(port, JOB_PATH) == (200, {"jobs": []})


def test_parallel_solves_stream_independently_and_cancel_one(workspace, tmp_path):
    tasks = ("Synthetic task A", "Synthetic task B")
    models = ("fixture-a", "fixture-b")
    entered = {model: Event() for model in models}
    release = {model: Event() for model in models}

    def factory(config):
        model = config.llm.model

        class GatedLLM(MockLLMClient):
            def chat(self, messages, tools=None):
                entered[model].set()
                assert release[model].wait(5)
                return super().chat(messages, tools)

        return GatedLLM([LLMResponse(tool_calls=[ToolCallRequest("1", "finish", {"summary": model})])])

    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=factory, max_concurrent_jobs=2)
    try:
        with running(service, token=TOKEN) as port, ExitStack() as clients:
            job_ids, responses = [], []
            for task, model in zip(tasks, models, strict=True):
                code, job = api(port, START, "POST", {"task": task, "model": model})
                assert code == 202
                job_ids.append(job["job_id"])
                client = clients.enter_context(connection(port))
                client.request("GET", f"{JOB_PATH}/{job['job_id']}/events", headers={"X-Harness-Token": TOKEN})
                stream = client.getresponse()
                assert stream.status == 200
                packet = sse_packet(stream)
                assert packet is not None and packet[0] == "id: 1"
                first = sse_data(packet)
                assert first["event_type"] == "task_started"
                assert first["run_id"] == job["job_id"]
                assert first["payload"]["task_preview"] == task
                responses.append((stream, first))

            assert all(event.wait(5) for event in entered.values())
            status = api(port, "/api/studio/status")[1]
            assert status["active_job_count"] == status["max_concurrent_jobs"] == 2
            assert [job["job_id"] for job in status["active_jobs"]] == job_ids[::-1]
            assert status["active_job"] == status["active_jobs"][0]
            assert all("patch" not in job for job in status["active_jobs"])
            assert api(port, START, "POST", {"task": "At capacity"}) == (
                409, {"error": "Too many active Solve jobs"},
            )

            first_id, second_id = job_ids
            assert api(port, f"{JOB_PATH}/{first_id}/cancel", "POST", {})[1]["status"] == "cancelling"
            release[models[0]].set()
            for index, (stream, first) in enumerate(responses):
                if index == 1:
                    status = api(port, "/api/studio/status")[1]
                    assert status["active_job_count"] == 1
                    assert status["active_job"]["job_id"] == second_id
                    assert status["active_job"]["status"] == "running"
                    release[models[index]].set()
                records = [first]
                while (packet := sse_packet(stream)) is not None:
                    if packet[0].startswith("id: "):
                        records.append(sse_data(packet))
                    if packet[0] == "event: done":
                        terminal = sse_data(packet)
                        assert terminal["job_id"] == job_ids[index]
                        assert terminal["status"] == ("cancelled", "finished")[index]
                        assert terminal["summary"] == ("Solve cancelled", models[1])[index]
                        break
                else:
                    pytest.fail("Solve stream closed without its terminal snapshot")
                assert records[-1]["event_type"] == "task_finished"
                assert all(record["run_id"] == job_ids[index] for record in records)
                log = tmp_path / "trajectories/desktop" / f"{job_ids[index]}.jsonl"
                assert JsonlTrajectoryLogger.load(log) == records
            status = api(port, "/api/studio/status")[1]
            assert status["active_job"] is None
            assert status["active_job_count"] == 0 and status["active_jobs"] == []
    finally:
        for event in release.values():
            event.set()
        service.shutdown()


@pytest.mark.parametrize("limit", [True, 0, -1, 1.0, "2", None])
def test_invalid_concurrent_job_limit(workspace, limit):
    with pytest.raises(ValueError, match="max_concurrent_jobs must be a positive integer"):
        DesktopStudioService(workspace, max_concurrent_jobs=limit)


@pytest.mark.parametrize("outcome", ["finished", "cancelled", "error"])
def test_solve_debounces_live_diffs_and_refreshes_final_patch(workspace, tmp_path, monkeypatch, outcome):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(desktop_service, "time", SimpleNamespace(monotonic=lambda: clock.now))
    original_diff = desktop_service._SolveWorkspaceRuntime.git_diff
    diff_values = []
    reached_final_step, release = Event(), Event()

    def track_diff(runtime):
        diff_values.append((workspace / "number.py").read_text())
        return original_diff(runtime)

    monkeypatch.setattr(desktop_service._SolveWorkspaceRuntime, "git_diff", track_diff)

    class EditingLLM(MockLLMClient):
        def chat(self, messages, tools=None):
            step = len(self.calls)
            clock.now = (0.0, .25, 1.0, 1.25, 1.5)[step]
            if step == 4:
                reached_final_step.set()
                assert release.wait(5)
                if outcome == "error":
                    raise RuntimeError("Synthetic failure after edits")
            return super().chat(messages, tools)

    responses = [
        LLMResponse(tool_calls=[ToolCallRequest(str(n), "edit_file", {
            "path": "number.py", "old_str": f"value = {n}", "new_str": f"value = {n + 1}",
        })])
        for n in range(1, 5)
    ]
    responses.append(LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Edited"})]))
    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=lambda _: EditingLLM(responses))
    job_id = service.start_solve("Edit the synthetic file")["job_id"]
    try:
        assert reached_final_step.wait(5)
        assert diff_values == ["value = 2\n", "value = 4\n"]
        assert service.get_job(job_id)["patch"].endswith("+value = 4\n")
        if outcome == "cancelled":
            service.cancel_job(job_id)
    finally:
        release.set()
        with service._changed:
            assert service._changed.wait_for(lambda: job_id not in service._active_jobs, timeout=5)
        service.shutdown()
    job = service.get_job(job_id)
    assert job["status"] == outcome
    assert job["patch"].endswith("+value = 5\n")
    assert diff_values == ["value = 2\n", "value = 4\n", "value = 5\n"]


def test_job_history_evicts_oldest_completed_and_keeps_active_jobs(workspace, tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_service, "_FINISHED_JOB_LIMIT", 2)
    entered, release = Event(), Event()
    finish = LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Done"})])

    class WaitingLLM(MockLLMClient):
        def chat(self, messages, tools=None):
            entered.set()
            assert release.wait(5)
            return super().chat(messages, tools)

    clients = iter([WaitingLLM([finish]), *(MockLLMClient([finish]) for _ in range(3))])
    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=lambda _: next(clients))
    try:
        active = service.start_solve("First to start")["job_id"]
        assert entered.wait(5)
        completed = []
        for _ in range(3):
            job_id = service.start_solve("Quick job")["job_id"]
            events, snapshot = service._subscribe_job(job_id, after=0, heartbeat=1)
            assert list(events)[-1][1]["event_type"] == "task_finished"
            completed.append(job_id)
            if len(completed) == 1:
                oldest_snapshot = snapshot
        assert {job["job_id"] for job in service.list_jobs()} == {active, *completed[1:]}
        with pytest.raises(KeyError):
            service.get_job(completed[0])
        assert oldest_snapshot()["status"] == "finished"
        release.set()
        list(service.subscribe_events(active))
        assert {job["job_id"] for job in service.list_jobs()} == set(completed[1:])
    finally:
        release.set()
        service.shutdown()


def test_job_event_buffer_preserves_sse_ids_and_full_trajectory(workspace, tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_service, "_JOB_EVENT_LIMIT", 3)
    entered, release = Event(), Event()
    finish = LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Done"})])

    class WaitingLLM(MockLLMClient):
        def chat(self, messages, tools=None):
            entered.set()
            assert release.wait(5)
            return super().chat(messages, tools)

    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=lambda _: WaitingLLM([finish]))
    with running(service, token=TOKEN) as port:
        job_id = service.start_solve("Synthetic event history")["job_id"]
        events = service.subscribe_events(job_id)
        try:
            assert entered.wait(5)
            assert next(events)[0] == 1
        finally:
            release.set()
        with service._changed:
            assert service._changed.wait_for(lambda: job_id not in service._active_jobs, timeout=5)
        remaining = list(events)
        records = JsonlTrajectoryLogger.load(tmp_path / "trajectories/desktop" / f"{job_id}.jsonl")
        assert len(records) > 4
        tail = list(enumerate(records, 1))[-3:]
        assert remaining == tail
        path = f"{JOB_PATH}/{job_id}/events"
        for cursor, expected in ((1, tail), (len(records) - 1, tail[-1:])):
            code, _, replay = request(port, path, token=TOKEN, headers={"Last-Event-ID": str(cursor)})
            assert code == 200
            assert [int(line[4:]) for line in replay.splitlines() if line.startswith(b"id: ")] == [
                seq for seq, _ in expected
            ]
            assert b"event: done" in replay


def test_simultaneous_starts_and_shutdown_join(workspace, tmp_path):
    gate = Event()
    entered = Barrier(3)
    barrier = Barrier(4)
    outcomes = []

    class BlockingLLM(MockLLMClient):
        def chat(self, messages, tools=None):
            entered.wait(timeout=5)
            assert gate.wait(5)
            return super().chat(messages, tools)

    service = DesktopStudioService(
        workspace, tmp_path / "runs", llm_factory=lambda _: BlockingLLM([]), max_concurrent_jobs=2,
    )

    def start():
        barrier.wait(timeout=5)
        try:
            outcomes.append(service.start_solve("Synthetic task"))
        except SolveConflictError:
            outcomes.append(None)

    contenders = [Thread(target=start) for _ in range(3)]
    for contender in contenders:
        contender.start()
    barrier.wait(timeout=5)
    shutdown = Thread(target=service.shutdown)
    try:
        for contender in contenders:
            contender.join(timeout=5)
        assert len(outcomes) == 3 and outcomes.count(None) == 1
        job_ids = [job["job_id"] for job in outcomes if job is not None]
        entered.wait(timeout=5)
        with service._changed:
            workers = tuple(service._workers.values())
        shutdown.start()
        with service._changed:
            assert service._changed.wait_for(lambda: service._closing, timeout=5)
        assert shutdown.is_alive()
        assert all(service.get_job(job_id)["status"] == "cancelling" for job_id in job_ids)
        with pytest.raises(SolveConflictError, match="shutting down"):
            service.start_solve("After shutdown")
    finally:
        gate.set()
        if shutdown.ident is not None:
            shutdown.join(timeout=5)
        service.shutdown()
    assert len(workers) == 2 and all(not worker.is_alive() for worker in workers)
    assert all(service.get_job(job_id)["status"] == "cancelled" for job_id in job_ids)
    assert service.status()["active_job_count"] == 0


def test_failed_solve_emits_redacted_terminal_events(workspace, tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", GITHUB_TOKEN)

    def fail(config):
        raise RuntimeError(f"LLM gateway returned HTTP 403: synthetic failure for {GITHUB_TOKEN}")

    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=fail)
    with running(service, token=TOKEN) as port:
        _, job = api(port, START, "POST", {"task": "test", "explorer_mode": "preflight"})
        target = f"{JOB_PATH}/{job['job_id']}"
        code, _, stream = request(port, target + "/events", token=TOKEN)
        assert code == 200 and b"event: done" in stream and GITHUB_TOKEN.encode() not in stream
        code, job = api(port, target)
        assert code == 200 and job["status"] == "error"
        assert job["errors"] == ["LLM gateway returned HTTP 403: synthetic failure for [redacted]"]
        assert job["error_code"] == "provider_auth_failed"
        assert api(port, target + "/cancel", "POST", {"extra": True})[0] == 400


@pytest.mark.parametrize("mode", ["preflight", "tool"])
def test_solve_explorer_modes_include_child_usage(mode, workspace, tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", KEY)
    (workspace / "number.py").write_text(f"value = 1  # {KEY}\n")
    report = LLMResponse(
        content=json.dumps({"root_cause_candidates": [], "related_symbols": [], "open_questions": []}),
        usage=TokenUsage(prompt_tokens=30, cached_tokens=10, cost_usd=.02),
    )
    finish = LLMResponse(content="Completed the synthetic task", usage=TokenUsage(prompt_tokens=20))
    route = LLMResponse(tool_calls=[
        ToolCallRequest("explore", "explore_codebase", {"question": "Where is the value defined?"}),
    ])
    read = LLMResponse(tool_calls=[ToolCallRequest("read", "view_file", {"path": "number.py"})])
    mock = MockLLMClient([read, report, finish] if mode == "preflight" else [route, read, report, finish])
    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=lambda _: mock)
    with running(service, token=TOKEN) as port:
        code, job = api(port, START, "POST", {"task": "Inspect the synthetic repo", "explorer_mode": mode})
        assert code == 202
        target = f"{JOB_PATH}/{job['job_id']}"
        code, _, stream = request(port, target + "/events", token=TOKEN)
        assert code == 200 and b"explorer_finished" in stream
        _, job = api(port, target)
        assert job["status"] == "finished" and job["errors"] == []
        assert (job["prompt_tokens"], job["cached_tokens"], job["cost_usd"]) == (50, 10, .02)
        assert job["steps"] == (1 if mode == "preflight" else 2)
    next_explorer_call = mock.calls[1 if mode == "preflight" else 2]
    tool_message = next(msg for msg in next_explorer_call["messages"] if msg["role"] == "tool")
    assert "value = 1  # [redacted]" in tool_message["content"] and KEY not in tool_message["content"]


def test_solve_redacts_tool_observation_before_controller_context(workspace, tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", KEY)
    original_registry = desktop_service.build_default_tool_registry
    original_add = ContextManager.add_observation
    observed = []

    def build_registry(runtime, **kwargs):
        registry = original_registry(runtime, **kwargs)
        registry.register(ToolSpec("fixture_read", "Return synthetic data", {}, lambda: Observation(
            "fixture_read", "ok", f"Public text {KEY}", metadata={"nested": [{KEY: f"Bearer {KEY}"}]},
        )))
        return registry

    def add_observation(context, observation):
        if observation.tool == "fixture_read":
            observed.append(observation.to_dict())
        original_add(context, observation)

    monkeypatch.setattr(desktop_service, "build_default_tool_registry", build_registry)
    monkeypatch.setattr(ContextManager, "add_observation", add_observation)
    mock = MockLLMClient([
        LLMResponse(tool_calls=[ToolCallRequest("test-read", "fixture_read", {})]),
        LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Finished"})]),
    ])
    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=lambda _: mock)
    with running(service, token=TOKEN) as port:
        code, job = api(port, START, "POST", {"task": "Read synthetic data"})
        assert code == 202
        target = f"{JOB_PATH}/{job['job_id']}"
        assert request(port, target + "/events", token=TOKEN)[0] == 200
        assert api(port, target)[1]["status"] == "finished"

    assert len(observed) == 1
    assert observed[0]["metadata"] == {"nested": [{"[redacted]": "Bearer [redacted]"}]}
    assert "Public text [redacted]" in observed[0]["content"] and KEY not in observed[0]["content"]
    tool_message = next(msg for msg in mock.calls[1]["messages"] if msg["role"] == "tool")
    assert tool_message["tool_call_id"] == "test-read"
    assert "Public text [redacted]" in tool_message["content"] and KEY not in tool_message["content"]


def test_solve_runtime_protects_dotenv_and_settings(workspace):
    settings_path = workspace / "harness-config.json"
    protected = [".env", ".env.local", ".envrc", ".env-backup", settings_path.name, ".EnV-private/nested.txt"]
    for name in protected:
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic fixture")
    for alias, target in (("dotenv-alias", ".envrc"), ("settings-alias", settings_path.name)):
        (workspace / alias).symlink_to(target)
        protected.append(alias)
    (workspace / "number.py").write_text("synthetic fixture\n")
    runtime = desktop_service._SolveWorkspaceRuntime(workspace, desktop_service.SandboxConfig(), Lock(), settings_path)

    for name in protected:
        with pytest.raises(PermissionError, match="Path is protected"):
            runtime.read_file(name)
        with pytest.raises(PermissionError, match="Path is protected"):
            runtime.write_file(name, "changed")
        with pytest.raises(PermissionError, match="Path is protected"):
            runtime.list_files(name)
        with pytest.raises(PermissionError, match="Path is protected"):
            runtime.search("synthetic", name, "", 10)
        assert not runtime.file_exists(name)
    assert runtime.list_files() == ["number.py"]
    assert runtime.search("synthetic", ".", "", 10) == (
        1, {"number.py": 1}, {"number.py": [(1, "synthetic fixture")]},
    )
    runtime.write_file("fixture/new.txt", "public fixture")
    assert runtime.read_file("fixture/new.txt") == "public fixture"


def test_solve_and_terminal_child_environments_exclude_credentials(workspace, studio, monkeypatch):
    for name, value in (
        ("HARNESS_DESKTOP_TOKEN", TOKEN), ("GITHUB_TOKEN", GITHUB_TOKEN), ("fixture_key", KEY),
        ("FIXTURE_SECRET", "synthetic-secret"), ("FIXTURE_PASSWORD", "short"),
        ("FIXTURE_AUTH", "synthetic-auth"),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("FIXTURE_LABEL", "public")
    startup = workspace / "startup.sh"
    startup.write_text("export FIXTURE_AUTH=synthetic-startup-secret\n")
    monkeypatch.setenv("BASH_ENV", str(startup))
    command = (
        'printf "%s\\n" "${HARNESS_DESKTOP_TOKEN-unset}" "${GITHUB_TOKEN-unset}" "${fixture_key-unset}" '
        '"${FIXTURE_SECRET-unset}" "${FIXTURE_PASSWORD-unset}" "${FIXTURE_AUTH-unset}"'
    )
    runtime = desktop_service._SolveWorkspaceRuntime(workspace, desktop_service.SandboxConfig(), Lock(), None)
    result = runtime.run_command(command + '; printf "%s" "$FIXTURE_LABEL"')
    assert result.exit_code == 0 and result.stdout.splitlines() == ["unset"] * 6 + ["public"]

    # Exercise the subprocess environment without requiring an OS sandbox in the test runner.
    monkeypatch.setattr(desktop_service, "_terminal_argv", lambda _repo, _cwd, cmd: ["/bin/sh", "-c", cmd])
    result = studio.exec_terminal(command)
    assert result["exit_code"] == 0 and result["output"].splitlines() == ["unset"] * 6


def test_pool_monitor_and_reaper(studio, monkeypatch):
    calls = []
    running_container = {
        "ID": "abc1", "Names": "synthetic-running", "State": "running",
        "Labels": "coding-harness.managed=true,coding-harness.created_at=1",
    }
    stopped = {
        "ID": "abc2", "Names": "synthetic-stopped", "State": "exited",
        "Labels": "coding-harness.managed=true",
    }
    unmanaged = {"ID": "abc3", "Names": "synthetic-unmanaged", "State": "exited"}
    failures = set()

    def docker(command, **kwargs):
        calls.append(command)
        kind = command[1]
        if kind in failures:
            return subprocess.CompletedProcess(command, 1, "", f"synthetic {kind} failure")
        if kind == "info":
            output = "28.0.0"
        elif kind == "ps":
            output = "\n".join(json.dumps(row) for row in (running_container, stopped, unmanaged))
        else:
            assert command == ["docker", "rm", "-f", "abc2"]
            output = ""
        return subprocess.CompletedProcess(command, 0, output, "")

    monkeypatch.setattr(desktop_service, "TunnelHealthMonitor", lambda **kw: TunnelHealthMonitor(runner=docker, **kw))
    monkeypatch.setattr(desktop_service, "ZombieReaper", lambda: ZombieReaper(runner=docker))
    with running(studio, token=TOKEN) as port:
        code, status = api(port, "/api/studio/pool/status")
        assert code == 200 and status["docker_reachable"] and status["state"] == "HEALTHY"
        assert status["server_version"] == "28.0.0"
        assert (status["running"], status["exited"], status["total"]) == (1, 1, 2)
        assert {container["id"] for container in status["containers"]} == {"abc1", "abc2"}
        gc = "/api/studio/pool/gc"
        code, report = api(port, gc, "POST", {"max_age": 10**12})
        assert code == 200 and report["dry_run"] and report["removed"] == []
        assert report["matched"] == ["synthetic-stopped"]
        assert all(command[1] != "rm" for command in calls)
        _, report = api(port, gc, "POST", {"dry_run": False, "max_age": 10**12})
        assert report["removed"] == ["synthetic-stopped"]
        assert api(port, gc, "POST", {"max_age": -1})[0] == 400
        assert api(port, gc, "POST", {"dry_run": 0})[0] == 400

        failures.add("ps")
        assert api(port, "/api/studio/pool/status")[1]["error"] == "synthetic ps failure"
        assert api(port, gc, "POST", {})[1]["errors"] == ["docker ps: synthetic ps failure"]
        failures.add("info")
        code, down = api(port, "/api/studio/pool/status")
        assert code == 200 and not down["docker_reachable"] and down["total"] == 0


@pytest.mark.parametrize("args", [[], ["serve", "--port", "-1"], ["serve", "--port", "65536"],
                                   ["serve", "--host", "0.0.0.0"], ["serve", "--token-env", ""],
                                   ["serve", "--settings-file"]])
def test_desktop_cli_validation(args):
    with pytest.raises(SystemExit) as exc:
        main(["desktop", *args])
    assert exc.value.code == 2


def test_cli_defaults_and_bad_repo(workspace):
    args = build_parser().parse_args(["desktop", "serve"])
    assert (args.host, args.port, args.runs_dir, args.repo, args.token_env, args.print_ready_json) == (
        "127.0.0.1", 0, Path("runs"), Path("."), "HARNESS_DESKTOP_TOKEN", False,
    )
    assert args.settings_file is None and args.parent_watch_stdin is False
    assert main(["desktop", "serve", "--repo", str(workspace / "missing")]) == 2
    assert main(["desktop", "serve", "--repo", str(workspace), "--settings-file", ".env"]) == 2


def test_workspace_dotenv_can_be_disabled(workspace, monkeypatch):
    (workspace / ".env").write_text("LLM_MODEL=synthetic-dotenv-model\n")
    monkeypatch.delenv("LLM_MODEL")
    assert DesktopStudioService(workspace).get_settings()["llm"]["model"] == "synthetic-dotenv-model"

    def unexpected_read(_repo):
        pytest.fail("Workspace dotenv reader called with loading disabled")

    monkeypatch.setattr(desktop_service, "_dotenv", unexpected_read)
    monkeypatch.setenv("LLM_MODEL", "synthetic-process-model")
    service = DesktopStudioService(workspace, load_workspace_dotenv=False)
    assert service.get_settings()["llm"]["model"] == "synthetic-process-model"


def test_secrets_collect_generic_credentials(workspace, monkeypatch):
    short = "1234567"
    dotenv_secret = "synthetic-dotenv-credential"
    (workspace / ".env").write_text(f"FIXTURE_PASSWORD={dotenv_secret}\n")
    monkeypatch.setenv("GITHUB_TOKEN", f"  {GITHUB_TOKEN}  ")
    monkeypatch.setenv("fixture_auth", "12345678")
    monkeypatch.setenv("FIXTURE_SECRET", f"  {short}  ")
    monkeypatch.setenv("FIXTURE_LABEL", "synthetic-public-value")
    secrets = DesktopStudioService(workspace)._secrets()
    assert {GITHUB_TOKEN, "12345678", dotenv_secret}.issubset(secrets)
    assert short not in secrets and "synthetic-public-value" not in secrets
    assert dotenv_secret not in DesktopStudioService(workspace, load_workspace_dotenv=False)._secrets()


@pytest.mark.parametrize(("stop_signal", "restricted", "watch_stdin"), [
    (signal.SIGTERM, False, True), (signal.SIGINT, True, False), (None, True, True),
])
def test_cli_ready_line_auth_and_graceful_shutdown(workspace, tmp_path, stop_signal, restricted, watch_stdin):
    settings_path = tmp_path / "private" / "config.json"
    DesktopStudioService(workspace, settings_path=settings_path).update_settings({
        "llm": {"model": "cli-saved-model"},
    })
    with subprocess.Popen(
        [sys.executable, "-B", "-m", "harness", "desktop", "serve", "--port", "0",
         "--runs-dir", str(tmp_path / "runs"), "--repo", str(workspace),
         "--token-env", "SYNTHETIC_DESKTOP_TOKEN", "--print-ready-json",
         "--settings-file", str(settings_path), *(["--restricted"] if restricted else []),
         *(["--parent-watch-stdin"] if watch_stdin else [])],
        env={"PATH": os.defpath, "SYNTHETIC_DESKTOP_TOKEN": TOKEN},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    ) as child:
        try:
            with selectors.DefaultSelector() as selector:
                assert child.stdout is not None
                selector.register(child.stdout, selectors.EVENT_READ)
                assert selector.select(timeout=5), "CLI did not announce readiness"
                ready_line = child.stdout.readline()
            ready = json.loads(ready_line)
            port = ready["port"]
            assert ready == {
                "url": f"http://127.0.0.1:{port}", "host": "127.0.0.1", "port": port, "pid": child.pid,
            }
            assert port > 0 and TOKEN not in ready_line
            assert request(port, "/api/studio/status")[0] == 401
            code, status = api(port, "/api/studio/status")
            assert code == 200 and status["model"] == "cli-saved-model"
            assert status["restricted"] is restricted
            if restricted:
                assert_restricted_http(port)
            assert api(port, SETTINGS, "POST", {"llm": {"model": "cli-updated-model"}})[0] == 200
            assert child.stdin is not None
            if stop_signal is None:
                child.stdin.write("alive\n")
                child.stdin.flush()
                assert api(port, GIT_CHECK)[0] == 200
                child.stdin.close()
            else:
                child.send_signal(stop_signal)
            # Leave the pipe open during signal shutdown to exercise the daemon watcher.
            child.wait(timeout=5)
            child.stdin.close()
            child.stdin = None
            stdout, stderr = child.communicate(timeout=5)
            assert child.returncode == 0
            assert stdout == stderr == ""
            assert json.loads(settings_path.read_text())["llm"]["model"] == "cli-updated-model"
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)


@pytest.mark.skipif(os.name != "posix", reason="Exercises POSIX Solve and terminal process groups")
def test_parent_eof_reaps_running_solve_and_terminal(workspace, tmp_path, monkeypatch):
    solve_command = 'printf "%s" "$$" > solve-pid; exec sleep 30'
    terminal_command = 'printf "%s" "$$" > terminal-pid; exec sleep 30'
    mock = MockLLMClient([LLMResponse(tool_calls=[
        ToolCallRequest("execute", "run_command", {"command": solve_command}),
    ])])
    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=lambda _: mock)
    server = create_desktop_server(service=service, auth_token=TOKEN)
    monkeypatch.setattr(desktop_http, "create_desktop_server", lambda *args, **kwargs: server)
    monkeypatch.setattr(desktop_service, "_terminal_argv", lambda _repo, _cwd, cmd: ["/bin/sh", "-c", cmd])
    read_fd, write_fd = os.pipe()
    results = []
    server_thread = Thread(target=desktop_http.serve_desktop, kwargs={"watch_parent_stdin": True})
    terminal = Thread(target=lambda: results.append(api(
        server.server_port, TERMINAL + "/exec", "POST", {"command": terminal_command},
    )))
    with os.fdopen(read_fd) as read_pipe, os.fdopen(write_fd, "wb") as write_pipe:
        monkeypatch.setattr(desktop_http.sys, "stdin", read_pipe)
        server_thread.start()
        try:
            code, job = api(server.server_port, START, "POST", {"task": "Run a synthetic command"})
            assert code == 202
            terminal.start()
            markers = [workspace / "solve-pid", workspace / "terminal-pid"]
            for _ in range(250):
                if all(marker.exists() and marker.read_text().strip().isdigit() for marker in markers):
                    break
                Event().wait(.01)
            else:
                pytest.fail("Solve and terminal fixture processes did not start")
            pids = [int(marker.read_text()) for marker in markers]
            write_pipe.close()
            server_thread.join(timeout=5)
            terminal.join(timeout=5)
            assert not server_thread.is_alive() and not terminal.is_alive()
            assert service.get_job(job["job_id"])["status"] == "cancelled"
            assert results[0][0] == 200 and results[0][1]["cancelled"] is True
            for pid in pids:
                with pytest.raises(ProcessLookupError):
                    os.kill(pid, 0)
        finally:
            write_pipe.close()
            server_thread.join(timeout=5)
            if terminal.ident is not None:
                terminal.join(timeout=5)


def test_settings_persist_merge_clear_and_reset(workspace, tmp_path, monkeypatch):
    dot_env = workspace / ".env"
    dotenv_text = (
        f'export LLM_API_KEY="{KEY}" # synthetic\n'
        'LLM_MODEL="dotenv-model"\n'
        'LLM_THINKING=disabled\n'
        'HARNESS_MAX_STEPS=17\n'
        'HARNESS_MASK_THRESHOLD_CHARS=1000\n'
        'SANDBOX_DOCKER_IMAGE=synthetic:default\n'
    )
    dot_env.write_text(dotenv_text)
    monkeypatch.setenv("LLM_API_KEYS", OTHER_KEY)
    saved_key = "synthetic-saved-secret"
    saved_secondary = "synthetic-saved-secondary"
    path = tmp_path / "private" / "settings.json"

    def new_service():
        return DesktopStudioService(workspace, tmp_path / "runs", settings_path=path)

    def inspect(result, count):
        settings = json.dumps(result)
        for secret in (KEY, OTHER_KEY, TOKEN, saved_key, saved_secondary):
            assert secret not in settings
        llm = result["llm"]
        assert llm["api_key_configured"] is bool(count)
        assert llm["api_key_count"] == count
        assert llm["api_key_hint"].startswith("...")
        assert "api_key" not in llm and "api_keys" not in llm

    with running(new_service(), token=TOKEN) as port:
        code, defaults = api(port, SETTINGS)
        assert code == 200
        inspect(defaults, 2)
        assert set(defaults) == {
            "llm", "harness", "context", "sandbox", "model_presets", "provider_presets", "has_saved_overrides",
        }
        assert set(defaults["llm"]) == {
            "base_url", "model", "temperature", "max_tokens", "timeout_seconds", "thinking",
            "api_key_configured", "api_key_hint", "api_key_count", "input_cost_per_1m_cny",
            "cached_input_cost_per_1m_cny", "output_cost_per_1m_cny", "usd_to_cny",
        }
        assert set(defaults["harness"]) == {
            "max_steps", "max_cost_usd", "max_consecutive_duplicates", "recover_tool_loops",
            "daily_max_cost_usd", "monthly_max_cost_usd", "require_command_approval",
        }
        assert set(defaults["context"]) == {
            "keep_recent_observations", "mask_threshold_chars", "compaction_trigger_tokens",
            "repo_map_max_tokens", "auto_compact",
        }
        assert set(defaults["sandbox"]) == {
            "backend", "docker_image", "memory_limit", "cpu_cores", "pids_limit",
            "cmd_timeout_seconds", "max_output_chars", "pipefail", "docker_context",
        }
        assert defaults["llm"]["model"] == "synthetic-model"
        assert defaults["llm"]["thinking"] == "disabled"
        assert defaults["harness"]["max_steps"] == 17
        assert defaults["context"]["mask_threshold_chars"] == 1000
        assert defaults["sandbox"]["docker_image"] == "synthetic:default"
        assert defaults["model_presets"] == [
            "deepseek-flash", "deepseek-chat", "glm-5.3-flash", "qwen3.8-reasoner",
            "gpt-5.2-codex", "claude-sonnet-4-6",
        ]
        assert not defaults["has_saved_overrides"] and not path.exists()

        code, rejected = api(port, SETTINGS, "POST", {
            "llm": {"model": f"saved-{saved_key}", "api_key": saved_key},
        })
        assert code == 400 and saved_key not in json.dumps(rejected)
        assert not path.exists()
        code, updated = api(port, SETTINGS, "POST", {
            "llm": {
                "model": "saved-model", "api_key": saved_key,
                "api_keys": f"{saved_key}, {saved_secondary}\n{saved_secondary}",
                "base_url": f"http://127.0.0.1:1/v1?key={saved_secondary}",
                "input_cost_per_1m_cny": 4.5, "usd_to_cny": 9,
            },
            "harness": {"max_steps": 28, "recover_tool_loops": True},
            "context": {"auto_compact": True},
            "sandbox": {"backend": "docker", "docker_context": "synthetic-context"},
        })
        assert code == 200 and updated["has_saved_overrides"]
        inspect(updated, 2)
        assert updated["llm"]["model"] == "saved-model"
        assert updated["llm"]["input_cost_per_1m_cny"] == 4.5
        assert updated["llm"]["usd_to_cny"] == 9
        assert updated["harness"]["max_steps"] == 28
        assert updated["context"]["auto_compact"] is True
        assert updated["sandbox"]["backend"] == "docker"
        assert updated["sandbox"]["docker_context"] == "synthetic-context"
        assert api(port, "/api/studio/status")[1]["model"] == "saved-model"
        assert updated == api(port, SETTINGS)[1]
        assert path.stat().st_mode & 0o777 == 0o600

        with path.open() as old:
            code, after = api(port, SETTINGS, "POST", {
                "llm": {"model": "reloaded-model", "api_key": "", "api_keys": [saved_secondary]},
            })
            assert code == 200
            assert json.load(old)["llm"]["model"] == "saved-model"
        assert {entry.name for entry in path.parent.iterdir()} - set(desktop_service.HISTORY_FILES) == {path.name}
        assert json.loads(path.read_text())["llm"]["api_key"] == saved_key
        assert after == new_service().get_settings()

        code, cleared = api(port, SETTINGS, "POST", {"llm": {"clear_api_key": True}})
        assert code == 200
        assert cleared["llm"]["api_key_hint"] == defaults["llm"]["api_key_hint"]
        persisted = json.loads(path.read_text())
        assert "api_key" not in persisted["llm"] and persisted["llm"]["api_keys"] == [saved_secondary]
        code, cleared = api(port, SETTINGS, "POST", {"llm": {"clear_api_keys": True}})
        assert code == 200 and cleared["llm"]["api_key_count"] == 2
        assert "api_keys" not in json.loads(path.read_text())["llm"]

        assert api(port, SETTINGS, "POST", {"reset": True}) == (200, defaults)
        assert json.loads(path.read_text()) == {}
        assert new_service().get_settings() == defaults
        assert path.stat().st_mode & 0o777 == 0o600
        assert dot_env.read_text() == dotenv_text


def test_failed_atomic_write_preserves_effective_settings(workspace, tmp_path, monkeypatch):
    path = tmp_path / "private" / "settings.json"
    studio = DesktopStudioService(workspace, settings_path=path)

    def fail_replace(source, destination):
        assert Path(source).stat().st_mode & 0o777 == 0o600
        assert destination == path
        raise OSError("synthetic write failure")

    with running(studio, token=TOKEN) as port:
        code, original = api(port, SETTINGS, "POST", {"llm": {"model": "original"}})
        assert code == 200
        monkeypatch.setattr(desktop_service.os, "replace", fail_replace)
        assert api(port, SETTINGS, "POST", {"llm": {"model": "discarded"}})[0] == 500
        assert api(port, SETTINGS) == (200, original)
        assert json.loads(path.read_text()) == {"llm": {"model": "original"}}
        assert {entry.name for entry in path.parent.iterdir()} - set(desktop_service.HISTORY_FILES) == {path.name}


def test_settings_path_protects_existing_files(workspace, tmp_path, monkeypatch):
    tracked = workspace / "number.py"
    original = tracked.read_bytes()
    dot_env = workspace / ".env"
    dot_env.write_text(f"LLM_API_KEY={KEY}\n")
    symlink = tmp_path / "linked.json"
    symlink.symlink_to(dot_env)
    public = tmp_path / "public.json"
    public.write_text("{}")
    public.chmod(0o644)
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "alternate-index"))
    for path in (tracked, dot_env, symlink, public, workspace / ".git" / "config"):
        with pytest.raises(ValueError):
            DesktopStudioService(workspace, settings_path=path)
    assert tracked.read_bytes() == original
    assert dot_env.read_text() == f"LLM_API_KEY={KEY}\n"


@pytest.mark.parametrize("payload", [
    {"unknown": KEY}, {"reset": 1}, {"llm": None}, {"llm": {"api_key_count": 1}},
    {"llm": {"base_url": "file:///tmp/synthetic"}},
    {"llm": {"base_url": f"https://{KEY}@localhost/v1"}},
    {"llm": {"base_url": "https://localhost:99999/v1"}},
    {"llm": {"base_url": "https://localhost:/v1"}},
    {"llm": {"base_url": "https://[::1]garbage/v1"}},
    {"llm": {"base_url": "https://localhost/bad path"}},
    {"llm": {"base_url": "https://localhost/v1#fragment"}},
    {"llm": {"model": ""}}, {"llm": {"model": 1}}, {"llm": {"model": "\ud800"}},
    {"llm": {"temperature": True}}, {"llm": {"temperature": -0.1}}, {"llm": {"temperature": 2.1}},
    {"llm": {"max_tokens": 63}}, {"llm": {"max_tokens": 200_001}},
    {"llm": {"max_tokens": 100.0}}, {"llm": {"timeout_seconds": 4}}, {"llm": {"timeout_seconds": 601}},
    {"llm": {"thinking": "surprise"}}, {"llm": {"api_keys": [KEY, 7]}},
    {"llm": {"api_key": None}}, {"llm": {"api_key": "synthetic key"}},
    {"llm": {"clear_api_key": 1}}, {"llm": {"clear_api_keys": "true"}},
    {"llm": {"usd_to_cny": 0}}, {"llm": {"input_cost_per_1m_cny": -1}},
    {"llm": {"usd_to_cny": 1e-300, "output_cost_per_1m_cny": 1e300}},
    {"harness": {"max_steps": 101}}, {"harness": {"max_steps": 0}},
    {"harness": {"max_cost_usd": 0}}, {"harness": {"max_cost_usd": True}},
    {"harness": {"max_consecutive_duplicates": -1}}, {"harness": {"recover_tool_loops": "true"}},
    {"context": {"keep_recent_observations": -1}}, {"context": {"mask_threshold_chars": -1}},
    {"context": {"compaction_trigger_tokens": 999}}, {"context": {"repo_map_max_tokens": 99}},
    {"context": {"repo_map_max_tokens": 20_001}}, {"context": {"auto_compact": 1}},
    {"sandbox": {"backend": "surprise"}}, {"sandbox": {"docker_image": ""}},
    {"sandbox": {"memory_limit": 2}}, {"sandbox": {"cpu_cores": 0}}, {"sandbox": {"pids_limit": 0}},
    {"sandbox": {"cmd_timeout_seconds": 0}}, {"sandbox": {"max_output_chars": -1}},
    {"sandbox": {"pipefail": "yes"}}, {"sandbox": {"docker_context": "bad\0context"}},
])
def test_settings_reject_invalid_fields(studio, payload):
    with pytest.raises(ValueError) as error:
        studio.update_settings(payload)
    assert KEY not in str(error.value)
    assert not studio.get_settings()["has_saved_overrides"]


def test_settings_http_validation_and_limits(studio):
    with running(studio, token=TOKEN) as port:
        initial = api(port, SETTINGS)
        payload = {"llm": {"api_key": KEY}, "harness": {"max_steps": True}}
        for route, body in ((SETTINGS, payload), (PROBE, {"timeout_seconds": 1, "api_key": KEY})):
            code, response = api(port, route, "POST", body)
            assert code == 400 and KEY not in json.dumps(response)
        for route in (SETTINGS, PROBE):
            for nonfinite in ("NaN", "Infinity", "-Infinity"):
                body = ('{"timeout_seconds": ' + nonfinite + '}').encode()
                headers = f"X-Harness-Token: {TOKEN}\r\nContent-Length: {len(body)}\r\n".encode()
                assert raw_post(port, headers, body, path=route) == 400
            headers = f"X-Harness-Token: {TOKEN}\r\nContent-Length: {256 * 1024 + 1}\r\n".encode()
            assert raw_post(port, headers, path=route) == 413
        assert api(port, SETTINGS) == initial


@contextmanager
def gateway(handle):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            code, headers, body = handle(self.path, self.headers.get("Authorization"))
            self.send_response(code)
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def test_connection_probe_http_success_auth_and_redirect(studio):
    hits = []
    redirected = []

    def handle(path, authorization):
        hits.append((path, authorization))
        if path.startswith("/redirect/"):
            return 302, {"Location": redirect_origin + "/target"}, b""
        if path.startswith("/large/"):
            return 200, {}, b" " * (65_537)
        if path.startswith("/quota/"):
            return 429, {}, f'{{"code":"insufficient_quota","message":"{KEY}"}}'.encode()
        if path.startswith("/html/"):
            return 400, {}, b"<html>synthetic private response insufficient quota</html>"
        if path.startswith("/json/"):
            return 400, {}, json.dumps({"error": {
                "message": f"synthetic error for {KEY}", "code": "fixture",
            }}).encode()
        if authorization != f"Bearer {KEY}":
            return 401, {}, f"synthetic error {OTHER_KEY}".encode()
        body = b'{"data": [{"id": "configured-model"}]}'
        return 200, {"Content-Length": str(len(body)), "Connection": "close"}, body

    def target(path, authorization):
        redirected.append((path, authorization))
        return 200, {}, b""

    with gateway(target) as redirect_origin, gateway(handle) as origin, running(studio, token=TOKEN) as port:
        config = {"llm": {"base_url": f"{origin}/v1/", "model": "configured-model", "api_key": KEY}}
        assert api(port, SETTINGS, "POST", config)[0] == 200
        code, result = api(port, PROBE, "POST", {})
        assert code == 200
        assert result == {
            "ok": True, "status_code": 200, "latency_ms": result["latency_ms"],
            "model": "configured-model", "model_found": True, "detail": "HTTP 200",
        }
        assert type(result["latency_ms"]) is int and result["latency_ms"] >= 0
        assert hits == [("/v1/models", f"Bearer {KEY}")]

        assert api(port, PROBE, "POST", {"model": "missing"})[1]["model_found"] is False
        _, auth_error = api(port, PROBE, "POST", {"api_key": OTHER_KEY})
        assert not auth_error["ok"] and auth_error["status_code"] == 401
        assert auth_error["error_code"] == "provider_auth_failed"
        assert auth_error["model_found"] is None and OTHER_KEY not in json.dumps(auth_error)
        assert hits[-1] == ("/v1/models", f"Bearer {OTHER_KEY}")

        _, quota = api(port, PROBE, "POST", {"base_url": f"{origin}/quota"})
        assert not quota["ok"] and quota["status_code"] == 429
        assert quota["error_code"] == "provider_quota_exceeded" and KEY not in json.dumps(quota)
        _, html = api(port, PROBE, "POST", {"base_url": f"{origin}/html"})
        assert html["detail"] == "HTTP 400" and html["error_code"] is None
        _, error = api(port, PROBE, "POST", {"base_url": f"{origin}/json"})
        assert error["detail"] == "HTTP 400: synthetic error for [redacted]"
        _, result = api(port, PROBE, "POST", {"base_url": f"{origin}/redirect"})
        assert not result["ok"] and result["status_code"] == 302
        assert hits[-1] == ("/redirect/models", f"Bearer {KEY}")
        assert redirected == []
        _, result = api(port, PROBE, "POST", {"base_url": f"{origin}/large"})
        assert result["ok"] and result["model_found"] is None
        assert api(port, SETTINGS)[1]["llm"]["base_url"] == f"{origin}/v1/"


@pytest.mark.parametrize("host", ["169.254.0.1", "[fe80::1]", "0.0.0.0", "[::]", "[::ffff:169.254.0.1]"])
def test_connection_probe_rejects_link_local_and_unspecified(workspace, host):
    def unexpected_probe(*_args):
        pytest.fail("Probe attempted to contact a blocked synthetic address")

    with running(DesktopStudioService(workspace, probe_fn=unexpected_probe), token=TOKEN) as port:
        code, result = api(port, PROBE, "POST", {"base_url": f"http://{host}/v1", "api_key": KEY})
        assert code == 400 and "link-local or unspecified" in result["error"]


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]"])
def test_connection_probe_preserves_loopback_without_credentials(workspace, host):
    def probe(url, key, _timeout):
        assert url == f"http://{host}/v1/models" and key == ""
        return 200, b'{"data": [{"id": "synthetic-model"}]}'

    service = DesktopStudioService(workspace, probe_fn=probe)
    assert service.test_llm_connection({"base_url": f"http://{host}/v1"})["model_found"] is True


def test_connection_probe_does_not_echo_a_malformed_http_response(workspace):
    def probe(*_args):
        raise BadStatusLine("<html>synthetic private response</html>")

    result = DesktopStudioService(workspace, probe_fn=probe).test_llm_connection()
    assert result["detail"] == "Invalid HTTP response" and result["ok"] is False


def test_connection_probe_rejects_an_alias_resolving_to_link_local(studio, monkeypatch):
    def resolve(host, port, *, type):
        assert (host, port, type) == ("synthetic-metadata.invalid", 80, socket.SOCK_STREAM)
        return [(socket.AF_INET, type, 0, "", ("169.254.0.1", port))]

    def unexpected_connection(*_args):
        pytest.fail("Probe attempted a socket connection to a blocked synthetic DNS answer")

    monkeypatch.setattr(desktop_service.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(desktop_service.socket, "socket", unexpected_connection)
    result = studio.test_llm_connection({"base_url": "http://synthetic-metadata.invalid", "api_key": KEY})
    assert result["status_code"] is None and "link-local or unspecified" in result["detail"]


def test_connection_probe_timeout_and_redacted_exception(workspace, monkeypatch):
    calls = []
    candidate_key = "synthetic+candidate/key"
    monkeypatch.setenv("LLM_API_KEY", KEY)

    def probe(url, key, timeout):
        calls.append((url, key, timeout))
        if len(calls) == 1:
            raise TimeoutError(key)
        raise RuntimeError(f"{key} {quote(key, safe='')} {KEY} {TOKEN}")

    service = DesktopStudioService(workspace, probe_fn=probe)
    with running(service, token=TOKEN) as port:
        code, result = api(port, PROBE, "POST", {"timeout_seconds": 600})
        assert code == 200 and result["detail"] == "Connection timed out"
        assert result["status_code"] is None and not result["ok"]
        assert result["error_code"] == "provider_timeout"
        assert calls[0] == ("http://127.0.0.1:1/v1/models", KEY, 15)
        code, result = api(port, PROBE, "POST", {
            "api_key": candidate_key, "model": f"model-{candidate_key}", "timeout_seconds": 5,
        })
        assert calls[1] == ("http://127.0.0.1:1/v1/models", candidate_key, 5)
        assert code == 200 and result["status_code"] is None and not result["ok"]
        assert result["detail"] == "[redacted] [redacted] [redacted] [redacted]"
        assert result["model"] == "model-[redacted]"


def test_connection_probe_has_an_overall_deadline(workspace, monkeypatch):
    entered = Event()
    release = Event()
    monkeypatch.setattr(desktop_service, "_PROBE_TIMEOUT", .1)

    def probe(_url, _key, _timeout):
        entered.set()
        release.wait(2)
        return 200, b"{}"

    service = DesktopStudioService(workspace, probe_fn=probe)
    try:
        with running(service, token=TOKEN) as port:
            code, result = api(port, PROBE, "POST", {})
            assert entered.is_set()
            assert code == 200 and result["detail"] == "Connection timed out"
            assert result["status_code"] is None and not result["ok"]
    finally:
        release.set()


def test_connection_probe_returns_conflict_when_slots_are_full(studio):
    with running(studio, token=TOKEN) as port, ExitStack() as occupied:
        for _ in range(4):
            assert studio._probe_slots.acquire(blocking=False)
            occupied.callback(studio._probe_slots.release)
        assert api(port, PROBE, "POST", {}) == (409, {"error": "Connection probes are busy"})


def test_solve_uses_saved_settings_and_one_time_model_override(workspace, tmp_path):
    path = tmp_path / "settings.json"
    DesktopStudioService(workspace, settings_path=path).update_settings({
        "llm": {"model": "saved-model", "thinking": "enabled", "max_tokens": 1234},
        "harness": {"max_steps": 12, "max_cost_usd": .4, "recover_tool_loops": True},
        "context": {"auto_compact": True},
        "sandbox": {"cmd_timeout_seconds": 8},
    })
    seen = []

    def factory(config):
        seen.append(config)
        return MockLLMClient([LLMResponse(content="Synthetic completion")])

    service = DesktopStudioService(workspace, settings_path=path, llm_factory=factory)
    with running(service, token=TOKEN) as port:
        for payload, model in (
            ({"model": "one-time-model", "thinking": "", "with_compaction": False,
              "with_loop_recovery": False}, "one-time-model"),
            ({}, "saved-model"),
        ):
            code, job = api(port, START, "POST", {"task": "synthetic task", **payload})
            assert code == 202 and job["model"] == model
            with connection(port) as client:
                client.request("GET", f"{JOB_PATH}/{job['job_id']}/events", headers={"X-Harness-Token": TOKEN})
                response = client.getresponse()
                assert response.status == 200
                response.read()
            assert api(port, f"{JOB_PATH}/{job['job_id']}")[1]["model"] == model
            cfg = seen[-1]
            assert cfg.llm.model == model and cfg.llm.max_tokens == 1234
            assert cfg.llm.thinking == payload.get("thinking", "enabled")
            assert cfg.max_steps == 12 and cfg.max_cost_usd == .4
            assert cfg.context.auto_compact is payload.get("with_compaction", True)
            assert cfg.recover_tool_loops is payload.get("with_loop_recovery", True)
            assert cfg.sandbox.cmd_timeout_seconds == 8
        assert api(port, SETTINGS)[1]["llm"]["model"] == "saved-model"
        assert api(port, START, "POST", {"task": "bad model", "model": 1})[0] == 400


def test_pool_uses_saved_docker_context_without_changing_environment(studio, monkeypatch):
    envs = []

    def docker(command, *, env, **_kwargs):
        envs.append(env)
        return subprocess.CompletedProcess(command, 0, "28.0.0" if command[1] == "info" else "", "")

    monkeypatch.setenv("DOCKER_CONTEXT", "ambient-context")
    monkeypatch.setattr(desktop_service.subprocess, "run", docker)
    studio.update_settings({"sandbox": {"docker_context": "saved-context"}})
    assert studio.pool_status()["docker_reachable"]
    assert not studio.pool_gc()["errors"]
    assert [env["DOCKER_CONTEXT"] for env in envs] == ["saved-context"] * 3
    assert os.getenv("DOCKER_CONTEXT") == "ambient-context"

    studio.update_settings({"reset": True})
    assert studio.pool_status()["docker_reachable"]
    assert envs[-1]["DOCKER_CONTEXT"] == "ambient-context"


def test_key_rotation_refreshes_active_solve_redaction(workspace):
    started = Barrier(3)
    release = Event()

    def factory(_config):
        started.wait(timeout=5)
        assert release.wait(5)
        raise RuntimeError(f"synthetic failure {KEY} {OTHER_KEY}")

    studio = DesktopStudioService(workspace, llm_factory=factory)
    studio.update_settings({"llm": {"api_key": KEY}})
    try:
        job_ids = [studio.start_solve(f"synthetic task {index}")["job_id"] for index in range(2)]
        started.wait(timeout=5)
        studio.update_settings({"llm": {"api_key": OTHER_KEY}})
    finally:
        release.set()
        studio.shutdown()
    for job_id in job_ids:
        assert studio.get_job(job_id)["errors"] == ["synthetic failure [redacted] [redacted]"]


@pytest.mark.parametrize(("method", "route"), [
    ("GET", FILES + "/list"),
    ("GET", FILES + "/read?path=number.py"),
    ("POST", FILES + "/write"),
    ("POST", FILES + "/mkdir"),
    ("POST", FILES + "/rename"),
    ("POST", FILES + "/delete"),
    ("GET", TERMINAL + "/status"),
    ("POST", TERMINAL + "/exec"),
    ("POST", TERMINAL + "/cancel"),
    ("POST", START),
    ("POST", "/api/studio/mcp/discover"),
    ("POST", "/api/studio/pool/gc"),
])
@pytest.mark.parametrize("configured", [True, False])
def test_workbench_requires_token_and_loopback_host(studio, method, route, configured):
    with running(studio, token=TOKEN if configured else None) as port:
        assert request(port, route, method, {})[0] == 401
        assert request(port, route, method, {}, token="synthetic-wrong")[0] == 401
        assert request(port, route, method, {}, token=TOKEN,
                       headers={"Host": "example.invalid"})[0] == 403
        if not configured:
            assert request(port, route, method, {}, token=TOKEN)[0] == 401


def test_restricted_onboarding_can_save_provider_and_budgets(workspace, tmp_path, monkeypatch):
    settings_path = tmp_path / "synthetic-settings.json"
    trusted = DesktopStudioService(workspace, settings_path=settings_path)
    trusted.update_settings({"sandbox": {"docker_context": "synthetic-trusted-context"}})
    trusted.shutdown()
    service = DesktopStudioService(workspace, settings_path=settings_path, restricted=True)
    calls = []

    def docker(command, **_kwargs):
        calls.append(command)
        assert command[1] == "ps"
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(desktop_service, "ZombieReaper", lambda **_kw: ZombieReaper(runner=docker))
    with running(service, token=TOKEN) as port:
        code, snapshot = api(port, SETTINGS, "POST", {
            "llm": {"model": "synthetic-onboarding-model"},
            "harness": {"daily_max_cost_usd": 1, "require_command_approval": True},
        })
        assert code == 200 and snapshot["llm"]["model"] == "synthetic-onboarding-model"
        assert snapshot["harness"]["daily_max_cost_usd"] == 1
        for change in ({"sandbox": {"docker_context": "synthetic-context"}}, {"reset": True}):
            assert api(port, SETTINGS, "POST", change) == (403, {"error": RESTRICTED_ERROR})
        assert api(port, SETTINGS)[1]["sandbox"]["docker_context"] == "synthetic-trusted-context"
        route = "/api/studio/pool/gc"
        assert api(port, route, "POST", {"dry_run": False}) == (403, {"error": RESTRICTED_ERROR})
        assert not calls
        assert api(port, route, "POST", {"dry_run": True})[1]["dry_run"] and len(calls) == 1
    service.shutdown()


def test_solve_rejects_another_workspace_before_git_or_provider_io(studio, tmp_path, monkeypatch):
    other = tmp_path / "synthetic-untrusted"
    other.mkdir()

    def unexpected_git(*_args):
        pytest.fail("Solve inspected Git in a different workspace")

    monkeypatch.setattr(desktop_service, "_git_root", unexpected_git)
    with running(studio, token=TOKEN) as port:
        assert api(port, START, "POST", {"task": "synthetic task", "repo": str(other)}) == (
            400, {"error": "Solve repo must match the open workspace"},
        )


def test_workspace_file_routes(studio, workspace, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", KEY)
    (workspace / "z-dir").mkdir()
    (workspace / "a-dir").mkdir()
    (workspace / "z-dir" / "Project..txt").write_text(f"credential={KEY}\n")
    for folder in ("node_modules", "__pycache__", ".venv"):
        (workspace / folder).mkdir()
        (workspace / folder / "Project.txt").touch()
    (workspace / ".git" / "Project.txt").touch()
    (workspace / "alias").symlink_to(workspace / "z-dir", target_is_directory=True)

    with running(studio, token=TOKEN) as port:
        code, listing = api(port, FILES + "/list")
        assert code == 200
        assert listing["path"] == ""
        assert listing["parent"] is None
        assert [entry["name"] for entry in listing["entries"]] == [
            ".venv", "__pycache__", "a-dir", "node_modules", "z-dir", "number.py",
        ]
        code, listing = api(port, FILES + "/list?path=z-dir")
        assert code == 200
        assert listing["path"] == "z-dir"
        assert listing["parent"] == ""
        assert listing["entries"] == [{
            "name": "Project..txt", "path": "z-dir/Project..txt", "kind": "file",
            "size": len(f"credential={KEY}\n"), "mtime": pytest.approx(
                (workspace / "z-dir/Project..txt").stat().st_mtime,
            ),
        }]
        for query in ("pRoJeCt", ".."):
            code, listing = api(port, FILES + "/list?" + urlencode({"query": query}))
            assert code == 200
            assert [entry["path"] for entry in listing["entries"]] == ["z-dir/Project..txt"]

        path = "z-dir/Project..txt"
        code, result = api(port, FILES + "/read?" + urlencode({"path": path}))
        assert code == 200
        assert result == {
            "path": path, "name": "Project..txt", "size": len(f"credential={KEY}\n"),
            "mtime": pytest.approx((workspace / path).stat().st_mtime),
            "is_binary": False, "truncated": False, "content": "credential=[redacted]\n",
        }
        assert api(port, FILES + "/read")[0] == 400
        assert api(port, FILES + "/list?path=&path=z-dir")[0] == 400
        assert api(port, FILES + "/mkdir", "POST", {"path": "new/dir"}) == (
            200, {"path": "new/dir"},
        )
        assert api(port, FILES + "/write", "POST",
                   {"path": "new/deeper/item.txt", "content": "hello"})[1]["size"] == 5
        original = workspace / "new/deeper/item.txt"
        assert original.read_text() == "hello"
        assert api(port, FILES + "/rename", "POST",
                   {"path": "new/deeper/item.txt", "new_path": "new/dir/moved.txt"}) == (
            200, {"path": "new/dir/moved.txt"},
        )
        assert not original.exists()
        assert (workspace / "new/dir/moved.txt").read_text() == "hello"
        assert api(port, FILES + "/delete", "POST", {"path": "new"}) == (200, {"deleted": "new"})
        assert not (workspace / "new").exists()


def test_workspace_dotenv_paths_are_hidden_and_reserved(studio, workspace):
    with running(studio, token=TOKEN) as port:
        for path in (".env", ".env.local", ".envrc", ".env-backup", "nested/.ENV", "nested/.Env.TEST/child"):
            assert api(port, FILES + "/mkdir", "POST", {"path": path})[0] == 400
        assert not (workspace / ".env").exists() and not (workspace / "nested").exists()

        (workspace / ".env").touch()
        (workspace / ".env.local").mkdir()
        (workspace / ".env.local" / "fixture.txt").touch()
        (workspace / "nested").mkdir()
        (workspace / "nested" / ".ENV.TEST").touch()
        (workspace / "nested" / "public.env.txt").touch()
        for path in (".envrc", ".env-backup"):
            (workspace / path).write_text("synthetic protected content")
            assert api(port, FILES + "/read?" + urlencode({"path": path}))[0] == 400
            assert api(port, FILES + "/list?" + urlencode({"path": path}))[0] == 400
            for action, body in (
                ("write", {"path": path, "content": "changed"}),
                ("mkdir", {"path": path}),
                ("rename", {"path": path, "new_path": "renamed"}),
                ("rename", {"path": "number.py", "new_path": path}),
                ("delete", {"path": path}),
            ):
                assert api(port, FILES + "/" + action, "POST", body)[0] == 400
            assert (workspace / path).read_text() == "synthetic protected content"
        for query, expected in (
            ({}, ["nested", "number.py"]),
            ({"path": "nested"}, ["nested/public.env.txt"]),
            ({"query": "env"}, ["nested/public.env.txt"]),
            ({"query": "fixture"}, []),
        ):
            code, listing = api(port, FILES + "/list?" + urlencode(query))
            assert code == 200
            assert [entry["path"] for entry in listing["entries"]] == expected
        assert api(port, FILES + "/list?path=.env.local")[0] == 400


def test_workspace_search_cap_and_path_redaction(studio, workspace, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", KEY)
    (workspace / f"{KEY}.txt").touch()
    assert studio.list_files(query=KEY)["entries"][0]["path"] == "[redacted].txt"
    for index in range(210):
        (workspace / f"match-{index:03}.txt").touch()
    assert len(studio.list_files(query="MATCH")["entries"]) == 200


@pytest.mark.parametrize("raw", [b"text\0tail", b"text\xfftail"])
def test_workspace_read_binary(studio, workspace, raw):
    (workspace / "binary").write_bytes(raw)
    result = studio.read_file("binary")
    assert result["is_binary"] is True
    assert result["content"] == ""
    assert result["truncated"] is False
    assert result["size"] == len(raw)


def test_workspace_write_limits_and_atomic_failure(studio, workspace, monkeypatch):
    size = 512 * 1024
    path = workspace / "limit"
    assert studio.write_file("limit", "é" * (size // 2))["size"] == size
    assert studio.read_file("limit")["size"] == size
    with pytest.raises(ValueError, match="512 KiB"):
        studio.write_file("limit", "a" * (size + 1))
    path.write_bytes(b"a" * (size + 1))
    with pytest.raises(ValueError, match="512 KiB"):
        studio.read_file("limit")
    path.write_text("original")
    original_inode = path.stat().st_ino

    def fail_replace(*args, **kwargs):
        raise OSError("synthetic replacement failure")

    with monkeypatch.context() as patch:
        patch.setattr(desktop_service.os, "replace", fail_replace)
        with pytest.raises(ValueError, match="workspace path"):
            studio.write_file("limit", "edited")
    assert path.read_text() == "original"
    assert path.stat().st_ino == original_inode
    assert list(workspace.glob(".harness-write-*")) == []
    studio.write_file("limit", "edited")
    assert path.read_text() == "edited"
    assert path.stat().st_ino != original_inode


def test_workspace_path_guards(studio, workspace, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "synthetic.txt"
    sentinel.write_text("fixture")
    (workspace / ".env").write_text("SYNTHETIC_VALUE=fixture")
    (workspace / ".env.local").write_text("SYNTHETIC_VALUE=fixture")
    (workspace / "link").symlink_to(outside, target_is_directory=True)
    (workspace / "linked-file").symlink_to(sentinel)
    (workspace / "linked-dotenv").symlink_to(workspace / ".env")
    (workspace / "hardlink").hardlink_to(sentinel)

    for path in ("../outside/synthetic.txt", str(sentinel), "link/synthetic.txt", "linked-file",
                 "linked-dotenv", ".git/config", ".GIT/config", ".env", ".env.local"):
        with pytest.raises(ValueError):
            studio.read_file(path)
        with pytest.raises(ValueError):
            studio.write_file(path, "replacement")
        with pytest.raises(ValueError):
            studio.rename_path(path, "renamed")
        with pytest.raises(ValueError):
            studio.rename_path("number.py", path)
        with pytest.raises(ValueError):
            studio.delete_path(path)
    for path in ("..", ".git", "link", "link/child", str(outside)):
        with pytest.raises(ValueError):
            studio.list_files(path)
        with pytest.raises(ValueError):
            studio.create_directory(path)
    with pytest.raises(ValueError):
        studio.read_file("hardlink")
    assert not studio.list_files(query="synthetic")["entries"]
    assert sentinel.read_text() == "fixture"

    for root in ("", "."):
        with pytest.raises(ValueError):
            studio.rename_path(root, "moved")
        with pytest.raises(ValueError):
            studio.rename_path("number.py", root)
        with pytest.raises(ValueError):
            studio.delete_path(root)

    (workspace / "existing").write_text("keep")
    with pytest.raises(ValueError, match="already exists"):
        studio.rename_path("number.py", "existing")
    assert (workspace / "existing").read_text() == "keep"
    assert (workspace / "number.py").exists()

    protected = workspace / "protected"
    protected.mkdir()
    (protected / ".env.test").touch()
    (protected / "sibling").touch()
    with pytest.raises(ValueError, match="protected"):
        studio.delete_path("protected")
    with pytest.raises(ValueError, match="protected"):
        studio.rename_path("protected", "other")
    assert (protected / "sibling").exists()
    (workspace / "disposable").mkdir()
    (workspace / "disposable" / "link").symlink_to(outside, target_is_directory=True)
    assert studio.delete_path("disposable") == {"deleted": "disposable"}
    assert sentinel.read_text() == "fixture"


def test_workbench_http_body_limits(studio):
    limit = 512 * 1024
    with running(studio, token=TOKEN) as port:
        assert api(port, FILES + "/write", "POST",
                   {"path": "full.txt", "content": "x" * limit})[0] == 200
        assert api(port, FILES + "/write", "POST",
                   {"path": "too-large.txt", "content": "x" * (limit + 1)})[0] == 400
        token_header = f"X-Harness-Token: {TOKEN}\r\n".encode()
        for route, method_limit in ((FILES + "/write", 560), (TERMINAL + "/exec", 256),
                                    (FILES + "/mkdir", 256), (TERMINAL + "/cancel", 256)):
            length = f"Content-Length: {method_limit * 1024 + 1}\r\n\r\n".encode()
            assert raw_post(port, token_header + length, path=route) == 413
        assert request(port, TERMINAL + "/status", token=TOKEN,
                       headers={"Content-Length": str(256 * 1024 + 1)})[0] == 413


@pytest.fixture
def terminal_sandbox(studio):
    try:
        result = studio.exec_terminal("printf '%s' synthetic-ready")
    except ValueError as exc:
        if str(exc) == "Terminal workspace sandbox is unavailable":
            pytest.skip(str(exc))
        raise
    assert result["exit_code"] == 0 and result["output"] == "synthetic-ready"
    return studio


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_terminal_argv_requires_an_os_sandbox(tmp_path, monkeypatch, platform):
    monkeypatch.setattr(desktop_service.sys, "platform", platform)
    monkeypatch.setattr(desktop_service.Path, "is_file", lambda _path: False)
    monkeypatch.setattr(desktop_service.shutil, "which", lambda *_args, **_kwargs: None)
    with pytest.raises(ValueError, match="Terminal workspace sandbox is unavailable"):
        desktop_service._terminal_argv(tmp_path, tmp_path, "echo fixture")


def test_terminal_argv_linux_remounts_root_read_only_after_workspace_bind(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_service, "os", SimpleNamespace(name="posix", defpath=os.defpath))
    monkeypatch.setattr(desktop_service.sys, "platform", "linux")
    monkeypatch.setattr(desktop_service.shutil, "which", lambda _name, *, path: "/usr/bin/bwrap")
    repo = tmp_path / "workspace"

    argv = desktop_service._terminal_argv(repo, repo, "echo fixture")

    bind_index = argv.index("--bind")
    remount_index = argv.index("--remount-ro")
    assert argv[bind_index:bind_index + 3] == ["--bind", str(repo), str(repo)]
    assert argv[remount_index:remount_index + 2] == ["--remount-ro", "/"]
    assert bind_index + 3 <= remount_index
    assert remount_index + 2 <= argv.index("--")


def test_terminal_cwd_and_result(terminal_sandbox, workspace, tmp_path, monkeypatch):
    studio = terminal_sandbox
    monkeypatch.setenv("LLM_API_KEY", KEY)
    monkeypatch.setenv("GITHUB_TOKEN", GITHUB_TOKEN)
    (workspace / "sub folder").mkdir()
    (workspace / "sub folder" / "marker").write_text("sub")
    (workspace / "marker").write_text("root")
    (tmp_path / "outside").write_text("synthetic-private-file")
    (workspace / "escape").symlink_to(tmp_path, target_is_directory=True)

    with running(studio, token=TOKEN) as port:
        def execute(command, **kwargs):
            return api(port, TERMINAL + "/exec", "POST", {"command": command, **kwargs})

        assert api(port, TERMINAL + "/status") == (
            200, {"cwd": "", "running": False, "active_cmd_id": None},
        )
        code, result = execute(f"printf '%s' {GITHUB_TOKEN}; printf ' stderr' >&2; exit 17")
        assert code == 200
        assert result["output"] == "[redacted] stderr"
        assert GITHUB_TOKEN not in result["command"]
        assert result["cwd"] == ""
        assert result["exit_code"] == 17
        assert (result["timed_out"], result["cancelled"], result["truncated"]) == (False, False, False)
        assert result["cmd_id"] and result["duration_ms"] >= 0
        assert execute("cd 'sub folder'")[1]["cwd"] == "sub folder"
        assert execute("cat marker")[1]["output"] == "sub"
        assert execute("cat marker", cwd="")[1]["output"] == "root"
        assert api(port, TERMINAL + "/status")[1]["cwd"] == "sub folder"
        assert execute("cd ..")[1]["cwd"] == ""
        for command, options in (("cd ..", {}), ("cd escape", {}), ("cd /", {}),
                                 ("pwd", {"cwd": "escape"}), ("pwd", {"cwd": ".."})):
            assert execute(command, **options)[0] == 400
        for command in ("cat ../outside", "cat escape/outside", "printf bad > ../outside"):
            code, result = execute(command)
            assert code == 200 and result["exit_code"] != 0
            assert "synthetic-private-file" not in result["output"]
        assert (tmp_path / "outside").read_text() == "synthetic-private-file"
        assert execute("printf '%s' \"${LLM_API_KEY-unset}\"")[1]["output"] == "unset"
        assert api(port, TERMINAL + "/cancel", "POST", {}) == (
            200, {"cancelled": False, "active_cmd_id": None},
        )


@pytest.mark.parametrize("body", [
    {"command": ""}, {"command": " "}, {"command": None}, {"command": 7},
    {"command": "pwd", "cwd": []}, {"command": "pwd", "timeout_seconds": True},
    {"command": "pwd", "timeout_seconds": 1.0}, {"command": "pwd", "timeout_seconds": 0},
    {"command": "pwd", "timeout_seconds": 301},
])
def test_terminal_invalid_input(studio, body):
    with running(studio, token=TOKEN) as port:
        assert api(port, TERMINAL + "/exec", "POST", body)[0] == 400


def test_terminal_output_limit_and_timeout(terminal_sandbox, monkeypatch):
    studio = terminal_sandbox
    monkeypatch.setenv("LLM_API_KEY", KEY)
    result = studio.exec_terminal(f"head -c 131065 /dev/zero | tr '\\000' x; printf '%s' {KEY}")
    assert result["truncated"] is True
    assert len(result["output"].encode("utf-8")) <= 128 * 1024
    assert "synthet" not in result["output"]
    assert result["output"].startswith("x" * 131065)
    result = studio.exec_terminal("printf ready; sleep 30", timeout_seconds=1)
    assert result["output"] == "ready"
    assert result["timed_out"] is True
    assert result["cancelled"] is False
    assert result["exit_code"] != 0
    assert studio.terminal_status()["running"] is False
    assert studio.exec_terminal("printf next")["output"] == "next"


@pytest.mark.parametrize("stop", ["cancel", "shutdown"])
def test_terminal_cancellation_reaps_process_group(terminal_sandbox, workspace, stop):
    studio = terminal_sandbox
    marker = workspace / "terminal-pids"
    # Both the shell and its child ignore SIGTERM so cleanup must escalate.
    command = "trap '' TERM; sleep 30 & child=$!; printf '%s %s' \"$$\" \"$child\" > terminal-pids; wait"
    results = []
    with running(studio, token=TOKEN) as port:
        worker = Thread(target=lambda: results.append(
            api(port, TERMINAL + "/exec", "POST", {"command": command}),
        ))
        worker.start()
        try:
            for _ in range(200):
                if marker.exists() and len(marker.read_text().split()) == 2:
                    break
                Event().wait(.01)
            pids = list(map(int, marker.read_text().split()))
            assert len(pids) == 2
            code, status = api(port, TERMINAL + "/status")
            assert code == 200
            assert status["running"] and status["active_cmd_id"]
            assert api(port, TERMINAL + "/exec", "POST", {"command": "pwd"})[0] == 409
            if stop == "cancel":
                assert api(port, TERMINAL + "/cancel", "POST", {}) == (
                    200, {"cancelled": True, "active_cmd_id": status["active_cmd_id"]},
                )
            else:
                studio.shutdown()
            worker.join(timeout=5)
            assert not worker.is_alive()
            assert results and results[0][0] == 200
            assert results[0][1]["cancelled"] and not results[0][1]["timed_out"]
            assert results[0][1]["cmd_id"] == status["active_cmd_id"]
            assert api(port, TERMINAL + "/status")[1]["active_cmd_id"] is None
            if sys.platform == "darwin":
                # Linux's PID-namespace IDs are local to bubblewrap.
                for pid in pids:
                    for _ in range(200):
                        try:
                            os.kill(pid, 0)
                        except ProcessLookupError:
                            break
                        Event().wait(.01)
                    else:
                        pytest.fail("Terminal process remained after cancellation")
        finally:
            studio.cancel_terminal()
            worker.join(timeout=5)


@pytest.mark.parametrize(("command", "dangerous"), [
    ("git status --short", False), ("git diff", False), ("git log -1", False),
    ("cat number.py", False), ("ruff check src", False), ("rg synthetic src", False),
    ("grep 'value [0-9]' number.py", False), ("rg --pretty synthetic src", False),
    ("pytest -q", True), ("mypy src", True),
    ("cat .env", True), ("grep . .env", True), ("cat ./.EnV.local", True), ("cat .git/config", True),
    ("cat ~/.ssh/id_ed25519", True), ("cat /etc/passwd", True), ("cat synthetic/../number.py", True),
    ("cat C:/synthetic/number.py", True), (r"cat C:\synthetic\number.py", True),
    ("rg --pre=sh", True), ("rg --pre-glob=*.txt", True), ("rg --hostname-bin=synthetic", True),
    ("grep -f.env number.py", True), ("grep --dereference-recur synthetic .", True),
    ("git diff --ext-diff", True), ("git log --show-signature", True), ("git show HEAD:.env", True),
    ("git diff --relative=/synthetic", True), ("ruff check -vo synthetic.txt", True),
    ("rm -rf scratch", True), ("git push", True), ("git reset --hard", True), ("git clean -fd", True),
    ("npm install fixture", True), ("pip uninstall fixture", True), ("curl https://example.invalid", True),
    ("wget https://example.invalid", True), ("sudo true", True), ("chmod 700 fixture", True),
    ("echo no > ../outside", True), ("ls && touch fixture", True), ("cat $(echo file)", True),
    ("git diff --output=../outside", True), ("ruff check --fix .", True), ("cp file ../outside", True),
])
def test_command_approval_classification(command, dangerous):
    result, reason = desktop_service.classify_command_risk(command)
    assert result is dangerous
    assert bool(reason) is dangerous


@pytest.mark.parametrize(("command", "binary", "options"), [
    ("git diff --stat", "git", ["core.fsmonitor=false", "--no-ext-diff", "--no-textconv", "--stat"]),
    ("rg synthetic number.py", "rg", ["--no-config", "synthetic", "number.py"]),
])
def test_solve_auto_approved_tools_skip_external_helpers(workspace, monkeypatch, command, binary, options):
    calls = []
    popen = subprocess.Popen

    def run(argv, **kwargs):
        calls.append(argv)
        return popen([sys.executable, "-c", "print('synthetic output')"], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", run)
    runtime = desktop_service._SolveWorkspaceRuntime(
        workspace, desktop_service.SandboxConfig(), Lock(), None, approve=lambda *_args: None,
    )
    assert runtime.run_command(command).stdout.strip() == "synthetic output"
    assert calls[0][0] == binary and all(option in calls[0] for option in options)


def test_solve_mcp_tool_calls_require_single_use_approval(workspace, monkeypatch):
    name = "mcp__synthetic__write"
    executed = []
    build_registry = desktop_service.build_default_tool_registry

    def build(*args, **kwargs):
        registry = build_registry(*args, **kwargs)

        def invoke(value):
            executed.append(value)
            return Observation(name, "ok", "Synthetic tool executed")

        registry.register(ToolSpec(name, "Synthetic external tool", {"type": "object"}, invoke))
        return registry

    monkeypatch.setattr(desktop_service, "build_default_tool_registry", build)
    monkeypatch.setenv("LLM_API_KEY", KEY)
    replies = [
        LLMResponse(tool_calls=[ToolCallRequest("denied", name, {"value": KEY})]),
        LLMResponse(tool_calls=[ToolCallRequest("allowed", name, {"value": "synthetic-approved"})]),
        LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Synthetic complete"})]),
    ]
    service = DesktopStudioService(workspace, llm_factory=lambda _: MockLLMClient(replies), approval_timeout=5)
    service.update_settings({"harness": {"require_command_approval": True}})
    with running(service, token=TOKEN) as port:
        code, job = api(port, START, "POST", {"task": "Exercise synthetic MCP approval"})
        assert code == 202
        decisions = []
        with connection(port) as client:
            client.request("GET", f"{JOB_PATH}/{job['job_id']}/events", headers={"X-Harness-Token": TOKEN})
            stream = client.getresponse()
            while (packet := sse_packet(stream)) is not None:
                if packet[0] == "event: done":
                    assert sse_data(packet)["status"] == "finished"
                    break
                if not packet[0].startswith("id: "):
                    continue
                event = sse_data(packet)
                if event["event_type"] == "approval_required":
                    detail = event["payload"]
                    assert detail["command"].startswith(name) and KEY not in detail["command"]
                    assert "External MCP tool" in detail["reason"] and executed == []
                    decision = "allow_once" if decisions else "deny"
                    assert api(port, f"{APPROVALS}/{detail['id']}/decision", "POST", {"decision": decision})[0] == 200
                    decisions.append(decision)
        assert decisions == ["deny", "allow_once"]
    assert executed == ["synthetic-approved"]
    service.shutdown()


def test_solve_approvals_are_scoped_single_use_and_visible_on_sse(workspace, tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", KEY)
    replies = [
        LLMResponse(tool_calls=[ToolCallRequest("allow", "run_command", {
            "command": f"printf '%s' {KEY} > allowed.txt",
        })]),
        LLMResponse(tool_calls=[ToolCallRequest("deny", "run_command", {"command": "touch denied.txt"})]),
        LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Completed"})]),
    ]
    service = DesktopStudioService(workspace, llm_factory=lambda _: MockLLMClient(replies))
    peer = DesktopStudioService(workspace, tmp_path / "other-runs")
    service.update_settings({"harness": {"require_command_approval": True}})
    with running(service, token=TOKEN) as port, running(peer, token=OTHER_KEY) as other_port:
        assert api(port, APPROVALS, token=None)[0] == 401
        assert request(port, APPROVALS, token=TOKEN, headers={"Host": "example.invalid"})[0] == 403
        _, job = api(port, START, "POST", {"task": "Exercise command approval"})
        with connection(port) as client:
            client.request("GET", f"{JOB_PATH}/{job['job_id']}/events", headers={"X-Harness-Token": TOKEN})
            stream = client.getresponse()
            decisions, resolved = [], []
            while (packet := sse_packet(stream)) is not None:
                if packet[0] == "event: done":
                    assert sse_data(packet)["status"] == "finished"
                    break
                if not packet[0].startswith("id: "):
                    continue
                event = sse_data(packet)
                assert KEY not in json.dumps(event)
                if event["event_type"] == "approval_resolved":
                    resolved.append(event["payload"]["decision"])
                if event["event_type"] != "approval_required":
                    continue
                detail = event["payload"]
                route = f"{APPROVALS}/{detail['id']}/decision"
                assert detail["source"] == "solve" and detail["job_id"] == job["job_id"]
                assert api(port, APPROVALS) == (200, {"approvals": [detail]})
                assert api(other_port, route, "POST", {"decision": "allow_once"}, token=OTHER_KEY)[0] == 404
                marker = workspace / ("allowed.txt" if not decisions else "denied.txt")
                assert not marker.exists()
                decision = "deny" if decisions else "allow_once"
                assert api(port, route, "POST", {"decision": decision})[0] == 200
                assert api(port, route, "POST", {"decision": "allow_once"})[0] in (404, 409)
                decisions.append(decision)
            assert decisions == resolved == ["allow_once", "deny"]
        assert (workspace / "allowed.txt").exists()
        assert not (workspace / "denied.txt").exists()
        log = tmp_path / "trajectories" / "desktop" / f"{job['job_id']}.jsonl"
        assert KEY not in log.read_text()


@pytest.mark.parametrize("resolution", ["expiry", "cancel", "disconnect", "shutdown"])
def test_pending_terminal_approvals_fail_closed(workspace, resolution):
    service = DesktopStudioService(workspace, approval_timeout=.8 if resolution == "expiry" else 5)
    service.update_settings({"harness": {"require_command_approval": True}})
    marker = workspace / "terminal-marker"
    with running(service, token=TOKEN) as port, connection(port) as client:
        client.request("POST", TERMINAL + "/exec", json.dumps({"command": "touch terminal-marker"}),
                       {"X-Harness-Token": TOKEN})
        with service._changed:
            assert service._changed.wait_for(lambda: bool(service._approvals), timeout=3)
        _, listing = api(port, APPROVALS)
        assert listing["approvals"][0]["source"] == "terminal"
        if resolution == "cancel":
            assert api(port, TERMINAL + "/cancel", "POST", {})[1]["cancelled"]
        elif resolution == "disconnect":
            client.close()
        elif resolution == "shutdown":
            service.shutdown()
        if resolution != "disconnect":
            result = client.getresponse()
            assert result.status == 403
            assert "Command approval" in json.loads(result.read())["error"]
        with service._changed:
            assert service._changed.wait_for(lambda: service._terminal_run is None, timeout=3)
        assert api(port, APPROVALS) == (200, {"approvals": []})
        assert not marker.exists()


@pytest.mark.parametrize("drift", [None, "index", "worktree"])
def test_task_rollback_restores_dirty_index_and_worktree_or_refuses_drift(workspace, drift):
    tracked = workspace / "number.py"
    untracked = workspace / "preexisting.txt"
    tracked.write_bytes(b"value = 2\n")
    subprocess.run(["git", "add", "--", "number.py"], cwd=workspace, check=True)
    tracked.write_bytes(b"value = 3\n")
    untracked.write_bytes(b"preexisting\x00\xff")
    original_index = subprocess.check_output(["git", "show", ":number.py"], cwd=workspace)
    replies = [
        LLMResponse(tool_calls=[ToolCallRequest("edit", "run_command", {"command": (
            "printf 'value = 4\n' > number.py; git add number.py; printf 'value = 5\n' > number.py; "
            "printf replaced > preexisting.txt; touch created.txt"
        )})]),
        LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Completed"})]),
    ]
    service = DesktopStudioService(workspace, llm_factory=lambda _: MockLLMClient(replies))
    with running(service, token=TOKEN) as port:
        _, job = api(port, START, "POST", {"task": "Edit staged, unstaged, and untracked files"})
        job_id = job["job_id"]
        list(service.subscribe_events(job_id))
        assert service.get_job(job_id)["rollback_status"] == "available"
        if drift == "index":
            subprocess.run(["git", "add", "--", "number.py"], cwd=workspace, check=True)
        elif drift == "worktree":
            untracked.write_bytes(b"user edit")
        route = f"{JOB_PATH}/{job_id}/rollback"
        assert api(port, route, "POST", {}, token=None)[0] == 401
        code, result = api(port, route, "POST", {})
        if drift is None:
            assert code == 200 and result["rollback_status"] == "rolled_back"
            assert not result["rollback_available"]
            assert tracked.read_bytes() == b"value = 3\n"
            assert untracked.read_bytes() == b"preexisting\x00\xff"
            assert subprocess.check_output(["git", "show", ":number.py"], cwd=workspace) == original_index
            assert not (workspace / "created.txt").exists()
        else:
            assert code == 409
            assert service.get_job(job_id)["rollback_status"] == "unavailable_drifted"
            assert (workspace / "created.txt").exists()
            assert tracked.read_bytes() == b"value = 5\n"
            if drift == "worktree":
                assert untracked.read_bytes() == b"user edit"
            else:
                assert subprocess.check_output(["git", "show", ":number.py"], cwd=workspace) == b"value = 5\n"
        assert api(port, route, "POST", {})[0] == 409


def test_same_worktree_writes_take_turns_and_roll_back_independently(workspace):
    first_written, finish_first = Event(), Event()
    tracked = workspace / "number.py"

    class FirstWriter(MockLLMClient):
        def chat(self, messages, tools=None):
            if self.calls:
                first_written.set()
                assert finish_first.wait(5)
            return super().chat(messages, tools)

    def edits(old, new):
        return [
            LLMResponse(tool_calls=[ToolCallRequest("edit", "edit_file", {
                "path": "number.py", "old_str": f"value = {old}", "new_str": f"value = {new}",
            })]),
            LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Completed"})]),
        ]

    def factory(config):
        return FirstWriter(edits(1, 2)) if config.llm.model == "first" else MockLLMClient(edits(2, 3))

    service = DesktopStudioService(workspace, llm_factory=factory)
    try:
        first = service.start_solve("Change the first value", model="first")["job_id"]
        assert first_written.wait(5)
        second = service.start_solve("Change the next value", model="second")["job_id"]
        for _, event in service.subscribe_events(second, heartbeat=.1):
            if event and event["event_type"] == "action":
                break
        assert tracked.read_text() == "value = 2\n"
        finish_first.set()
        list(service.subscribe_events(first))
        list(service.subscribe_events(second))
        assert tracked.read_text() == "value = 3\n"
        assert service.rollback_job(second)["rollback_status"] == "rolled_back"
        assert tracked.read_text() == "value = 2\n"
        assert service.rollback_job(first)["rollback_status"] == "rolled_back"
        assert tracked.read_text() == "value = 1\n"
    finally:
        finish_first.set()
        service.shutdown()


def test_managed_credentials_are_address_bound_and_never_persisted(workspace, tmp_path):
    path = tmp_path / "settings.json"
    calls = []

    def probe(url, key, timeout):
        calls.append((url, key, timeout))
        return 200, b'{"data":[]}'

    service = DesktopStudioService(workspace, settings_path=path, probe_fn=probe, no_persist_secrets=True)
    url = "https://example.invalid/v1"
    with running(service, token=TOKEN) as port:
        assert api(port, CREDENTIALS, "POST", {"base_url": url, "api_key": KEY}, token=None)[0] == 401
        assert api(port, SETTINGS, "POST", {"llm": {"base_url": url, "api_key": KEY}})[0] == 200
        assert KEY not in path.read_text()
        code, result = api(port, SETTINGS)
        assert code == 200 and result["llm"]["api_key_hint"] == "configured"
        presets = result["provider_presets"]
        assert {item["id"] for item in presets} == {"deepseek", "openai", "glm", "qwen", "ollama"}
        assert all(item["pricing_date"] and item["models"] for item in presets)
        assert api(port, PROBE, "POST", {"base_url": "https://other.example.invalid/v1/"})[0] == 400
        assert not calls
        assert api(port, CREDENTIALS, "POST", {"base_url": url + "/", "api_keys": [OTHER_KEY]}) == (
            200, {"configured": True},
        )
        assert api(port, PROBE, "POST", {})[1]["ok"]
        assert calls[-1][:2] == (url + "/models", OTHER_KEY)
        assert api(port, CREDENTIALS, "POST", {"base_url": url}) == (200, {"configured": False})
        assert api(port, PROBE, "POST", {})[0] == 400
        assert api(port, PROBE, "POST", {"base_url": "http://[::1]:11434/v1"})[1]["ok"]
        assert calls[-1][:2] == ("http://[::1]:11434/v1/models", "")
        assert all(secret not in path.read_text() for secret in (KEY, OTHER_KEY))


def test_solve_budget_is_shared_before_network_io(workspace, tmp_path, monkeypatch):
    entered, release = Event(), Event()
    hits = []
    response = {"choices": [{"message": {"tool_calls": [{
        "id": "done", "function": {"name": "finish", "arguments": '{"summary":"Done"}'},
    }]}}], "usage": {"prompt_tokens": 1, "completion_tokens": 30}}

    def send(request, timeout):
        hits.append(request)
        entered.set()
        assert release.wait(5)
        return BytesIO(json.dumps(response).encode())

    monkeypatch.setattr("urllib.request.build_opener", lambda *args: SimpleNamespace(open=send))
    settings = tmp_path / "shared" / "settings.json"
    first = DesktopStudioService(workspace, settings_path=settings)
    first.update_settings({
        "harness": {"daily_max_cost_usd": .10, "monthly_max_cost_usd": .20},
        "llm": {"max_tokens": 64, "output_cost_per_1m_cny": 7200},
    })
    other = tmp_path / "other"
    other.mkdir()
    second = DesktopStudioService(other, settings_path=settings)
    try:
        active = first.start_solve("Hold the reservation")["job_id"]
        assert entered.wait(5)
        blocked = second.start_solve("Attempt concurrent request", daily_max_cost_usd=1)["job_id"]
        list(second.subscribe_events(blocked))
        assert any("daily LLM budget" in message for message in second.get_job(blocked)["errors"])
        assert second.get_job(blocked)["error_code"] == "budget_limit_exceeded"
        assert second.get_job(blocked)["rollback_status"] == "unavailable_non_git"
        assert len(hits) == 1 and not hits[0].has_header("Authorization")
        assert second.status()["budget"]["daily_reserved_usd"] >= .064
        release.set()
        list(first.subscribe_events(active))
        assert second.status()["budget"]["daily_reserved_usd"] == 0
        assert second.status()["budget"]["daily_spent_usd"] == .030001
    finally:
        release.set()
        first.shutdown()
        second.shutdown()


@pytest.mark.parametrize(("status_code", "detail", "local_auth", "expected"), [
    (401, "Invalid token", True, "workspace_session_expired"),
    (403, "Restricted workspace", True, None),
    (401, "Unauthorized", False, "provider_auth_failed"),
    (403, "Forbidden", False, "provider_auth_failed"),
    (None, "All LLM API keys are disabled (LLM gateway returned HTTP 403)", False, "provider_auth_failed"),
    (402, "Payment required", False, "provider_quota_exceeded"),
    (429, '{"code": "insufficient_quota"}', False, "provider_quota_exceeded"),
    (400, "账户余额不足", False, "provider_quota_exceeded"),
    (429, "Too many requests", False, "provider_rate_limited"),
    (None, "LLM request failed after 3 attempts: HTTP 429", False, "provider_rate_limited"),
    (None, "Connection timed out", False, "provider_timeout"),
    (None, "<urlopen error [Errno 61] Connection refused>", False, "provider_timeout"),
    (None, "Git is not installed or is unavailable on PATH.", False, "missing_git"),
    (None, "[Errno 2] No such file or directory: 'git'", False, "missing_git"),
    (None, "The daily LLM budget would be exceeded", False, "budget_limit_exceeded"),
    (None, "The monthly LLM budget would be exceeded", False, "budget_limit_exceeded"),
    (None, "The task LLM budget would be exceeded", False, "budget_limit_exceeded"),
    (None, "Stopped: cost $0.1000 reached ceiling $0.1000.", False, "budget_limit_exceeded"),
    (500, "A synthetic unknown error", False, None),
])
def test_classify_error_code(status_code, detail, local_auth, expected):
    assert desktop_service.classify_error_code(status_code, detail, local_auth=local_auth) == expected


def test_corrupt_history_is_read_only_and_desktop_starts(workspace, tmp_path):
    settings = tmp_path / "settings.json"
    history = settings.with_name("history.sqlite")
    original = b"synthetic invalid SQLite bytes"
    history.write_bytes(original)
    finish = LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Done"})])
    service = DesktopStudioService(
        workspace, settings_path=settings, load_workspace_dotenv=False,
        llm_factory=lambda _: MockLLMClient([finish]),
    )
    with running(service, token=TOKEN) as port:
        code, status = api(port, "/api/studio/status")
        assert code == 200
        assert status["history"]["degraded"] is True and status["history"]["persisted_count"] == 0
        assert status["history"]["degraded_reason"] and str(tmp_path) not in status["history"]["degraded_reason"]
        code, job = api(port, START, "POST", {"task": "Solve while history is unavailable"})
        assert code == 202
        assert request(port, f"{JOB_PATH}/{job['job_id']}/events", token=TOKEN)[0] == 200
        assert api(port, f"{JOB_PATH}/{job['job_id']}")[1]["status"] == "finished"
        assert api(port, HISTORY_CLEAR, "POST", {}) == (200, {"cleared": 0, "retained_active": 0})
    assert history.read_bytes() == original
    assert not history.with_suffix(".sqlite.bak").exists()


def test_killed_workspaces_restore_isolated_jobs_and_resume_events(workspace, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    settings = tmp_path / "user-data" / "settings.json"
    script = """
import json
import sys
from pathlib import Path
from threading import Event

from harness.desktop import DesktopStudioService
from harness.events.schema import TokenUsage, ToolCallRequest
from harness.llm.client import LLMResponse, MockLLMClient

secret = "synthetic-history-credential"
entered = [Event(), Event()]
hold = Event()

class WaitingLLM(MockLLMClient):
    def __init__(self, event):
        super().__init__([])
        self.event = event

    def chat(self, messages, tools=None):
        self.event.set()
        hold.wait()

def make(repo, event):
    clients = iter((
        MockLLMClient([
            LLMResponse(tool_calls=[ToolCallRequest("edit", "edit_file", {
                "path": "number.py", "old_str": "value = 1", "new_str": "value = 2 # " + secret,
            })], usage=TokenUsage(cost_usd=0.04)),
            LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Done " + secret})],
                        usage=TokenUsage(cost_usd=0.01)),
        ]),
        WaitingLLM(event),
    ))
    return DesktopStudioService(repo, settings_path=Path(sys.argv[3]), load_workspace_dotenv=False,
                                llm_factory=lambda _: next(clients))

services = [make(repo, event) for repo, event in zip(sys.argv[1:3], entered)]
jobs = [service.start_solve("Completed " + secret)["job_id"] for service in services]
for service, job in zip(services, jobs):
    list(service.subscribe_events(job))
active = [service.start_solve("Active " + secret)["job_id"] for service in services]
assert all(event.wait(5) for event in entered)
services[1].cancel_job(active[1])
print(json.dumps({"jobs": jobs, "active": active, "budget": services[0].status()["budget"]}), flush=True)
hold.wait()
"""
    env = {
        "PATH": os.defpath,
        "LLM_BASE_URL": "http://127.0.0.1:1/v1",
        "LLM_API_KEY": "synthetic-history-credential",
        "HARNESS_TRAJECTORIES_DIR": str(tmp_path / "synthetic-trajectories"),
    }
    with subprocess.Popen(
        [sys.executable, "-B", "-c", script, str(workspace), str(other), str(settings)],
        env=env, stdout=subprocess.PIPE, text=True,
    ) as child:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(child.stdout, selectors.EVENT_READ)
                assert selector.select(timeout=10), "Synthetic backends did not write their history"
                previous = json.loads(child.stdout.readline())
        finally:
            child.kill()
            child.wait(timeout=5)

    assert previous["budget"]["daily_spent_usd"] == .1
    history = settings.with_name("history.sqlite")
    with closing(sqlite3.connect(history)) as db:
        assert dict(db.execute("SELECT id, status FROM jobs")) == {
            previous["active"][0]: "running", previous["active"][1]: "cancelling",
            **dict.fromkeys(previous["jobs"], "finished"),
        }
        for table in ("jobs", "job_events"):
            for (payload,) in db.execute(f"SELECT payload_json FROM {table}"):
                assert env["LLM_API_KEY"] not in payload

    for _ in range(2):
        for index, repo in enumerate((workspace, other)):
            service = DesktopStudioService(repo, settings_path=settings, load_workspace_dotenv=False)
            with running(service, token=TOKEN) as port:
                finished, interrupted = previous["jobs"][index], previous["active"][index]
                code, data = api(port, JOB_PATH)
                assert code == 200
                assert {job["job_id"] for job in data["jobs"]} == {finished, interrupted}
                assert all("patch" not in job for job in data["jobs"])
                assert api(port, f"{JOB_PATH}/{previous['jobs'][1 - index]}")[0] == 404
                assert request(port, f"{JOB_PATH}/{previous['active'][1 - index]}/events", token=TOKEN)[0] == 404
                status = api(port, "/api/studio/status")[1]
                assert status["active_job_count"] == 0 and status["budget"] == previous["budget"]
                assert status["history"] == {"persisted_count": 2, "degraded": False, "degraded_reason": ""}
                for job_id in (finished, interrupted):
                    target = f"{JOB_PATH}/{job_id}"
                    code, job = api(port, target)
                    assert code == 200 and job["persisted"] is True and job["rollback_available"] is False
                    assert api(port, target + "/rollback", "POST", {}) == (409, {"error": job["rollback_reason"]})
                    if job_id == interrupted:
                        assert job["status"] == "interrupted"
                        assert job["summary"] == "Interrupted when the app exited."
                        continue
                    assert job["status"] == "finished" and job["error_code"] is None
                    assert job["cost_usd"] == .05 and job["summary"] == "Done [redacted]"
                    if index == 0:
                        assert "+value = 2 # [redacted]" in job["patch"]
                    code, _, full = request(port, target + "/events", token=TOKEN)
                    assert code == 200 and full.startswith(b"id: 1\n") and b"event: done" in full
                    code, _, remainder = request(port, target + "/events", token=TOKEN,
                                                 headers={"Last-Event-ID": "2"})
                    assert code == 200 and remainder.startswith(b"id: 3\n")
                    assert remainder == full[full.index(b"id: 3\n"):]


def test_clear_history_keeps_active_jobs_other_workspaces_and_budget(workspace, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    settings = tmp_path / "user-data" / "settings.json"
    entered, release = Event(), Event()
    finish = LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Done"})],
                         usage=TokenUsage(cost_usd=.05))

    class WaitingLLM(MockLLMClient):
        def chat(self, messages, tools=None):
            entered.set()
            assert release.wait(5)
            return super().chat(messages, tools)

    def new_service(repo, *, restricted=False, factory=lambda _: MockLLMClient([finish])):
        return DesktopStudioService(
            repo, settings_path=settings, load_workspace_dotenv=False, llm_factory=factory, restricted=restricted,
        )

    with running(new_service(workspace), token=TOKEN) as port:
        recovered = api(port, START, "POST", {"task": "Finish before restart"})[1]["job_id"]
        assert request(port, f"{JOB_PATH}/{recovered}/events", token=TOKEN)[0] == 200
    clients = iter([WaitingLLM([finish]), MockLLMClient([finish])])
    state = new_service(workspace, factory=lambda _: next(clients))
    with ExitStack() as stack:
        peer = stack.enter_context(running(new_service(other), token=TOKEN))
        port = stack.enter_context(running(state, token=TOKEN))
        stack.callback(release.set)
        foreign = api(peer, START, "POST", {"task": "Finish in the other workspace"})[1]["job_id"]
        assert request(peer, f"{JOB_PATH}/{foreign}/events", token=TOKEN)[0] == 200
        active = api(port, START, "POST", {"task": "Keep this task active"})[1]["job_id"]
        assert entered.wait(5)
        done = api(port, START, "POST", {"task": "Finish in this session"})[1]["job_id"]
        assert request(port, f"{JOB_PATH}/{done}/events", token=TOKEN)[0] == 200
        budget = api(port, "/api/studio/status")[1]["budget"]
        assert budget["daily_spent_usd"] == .15
        assert api(port, HISTORY_CLEAR, "POST", {}, token=None)[0] == 401
        assert request(port, HISTORY_CLEAR, "POST", {}, token=TOKEN,
                       headers={"Host": "example.invalid"})[0] == 403
        with connection(port) as client:
            client.putrequest("POST", HISTORY_CLEAR, skip_host=True)
            client.putheader("X-Harness-Token", TOKEN)
            client.putheader("Content-Length", "0")
            client.endheaders()
            assert client.getresponse().status == 400
        assert api(port, HISTORY_CLEAR, "POST", {}) == (200, {"cleared": 2, "retained_active": 1})
        assert api(port, HISTORY_CLEAR, "POST", {}) == (200, {"cleared": 0, "retained_active": 1})
        assert [job["job_id"] for job in api(port, JOB_PATH)[1]["jobs"]] == [active]
        for erased in (recovered, done):
            assert api(port, f"{JOB_PATH}/{erased}")[0] == 404
            assert request(port, f"{JOB_PATH}/{erased}/events", token=TOKEN)[0] == 404
        assert api(peer, f"{JOB_PATH}/{foreign}")[0] == 200
        assert api(port, "/api/studio/status")[1]["budget"] == budget
        assert api(port, "/api/studio/status")[1]["history"]["persisted_count"] == 1
        with closing(sqlite3.connect(settings.with_name("history.sqlite"))) as db:
            assert {job for job, in db.execute("SELECT DISTINCT job_id FROM job_events")} == {foreign, active}
    with running(new_service(other, restricted=True), token=TOKEN) as port:
        assert api(port, HISTORY_CLEAR, "POST", {}) == (403, {"error": RESTRICTED_ERROR})
        assert api(port, f"{JOB_PATH}/{foreign}")[1]["persisted"] is True


@pytest.mark.parametrize(("manifest", "filename", "toolchains", "guidance"), [
    ("package.json", "示例.mjs", {"npm"}, "npm test"),
    ("go.mod", "示例.go", {"go"}, "go test ./..."),
    ("Cargo.toml", "示例.rs", {"cargo"}, "cargo test --offline"),
    ("go.mod", "示例.go", set(), "go is unavailable. Skip automated verification and report it as unverified."),
    (None, "示例.md", set(), "checks documented by the project"),
])
def test_non_python_workspace_files_and_solve_verification(
    workspace, tmp_path, monkeypatch, manifest, filename, toolchains, guidance,
):
    non_python = tmp_path / "non-python"
    non_python.mkdir()
    if manifest is not None:
        (non_python / manifest).touch()
    original = "第一行\r\n第二行\r\n"
    updated = "第一行\r\n修改后\r\n"
    (non_python / filename).write_bytes(original.encode())
    which = desktop_service.shutil.which

    def find_executable(name):
        if name in {"npm", "go", "cargo"}:
            return name if name in toolchains else None
        return which(name)

    monkeypatch.setattr(desktop_service.shutil, "which", find_executable)
    finish = LLMResponse(tool_calls=[ToolCallRequest("finish", "finish", {"summary": "Done"})])

    class ProjectLLM(MockLLMClient):
        def chat(self, messages, tools=None):
            assert guidance in messages[0]["content"]
            assert "python -c" not in messages[0]["content"] and "pytest" not in messages[0]["content"]
            assert "run_test" not in {tool["function"]["name"] for tool in tools}
            return super().chat(messages, tools)

    service = DesktopStudioService(non_python, load_workspace_dotenv=False,
                                   llm_factory=lambda _: ProjectLLM([finish]))
    with running(service, token=TOKEN) as port:
        files = [item["path"] for item in api(port, f"{FILES}/list")[1]["entries"]]
        assert set(files) == ({filename, manifest} if manifest else {filename})
        hits = api(port, f"{FILES}/list?" + urlencode({"query": "示例"}))[1]["entries"]
        assert [item["path"] for item in hits] == [filename]
        read = f"{FILES}/read?" + urlencode({"path": filename})
        assert api(port, read)[1]["content"] == original
        assert api(port, f"{FILES}/write", "POST", {"path": filename, "content": updated})[0] == 200
        assert api(port, read)[1]["content"] == updated
        assert (non_python / filename).read_bytes() == updated.encode()
        code, job = api(port, START, "POST", {"task": "Review the project", "with_verification": True})
        assert code == 202
        assert request(port, f"{JOB_PATH}/{job['job_id']}/events", token=TOKEN)[0] == 200
        assert api(port, f"{JOB_PATH}/{job['job_id']}")[1]["status"] == "finished"


def test_diagnostic_redaction_preserves_loopback_and_removes_synthetic_markers():
    # Synthetic fixtures, including RFC 5737 documentation addresses and example domains.
    markers = (
        "synthetic-explicit-credential", "synthetic-bearer-value", "synthetic-header-value",
        "sk-synthetic-marker", "ghp_synthetic_marker", "gho_synthetic_marker", "AIzaSyntheticMarker",
        "xoxb-synthetic-marker", "abcdef1234567890" * 3, "synthetic assigned value", "synthetic-token-value",
        "synthetic-secret-value", "synthetic-password-value", "synthetic-url-user", "synthetic-url-pass",
        "synthetic-query-value", "192.0.2.42", "fixture-person@example.invalid",
        "/fixture/synthetic-path", "C:\\Fixture\\synthetic-path", "\\\\fixture-host\\share\\synthetic-path",
        "/fixture/synthetic path with spaces",
    )
    message = "\n".join((
        markers[0], f"Bearer {markers[1]}", f"X-Harness-Token: {markers[2]}", *markers[3:9],
        f'key="{markers[9]}" token={markers[10]} secret: {markers[11]} password={markers[12]}',
        f"https://{markers[13]}:{markers[14]}@example.invalid/v1?test={markers[15]}",
        markers[16] + ".", *markers[17:21], f'File "{markers[21]}"',
        "Safe status on 127.0.0.1 and http://127.0.0.1:8000/fixture?token=synthetic-local-query",
    ))
    clean = redact_diagnostic_text(message, (markers[0], ""))
    assert all(marker not in clean for marker in (*markers, "synthetic-local-query"))
    assert "Safe status on 127.0.0.1 and http://127.0.0.1:8000" in clean


def test_diagnostics_requires_loopback_auth_and_returns_only_approved_fields(workspace, tmp_path, monkeypatch):
    # Synthetic fixtures. The probe and job text must never reach the diagnostic response.
    marker = "synthetic-diagnostics-payload"
    monkeypatch.setenv("LLM_API_KEY", KEY)
    status_text = f"{marker} {KEY} {workspace} https://example.invalid/v1?q={marker}"
    service = DesktopStudioService(
        workspace, tmp_path / "runs", settings_path=tmp_path / "settings.json",
        probe_fn=lambda *args: (429, status_text.encode()),
    )
    route = "/api/studio/diagnostics"
    try:
        service.update_settings({"harness": {"daily_max_cost_usd": .1}})
        for _ in range(33):
            service.record_diagnostic_stage("http", time.monotonic(), 500, ok=False, error_code=marker)
        with running(service) as port:
            assert request(port, route, token=TOKEN)[0] == 401
        with running(service, token=TOKEN) as port:
            assert request(port, route)[0] == 401
            assert request(port, route, token=TOKEN, headers={"Host": "example.invalid"})[0] == 403
            with connection(port) as client:
                client.putrequest("GET", route, skip_host=True)
                client.putheader("X-Harness-Token", TOKEN)
                client.endheaders()
                assert client.getresponse().status == 400
            assert api(port, PROBE, "POST", {})[1]["error_code"] == "provider_rate_limited"
            code, headers, response = request(port, route, token=TOKEN)
            assert code == 200 and headers["Cache-Control"] == "no-store"
        diagnostic = json.loads(response)
        assert diagnostic.keys() == {
            "schema_version", "app_backend_version", "platform", "python_version", "restricted", "uptime_ms",
            "git_status", "llm_configured", "history", "budget", "active_job_count", "stage_timings", "recent_errors",
        }
        assert diagnostic["history"] == {
            "schema_version": 1, "persisted_count": 0, "degraded": False, "degraded_reason": None,
        }
        assert diagnostic["budget"] == {
            "daily_limit_configured": True, "monthly_limit_configured": False,
            "reconciliation_required": False, "unreconciled_count": 0,
        }
        assert len(diagnostic["recent_errors"]) == 20
        assert len(diagnostic["stage_timings"]) == 30
        assert all(item.keys() == {"timestamp", "error_code", "status_code", "component", "summary"}
                   for item in diagnostic["recent_errors"])
        assert all(item.keys() == {"stage", "duration_ms", "status_code", "ok", "timestamp"}
                   for item in diagnostic["stage_timings"])
        assert any(item["error_code"] == "provider_rate_limited" for item in diagnostic["recent_errors"])
        assert not any(value.encode() in response for value in (marker, KEY, TOKEN, str(workspace), "?q="))
    finally:
        service.shutdown()


@pytest.mark.parametrize("damage", ["future_version", "negative", "broken_record", "corrupt_file", "rollback_marker"])
def test_budget_reconciliation_detects_damage_without_rewriting_existing_records(tmp_path, damage):
    path = tmp_path / "budget.sqlite"
    limits = {"daily_limit_usd": None, "monthly_limit_usd": None}
    ledger = BudgetLedger(path)
    ledger.reserve("synthetic-reservation-one", .01, **limits)
    ledger.reserve("synthetic-reservation-two", .01, **limits)
    if damage == "corrupt_file":
        path.write_bytes(b"synthetic invalid SQLite fixture")
    elif damage == "rollback_marker":
        path.with_name(RECONCILIATION_MARKER).touch()
    else:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute({
                "future_version": "PRAGMA user_version = 200",
                "negative": "UPDATE reservations SET reserved_micro_usd = -1",
                "broken_record": "UPDATE reservations SET month_key = 'invalid', created_at = ''",
            }[damage])
    reopened = BudgetLedger(path)
    summary = reopened.summary(**limits)
    assert summary["reconciliation_required"] is True
    assert summary["unreconciled_count"] == (2 if damage in {"negative", "broken_record", "rollback_marker"} else 1)
    with pytest.raises(BudgetReconciliationError):
        reopened.reserve("synthetic-blocked", .01, **limits)
    if damage == "corrupt_file":
        assert path.read_bytes() == b"synthetic invalid SQLite fixture"
    else:
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM reservations").fetchone() == (2,)
            if damage == "future_version":
                assert db.execute("PRAGMA user_version").fetchone() == (200,)
    if damage == "rollback_marker":
        reopened.settle("synthetic-reservation-one", .02)
        assert reopened.summary(**limits)["monthly_spent_usd"] == .02


def test_reconciliation_marker_blocks_solve_before_provider_io(workspace, tmp_path, monkeypatch):
    calls = []

    def unexpected_provider(*args, **kwargs):
        calls.append(True)
        raise AssertionError("Reconciliation must stop the paid provider request")

    monkeypatch.setattr("urllib.request.build_opener", lambda *args: SimpleNamespace(open=unexpected_provider))
    service = DesktopStudioService(workspace, tmp_path / "runs", settings_path=tmp_path / "settings.json")
    (tmp_path / RECONCILIATION_MARKER).touch()
    try:
        job = service.start_solve("Synthetic task fixture")
        list(service.subscribe_events(job["job_id"]))
        assert service.get_job(job["job_id"])["error_code"] == "budget_reconciliation_required"
        assert service.diagnostics()["budget"]["reconciliation_required"] is True
        assert not (tmp_path / "budget.sqlite").exists()
        assert not calls
    finally:
        service.shutdown()


def test_legacy_budget_upgrades_without_losing_settled_or_reserved_amounts(tmp_path):
    path = tmp_path / "budget.sqlite"
    limits = {"daily_limit_usd": None, "monthly_limit_usd": None}
    ledger = BudgetLedger(path)
    ledger.reserve("synthetic-settled-request", .1, **limits)
    ledger.settle("synthetic-settled-request", .09)
    ledger.reserve("synthetic-unsettled-request", .2, **limits)
    # The pre-upgrade schema stored the same columns with SQLite's default user_version.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA user_version = 0")
    summary = BudgetLedger(path).summary(**limits)
    assert summary["daily_spent_usd"] == .09
    assert summary["monthly_reserved_usd"] == .2
    assert not summary.get("reconciliation_required", False)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
