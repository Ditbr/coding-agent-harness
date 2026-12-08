from __future__ import annotations

import json
import os
import selectors
import signal
import socket
import subprocess
import sys
import tomllib
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Barrier, Event, Thread
from urllib.parse import quote, urlencode

import pytest

from harness.__main__ import build_parser, main
from harness.desktop import DesktopStudioService, SolveConflictError, create_desktop_server
from harness.desktop import server as desktop_http
from harness.desktop import service as desktop_service
from harness.events.schema import TokenUsage, ToolCallRequest
from harness.events.stream import JsonlTrajectoryLogger
from harness.llm.client import LLMResponse, MockLLMClient
from harness.runtime.health import TunnelHealthMonitor, ZombieReaper

TOKEN = "synthetic-desktop-token"
KEY = "synthetic-gateway-primary"
OTHER_KEY = "synthetic-gateway-secondary"
MCP_SECRET = "synthetic-mcp-secret"
MCP_ARG = "synthetic-mcp-arg-secret"
INSTANCE = "example__project-1"
JOB_PATH = "/api/studio/solve/jobs"
START = "/api/studio/solve/start"
SETTINGS = "/api/studio/settings"
PROBE = SETTINGS + "/test"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_API_KEYS", "")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("LLM_MODEL", "synthetic-model")
    monkeypatch.setenv("LLM_USD_TO_CNY", "7.2")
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
            ("GET", "/api/studio/status"), ("GET", JOB_PATH),
            ("GET", f"{JOB_PATH}/missing/events"), ("HEAD", f"{JOB_PATH}/missing"),
            ("POST", START), ("POST", f"{JOB_PATH}/missing/cancel"),
            ("POST", "/api/studio/mcp/discover"), ("GET", "/api/studio/mcp/config-example"),
            ("GET", "/api/studio/pool/status"), ("POST", "/api/studio/pool/gc"),
            ("GET", SETTINGS), ("POST", SETTINGS), ("POST", PROBE),
            ("OPTIONS", "/api/studio/status"), ("GET", "/api/st%75dio/status"),
        ):
            assert request(port, path, method)[0] == 401
        assert request(port, "/api/studio/status?token=" + TOKEN, token="wrong")[0] == 401
        assert calls[-1] == (b"wrong", TOKEN.encode())
        code, data = api(port, "/api/studio/status")
        assert code == 200
        assert calls[-1] == (TOKEN.encode(), TOKEN.encode())
        assert data == {
            "version": desktop_service.__version__,
            "default_repo": str(workspace), "default_runs_dir": str(studio.runs_dir),
            "default_mcp_config": str(primary), "llm_configured": True,
            "llm_model": "synthetic-model", "llm_base_url": "http://127.0.0.1:1/v1?key=[redacted]",
            "model": "synthetic-model",
            "usd_to_cny": 7.2, "active_job": None,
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
    with running(studio) as port:
        assert raw_post(port, headers, body) == code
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
        assert headers["Content-Security-Policy"] == desktop_http._CSP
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
            content=f"{KEY} {OTHER_KEY} {TOKEN} {MCP_SECRET} {MCP_ARG}",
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

    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=factory)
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
        combined = json.dumps([packets, terminal, records])
        assert all(secret not in combined for secret in (KEY, OTHER_KEY, TOKEN, MCP_SECRET, MCP_ARG))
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


def test_no_llm_configuration_fails_before_enqueuing(studio):
    assert not studio.status()["llm_configured"]
    assert studio.status()["default_mcp_config"] is None
    with running(studio, token=TOKEN) as port:
        assert api(port, START, "POST", {"task": "test"}) == (
            400, {"error": "LLM_API_KEY is not configured"},
        )
        assert api(port, f"{JOB_PATH}/unknown/cancel", "POST", {})[0] == 404
        assert api(port, JOB_PATH) == (200, {"jobs": []})


def test_simultaneous_starts_and_shutdown_join(workspace, tmp_path):
    gate, entered = Event(), Event()
    barrier = Barrier(3)
    outcomes = []

    class BlockingLLM(MockLLMClient):
        def chat(self, messages, tools=None):
            entered.set()
            assert gate.wait(5)
            return super().chat(messages, tools)

    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=lambda _: BlockingLLM([]))

    def start():
        barrier.wait(timeout=5)
        try:
            outcomes.append(service.start_solve("Synthetic task"))
        except SolveConflictError:
            outcomes.append(None)

    contenders = [Thread(target=start) for _ in range(2)]
    for contender in contenders:
        contender.start()
    barrier.wait(timeout=5)
    shutdown = Thread(target=service.shutdown)
    try:
        for contender in contenders:
            contender.join(timeout=5)
        assert len(outcomes) == 2 and outcomes.count(None) == 1
        job_id = next(job["job_id"] for job in outcomes if job is not None)
        assert entered.wait(5)
        shutdown.start()
        with service._changed:
            assert service._changed.wait_for(lambda: service._closing, timeout=.1)
        assert shutdown.is_alive()
        with pytest.raises(SolveConflictError, match="shutting down"):
            service.start_solve("After shutdown")
    finally:
        gate.set()
        if shutdown.ident is not None:
            shutdown.join(timeout=5)
        service.shutdown()
    assert service.get_job(job_id)["status"] == "cancelled"


