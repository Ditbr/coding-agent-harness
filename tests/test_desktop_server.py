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
from pathlib import Path
from threading import Barrier, Event, Thread
from urllib.parse import urlencode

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
            "usd_to_cny": 7.2, "active_job": None,
        }
        assert all(value not in json.dumps(data) for value in (KEY, OTHER_KEY, TOKEN))
        assert request(port, "/dashboard")[0] == 200
        assert request(port, "/dashboard", headers={"Host": "example.invalid"})[0] == 403
        assert request(port, f"{JOB_PATH}/missing/events", token=TOKEN)[0] == 404
        assert request(port, "/api/studio/unknown", token=TOKEN)[0] == 404
        assert request(port, "/api/studio/status", "PUT", token=TOKEN)[0] == 405
    with running(studio) as port:
        assert request(port, START, "POST", {}, headers={"Origin": "http://example.invalid"})[0] == 403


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
                                   ["serve", "--host", "0.0.0.0"], ["serve", "--token-env", ""]])
def test_desktop_cli_validation(args):
    with pytest.raises(SystemExit) as exc:
        main(["desktop", *args])
    assert exc.value.code == 2


def test_cli_defaults_and_bad_repo(workspace):
    args = build_parser().parse_args(["desktop", "serve"])
    assert (args.host, args.port, args.runs_dir, args.repo, args.token_env, args.print_ready_json) == (
        "127.0.0.1", 0, Path("runs"), Path("."), "HARNESS_DESKTOP_TOKEN", False,
    )
    assert main(["desktop", "serve", "--repo", str(workspace / "missing")]) == 2


@pytest.mark.parametrize("stop_signal", [signal.SIGTERM, signal.SIGINT])
def test_cli_ready_line_auth_and_graceful_signals(workspace, tmp_path, stop_signal):
    with subprocess.Popen(
        [sys.executable, "-m", "harness", "desktop", "serve", "--port", "0",
         "--runs-dir", str(tmp_path / "runs"), "--repo", str(workspace),
         "--token-env", "SYNTHETIC_DESKTOP_TOKEN", "--print-ready-json"],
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
            assert api(port, "/api/studio/status")[0] == 200
            child.send_signal(stop_signal)
            stdout, stderr = child.communicate(timeout=5)
            assert child.returncode == 0
            assert stdout == stderr == ""
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)