def test_failed_solve_emits_redacted_terminal_events(workspace, tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", KEY)

    def fail(config):
        raise RuntimeError(f"Synthetic startup failure for {KEY}")

    service = DesktopStudioService(workspace, tmp_path / "runs", llm_factory=fail)
    with running(service, token=TOKEN) as port:
        _, job = api(port, START, "POST", {"task": "test", "explorer_mode": "preflight"})
        target = f"{JOB_PATH}/{job['job_id']}"
        code, _, stream = request(port, target + "/events", token=TOKEN)
        assert code == 200 and b"event: done" in stream and KEY.encode() not in stream
        code, job = api(port, target)
        assert code == 200 and job["status"] == "error"
        assert job["errors"] == ["Synthetic startup failure for [redacted]"]
        assert api(port, target + "/cancel", "POST", {"extra": True})[0] == 400


@pytest.mark.parametrize("mode", ["preflight", "tool"])
def test_solve_explorer_modes_include_child_usage(mode, workspace, tmp_path):
    report = LLMResponse(
        content=json.dumps({"root_cause_candidates": [], "related_symbols": [], "open_questions": []}),
        usage=TokenUsage(prompt_tokens=30, cached_tokens=10, cost_usd=.02),
    )
    finish = LLMResponse(content="Completed the synthetic task", usage=TokenUsage(prompt_tokens=20))
    route = LLMResponse(tool_calls=[
        ToolCallRequest("explore", "explore_codebase", {"question": "Where is the value defined?"}),
    ])
    mock = MockLLMClient([report, finish] if mode == "preflight" else [route, report, finish])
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
    assert args.settings_file is None
    assert main(["desktop", "serve", "--repo", str(workspace / "missing")]) == 2
    assert main(["desktop", "serve", "--repo", str(workspace), "--settings-file", ".env"]) == 2


@pytest.mark.parametrize("stop_signal", [signal.SIGTERM, signal.SIGINT])
def test_cli_ready_line_auth_and_graceful_signals(workspace, tmp_path, stop_signal):
    settings_path = tmp_path / "private" / "config.json"
    DesktopStudioService(workspace, settings_path=settings_path).update_settings({
        "llm": {"model": "cli-saved-model"},
    })
    with subprocess.Popen(
        [sys.executable, "-m", "harness", "desktop", "serve", "--port", "0",
         "--runs-dir", str(tmp_path / "runs"), "--repo", str(workspace),
         "--token-env", "SYNTHETIC_DESKTOP_TOKEN", "--print-ready-json",
         "--settings-file", str(settings_path)],
        env={"PATH": os.defpath, "SYNTHETIC_DESKTOP_TOKEN": TOKEN},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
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
            assert api(port, SETTINGS, "POST", {"llm": {"model": "cli-updated-model"}})[0] == 200
            child.send_signal(stop_signal)
            stdout, stderr = child.communicate(timeout=5)
            assert child.returncode == 0
            assert stdout == stderr == ""
            assert json.loads(settings_path.read_text())["llm"]["model"] == "cli-updated-model"
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)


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
    monkeypatch.delenv("LLM_API_KEY")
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
        assert set(defaults) == {"llm", "harness", "context", "sandbox", "model_presets", "has_saved_overrides"}
        assert set(defaults["llm"]) == {
            "base_url", "model", "temperature", "max_tokens", "timeout_seconds", "thinking",
            "api_key_configured", "api_key_hint", "api_key_count", "input_cost_per_1m_cny",
            "cached_input_cost_per_1m_cny", "output_cost_per_1m_cny", "usd_to_cny",
        }
        assert set(defaults["harness"]) == {
            "max_steps", "max_cost_usd", "max_consecutive_duplicates", "recover_tool_loops",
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
        assert list(path.parent.iterdir()) == [path]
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
        assert list(path.parent.iterdir()) == [path]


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
        if authorization != f"Bearer {KEY}":
            return 401, {}, f"synthetic error {OTHER_KEY}".encode()
        return 200, {}, b'{"data": [{"id": "configured-model"}]}'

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
        assert auth_error["model_found"] is None and OTHER_KEY not in json.dumps(auth_error)
        assert hits[-1] == ("/v1/models", f"Bearer {OTHER_KEY}")

        _, result = api(port, PROBE, "POST", {"base_url": f"{origin}/redirect"})
        assert not result["ok"] and result["status_code"] == 302
        assert hits[-1] == ("/redirect/models", f"Bearer {KEY}")
        assert redirected == []
        _, result = api(port, PROBE, "POST", {"base_url": f"{origin}/large"})
        assert result["ok"] and result["model_found"] is None
        assert api(port, SETTINGS)[1]["llm"]["base_url"] == f"{origin}/v1/"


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
    started = Event()
    release = Event()

    def factory(_config):
        started.set()
        release.wait(5)
        raise RuntimeError(f"synthetic failure {KEY} {OTHER_KEY}")

    studio = DesktopStudioService(workspace, llm_factory=factory)
    studio.update_settings({"llm": {"api_key": KEY}})
    job_id = studio.start_solve("synthetic task")["job_id"]
    try:
        assert started.wait(5)
        studio.update_settings({"llm": {"api_key": OTHER_KEY}})
    finally:
        release.set()
        studio.shutdown()
    assert studio.get_job(job_id)["errors"] == ["synthetic failure [redacted] [redacted]"]
