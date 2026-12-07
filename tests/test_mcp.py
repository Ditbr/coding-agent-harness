from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from harness.events.schema import Observation
from harness.mcp import (
    DEFAULT_MAX_MESSAGE_BYTES,
    SUPPORTED_PROTOCOL_VERSIONS,
    HarnessMCPServer,
    HttpMCPClient,
    MCPProtocolError,
    MCPServerConfig,
    MCPToolManager,
    MCPTransportError,
    StdioMCPClient,
    load_mcp_config,
    namespace_tool_name,
    parse_mcp_config,
    render_client_config,
)
from harness.mcp.protocol import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    decode_message,
    decode_packet,
    encode_message,
    extract_tool_result,
    make_error,
    make_notification,
    make_request,
    make_result,
)
from harness.tools.registry import ToolRegistry, ToolSpec

SECRET = "synthetic-mcp-credential-for-tests"
AUTH_SECRET = "synthetic-http-header-credential"
SESSION = "synthetic-session"


def test_protocol_roundtrip():
    messages = [
        make_request("tools/call", "id", {"name": "中文", "text": "\n"}),
        make_notification("notifications/initialized"),
        make_result(0, {"content": []}),
        make_error(None, PARSE_ERROR, "Parse error"),
    ]
    assert DEFAULT_MAX_MESSAGE_BYTES == 4 * 1024 * 1024
    assert (PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR) == (
        -32700, -32600, -32601, -32602, -32603,
    )
    for message in messages:
        data = encode_message(message)
        assert b"\n" not in data
        assert decode_message(data, len(data)) == message
        with pytest.raises(MCPTransportError, match="byte limit"):
            decode_message(data, len(data) - 1)
        with pytest.raises(MCPTransportError, match="byte limit"):
            encode_message(message, len(data) - 1)
    assert decode_packet(encode_message(messages)) == messages
    with pytest.raises(MCPProtocolError):
        encode_message([])
    with pytest.raises(MCPProtocolError):
        decode_packet(b"[]")
    with pytest.raises(MCPProtocolError, match="cannot be encoded"):
        encode_message(make_result(1, float("nan")))


@pytest.mark.parametrize(("data", "code"), [
    (b"", PARSE_ERROR),
    (b"\xff", PARSE_ERROR),
    (b'{"jsonrpc":"2.0","method":"ping","method":"tools/call"}', PARSE_ERROR),
    (b'{"n":NaN}', PARSE_ERROR),
    (b'{"n":1e9999}', PARSE_ERROR),
    (b"null", INVALID_REQUEST),
    (b'{"jsonrpc":"1.0","method":"ping"}', INVALID_REQUEST),
    (b'{"jsonrpc":"2.0","id":true,"method":"ping"}', INVALID_REQUEST),
    (b'{"jsonrpc":"2.0","id":1.0,"method":"ping"}', INVALID_REQUEST),
    (b'{"jsonrpc":"2.0","id":1,"method":""}', INVALID_REQUEST),
    (b'{"jsonrpc":"2.0","id":null,"method":"ping"}', INVALID_REQUEST),
    (b'{"jsonrpc":"2.0","id":1,"method":"ping","result":{}}', INVALID_REQUEST),
    (b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}', INVALID_PARAMS),
    (b'{"jsonrpc":"2.0","id":1,"result":{},"error":{}}', INVALID_REQUEST),
    (b'{"jsonrpc":"2.0","id":null,"result":{}}', INVALID_REQUEST),
    (b'{"jsonrpc":"2.0","id":1,"error":{"code":true,"message":"bad"}}', INVALID_REQUEST),
])
def test_reject_bad_frames(data, code):
    with pytest.raises(MCPProtocolError) as exc:
        decode_message(data)
    assert exc.value.code == code


def test_json_decoder_recursion_limit_is_reported_as_parse_error(monkeypatch):
    def fail_decode(*args, **kwargs):
        raise RecursionError

    monkeypatch.setattr(json, "loads", fail_decode)
    with pytest.raises(MCPProtocolError) as exc:
        decode_message(b"[]")
    assert exc.value.code == PARSE_ERROR


def test_tool_result_text():
    content = [{"type": "text", "text": "中文"}, {"type": "image", "data": "synthetic-image"},
               {"type": "resource"}, {"type": "text", "text": "last"}]
    assert extract_tool_result({"content": content, "isError": True}) == (
        "中文\n[Non-text MCP content: image]\n[Non-text MCP content: resource]\nlast", True, content,
    )
    assert extract_tool_result({"content": []}) == ("", False, [])
    assert extract_tool_result({"content": [], "isError": True})[0]
    for bad in ([], {}, {"content": [], "isError": 1},
                {"content": [None]}, {"content": [{"type": "text", "text": 1}]}):
        with pytest.raises(MCPProtocolError):
            extract_tool_result(bad)


def test_config_load_and_render(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHETIC_MCP_SECRET", SECRET)
    config_file = tmp_path / ".mcp.json"
    config_file.write_text(json.dumps({"mcpServers": {
        "stdio-1": {"command": "${SYNTHETIC_NOT_EXPANDED}", "args": ["${SYNTHETIC_NOT_EXPANDED}"],
                    "env": {"SERVICE_KEY": "prefix-${SYNTHETIC_MCP_SECRET}"},
                    "cwd": "${SYNTHETIC_NOT_EXPANDED}", "allowed_tools": [], "enabled": False},
        "http_2": {"url": "https://example.invalid/mcp", "timeout_seconds": 1.5,
                   "headers": {"Authorization": "Bearer ${SYNTHETIC_MCP_SECRET}"}},
    }}), encoding="utf-8")
    configs = load_mcp_config(config_file)
    stdio, http = configs["stdio-1"], configs["http_2"]
    assert stdio.transport == "stdio"
    assert stdio.command == stdio.cwd == "${SYNTHETIC_NOT_EXPANDED}"
    assert stdio.args == ("${SYNTHETIC_NOT_EXPANDED}",)
    assert stdio.env == {"SERVICE_KEY": "prefix-${SYNTHETIC_MCP_SECRET}"}
    assert stdio.allowed_tools == ()
    assert stdio.timeout_seconds == 30 and not stdio.enabled
    assert http.transport == "http" and http.enabled and http.timeout_seconds == 1.5
    assert http.headers == {"Authorization": f"Bearer {SECRET}"}
    assert {SECRET, f"Bearer {SECRET}"} <= set(http.secret_values())
    assert SECRET not in repr(http) + repr(stdio)
    rendered = render_client_config(tmp_path)
    assert rendered == {
        "mcpServers": {"harness": {
            "command": "coding-harness", "args": ["mcp", "serve", "--repo", str(tmp_path.resolve())],
        }},
    }
    writable = parse_mcp_config(render_client_config(tmp_path, allow_write=True, executable="demo"))
    assert writable["harness"].command == "demo"
    assert writable["harness"].args[-1] == "--allow-write"


@pytest.mark.parametrize(("settings", "field", "mapping"), [
    ({"command": "demo"}, "env", {"SERVICE_KEY": "${SYNTHETIC_MCP_UNSET}"}),
    ({"url": "https://example.invalid/mcp"}, "headers", {"Authorization": "Bearer ${SYNTHETIC_MCP_UNSET}"}),
])
def test_disabled_config_preserves_missing_env_reference(tmp_path, monkeypatch, settings, field, mapping):
    monkeypatch.delenv("SYNTHETIC_MCP_UNSET", raising=False)
    config_file = tmp_path / ".mcp.json"
    server = {**settings, field: mapping, "enabled": False}
    data = {"mcpServers": {"demo": server}}
    config_file.write_text(json.dumps(data), encoding="utf-8")
    config = load_mcp_config(config_file)["demo"]
    assert not config.enabled
    assert getattr(config, field) == mapping

    server["enabled"] = True
    config_file.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="Environment variable SYNTHETIC_MCP_UNSET is not set"):
        load_mcp_config(config_file)


@pytest.mark.parametrize(("settings", "error"), [
    ({"url": "file:///example"}, "url must be"),
    ({"command": "demo", "env": {"SERVICE_KEY": 42}}, "env values must be strings"),
    ({"command": "demo", "env": {"SERVICE_KEY": "x\0"}}, "Invalid env entry"),
    ({"url": "https://example.invalid", "headers": {"Bad Header": "x"}}, "Invalid headers entry"),
    ({"url": "https://example.invalid", "headers": {"X-Test": "x\r\n"}}, "Invalid headers entry"),
])
def test_disabled_config_still_validates_settings(settings, error):
    with pytest.raises((TypeError, ValueError), match=error):
        parse_mcp_config({"mcpServers": {"demo": {**settings, "enabled": False}}})


@pytest.mark.parametrize(("name", "settings"), [
    ("-invalid", {"command": "demo"}),
    ("bad space", {"command": "demo"}),
    ("a" * 49, {"command": "demo"}),
    ("中文", {"command": "demo"}),
    ("demo", {}),
    ("demo", {"transport": "sse", "url": "https://example.invalid"}),
    ("demo", {"transport": "http", "command": "demo"}),
    ("demo", {"transport": "stdio", "url": "https://example.invalid"}),
    ("demo", {"url": "file:///example"}),
    ("demo", {"url": "https:///missing-host"}),
    ("demo", {"url": "https://example.invalid:99999"}),
    ("demo", {"url": "https://synthetic@example.invalid"}),
    ("demo", {"url": "https://example.invalid/test#fragment"}),
    ("demo", {"url": "https://example.invalid/white space"}),
    ("demo", {"command": "demo", "url": "https://example.invalid"}),
    ("demo", {"command": "demo", "timeout_seconds": 0}),
    ("demo", {"command": "demo", "timeout_seconds": float("inf")}),
    ("demo", {"command": "demo", "timeout_seconds": True}),
    ("demo", {"command": "demo", "enabled": 1}),
    ("demo", {"command": "demo", "args": "one"}),
    ("demo", {"command": "demo", "env": ["wrong"]}),
    ("demo", {"command": "demo", "env": {"BAD": 4}}),
    ("demo", {"command": "demo", "env": {"A=B": "wrong"}}),
    ("demo", {"url": "https://example.invalid", "headers": {"Bad Header": "x"}}),
    ("demo", {"url": "https://example.invalid", "headers": {"X-Test": "x\r\n"}}),
    ("demo", {"command": "demo", "unknown": "value"}),
])
def test_reject_invalid_configs(name, settings):
    with pytest.raises((TypeError, ValueError)):
        parse_mcp_config({"mcpServers": {name: settings}})


def test_config_errors_hide_credentials(tmp_path, monkeypatch):
    config_file = tmp_path / ".mcp.json"
    config_file.write_bytes(b'{broken')
    with pytest.raises(MCPProtocolError, match="Invalid UTF-8 JSON"):
        load_mcp_config(config_file)
    with pytest.raises(TypeError, match="mcpServers"):
        parse_mcp_config({"wrong": {}})
    monkeypatch.delenv("SYNTHETIC_MCP_UNSET", raising=False)
    with pytest.raises(ValueError, match="SYNTHETIC_MCP_UNSET") as exc:
        MCPServerConfig("demo", command="demo", env={
            "KEY": SECRET, "MISSING": "${SYNTHETIC_MCP_UNSET}",
        })
    assert SECRET not in str(exc.value)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    (root / "example.py").write_text("def greet(name):\n    return 'hello ' + name\n", encoding="utf-8")
    (root / "notes.txt").write_text("demo needle\n", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("synthetic-outside-marker needle\n", encoding="utf-8")
    (root / "external.txt").symlink_to(outside)
    (root / "broken.txt").symlink_to(tmp_path / "not-present")
    git(root, "init", "-q")
    git(root, "add", "example.py", "notes.txt")
    git(root, "-c", "user.name=MCP Test", "-c", "user.email=mcp@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "synthetic fixture")
    (root / "notes.txt").write_text("demo needle\nstaged fixture change\n", encoding="utf-8")
    git(root, "add", "notes.txt")
    (root / "notes.txt").write_text("demo needle\nstaged fixture change\nunstaged fixture change\n",
                                    encoding="utf-8")
    return root


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True)


def test_server_memory_stdio(repo, monkeypatch):
    server = HarnessMCPServer(repo)
    _, older = SUPPORTED_PROTOCOL_VERSIONS
    requests = [
        make_request("initialize", 1, {"protocolVersion": older}),
        make_notification("notifications/initialized"),
        make_notification("notifications/ignored"),
        make_request("ping", 2),
        [make_request("ping", 3), "bad", make_notification("notifications/ignored")],
        make_request("missing", 4),
        make_request("tools/list", 5),
        make_request("tools/list", 6, {"cursor": "invalid"}),
        make_request("tools/call", 7, {"name": "edit_file"}),
        make_request("tools/call", 8, {"name": "view_file", "arguments": {"path": 1}}),
        make_request("tools/call", 9, {"name": "view_file"}),
        make_request("tools/call", 10, {"name": "get_repo_map", "arguments": {
            "focus_files": [9], "max_tokens": 10,
        }}),
        make_request("tools/call", 11, {"name": "get_repo_map", "arguments": {"max_tokens": 0}}),
        make_request("tools/call", 12, {"name": "get_repo_map", "arguments": {"focus_files": [".."]}}),
        make_request("tools/call", 13, {"name": "get_repo_map", "arguments": {"focus_files": ["example.py"]}}),
        make_request("initialize", 14, {"protocolVersion": older}),
        make_result(999, {}),
        make_request("tools/call", 15, {"name": "view_file", "arguments": {"path": "missing"}}),
        make_request("tools/call", 16, {"name": "git_status_diff", "arguments": {"include_diff": False}}),
        make_request("tools/call", 17, {"arguments": []}),
    ]

    def ranking_unavailable(*args):
        raise RuntimeError("synthetic unavailability")

    monkeypatch.setattr(server.mapper, "build_ranked_map", ranking_unavailable)
    payload = b"\n".join([b"{", b"[]", *(json.dumps(item).encode("utf-8") for item in requests)]) + b"\n"
    output = io.BytesIO()
    server.serve_stdio(io.BytesIO(payload), output)
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    assert replies[0]["error"]["code"] == PARSE_ERROR
    assert replies[1]["error"]["code"] == INVALID_REQUEST
    assert replies[2]["result"]["protocolVersion"] == older
    assert replies[3] == make_result(2, {})
    assert replies[4][0] == make_result(3, {})
    assert replies[4][1]["error"]["code"] == INVALID_REQUEST
    replies_by_id = {reply["id"]: reply for reply in replies if isinstance(reply, dict)}
    assert replies_by_id[4]["error"]["code"] == METHOD_NOT_FOUND
    tools = replies_by_id[5]["result"]["tools"]
    assert {tool["name"] for tool in tools} == {
        "view_file", "search_code", "list_files", "get_repo_map", "git_status_diff",
    }
    assert all(tool["annotations"] == {"readOnlyHint": True, "destructiveHint": False} for tool in tools)
    for request_id in (6, 7, 8, 9, 10, 11, 17):
        assert replies_by_id[request_id]["error"]["code"] == INVALID_PARAMS
    assert replies_by_id[12]["result"]["isError"]
    assert "greet" in replies_by_id[13]["result"]["content"][0]["text"]
    assert replies_by_id[14]["error"]["code"] == INVALID_REQUEST
    assert replies_by_id[15]["result"]["isError"]
    assert "git diff" not in replies_by_id[16]["result"]["content"][0]["text"]
    assert 999 not in replies_by_id


def test_server_oversize_recovery_and_lifecycle(tmp_path, monkeypatch):
    server = HarnessMCPServer(tmp_path, max_message_bytes=256)
    request = make_request("ping", 1)
    output = io.BytesIO()
    server.serve_stdio(io.BytesIO(
        b"x" * 2000 + b"\n" + encode_message(request) + b"\r\n" + b"partial",
    ), output)
    first, second, third = (decode_message(line) for line in output.getvalue().splitlines())
    assert first["error"]["code"] == third["error"]["code"] == INVALID_REQUEST
    assert second == make_result(1, {})
    assert server.handle_message(make_request("tools/list", 2))["error"]["code"] == INVALID_REQUEST
    assert server.handle_message(make_request("initialize", 3))["error"]["code"] == INVALID_PARAMS
    assert server.handle_message(make_request("initialize", 4, {"protocolVersion": "future"}))[
        "result"
    ]["protocolVersion"] == SUPPORTED_PROTOCOL_VERSIONS[0]
    assert server.handle_message({"jsonrpc": "2.0", "id": 5, "method": "ping", "params": []})[
        "id"
    ] == 5
    assert server.handle_message({"jsonrpc": "2.0", "method": "ping", "params": []}) is None

    def dispatch_failure(*args):
        raise RuntimeError("synthetic internal details")

    monkeypatch.setattr(server, "_dispatch", dispatch_failure)
    assert server.handle_message(request) == make_error(1, INTERNAL_ERROR, "Internal MCP server error")


def python_config(tmp_path, script, *args, timeout=5, name="demo", **settings):
    source = Path(__file__).resolve().parents[1] / "src"
    return MCPServerConfig(
        name, command=sys.executable, cwd=str(tmp_path), args=("-c", script, *map(str, args)),
        env={"PYTHONPATH": str(source), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull},
        timeout_seconds=timeout, **settings,
    )


def harness_config(repo, *, writable=False, name="demo"):
    return python_config(repo, """
import sys
from harness.mcp import HarnessMCPServer
HarnessMCPServer(sys.argv[1], allow_write=sys.argv[2] == "True").serve_stdio()
""", repo, writable, name=name)


def no_process(pid):
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


@pytest.mark.skipif(os.name == "nt", reason="POSIX workspace and process group checks")
def test_real_stdio_harness_readonly(repo):
    client = StdioMCPClient(harness_config(repo))
    with client:
        pid = client.pid
        assert client.protocol_version == SUPPORTED_PROTOCOL_VERSIONS[0]
        assert client.ping() is None
        assert [tool.name for tool in client.list_tools()] == [
            "view_file", "search_code", "list_files", "get_repo_map", "git_status_diff",
        ]
        view = client.call_tool("view_file", {"path": "example.py"})
        assert not view.is_error and "L0001 | def greet" in view.text
        assert view.raw_content == [{"type": "text", "text": view.text}]
        search = client.call_tool("search_code", {"query": "needle"})
        assert "notes.txt" in search.text and "synthetic-outside-marker" not in search.text
        assert set(client.call_tool("list_files", {}).text.splitlines()) == {"example.py", "notes.txt"}
        assert "greet" in client.call_tool("get_repo_map", {"query": "greet"}).text
        index = repo / ".git" / "index"
        index_before = index.read_bytes()
        diff = client.call_tool("git_status_diff", {})
        assert not diff.is_error
        assert "+staged fixture change" in diff.text and "+unstaged fixture change" in diff.text
        assert index.read_bytes() == index_before
        for name in ("view_file", "search_code", "list_files"):
            for path in ("../../etc/passwd", "external.txt"):
                args = {"query": "needle", "path": path} if name == "search_code" else {"path": path}
                assert client.call_tool(name, args).is_error
        assert client.call_tool("get_repo_map", {"focus_files": ["external.txt"]}).is_error
        for name in ("edit_file", "run_command"):
            with pytest.raises(MCPProtocolError) as exc:
                client.call_tool(name, {})
            assert exc.value.code == INVALID_PARAMS
        client.ping()
    assert pid is not None and client.pid is None
    no_process(pid)


@pytest.mark.skipif(os.name == "nt", reason="POSIX workspace and process group checks")
def test_real_stdio_harness_write_and_ast(repo):
    with StdioMCPClient(harness_config(repo, writable=True)) as client:
        pid = client.pid
        tools = {tool.name: tool for tool in client.list_tools()}
        assert len(tools) == 6 and "run_command" not in tools
        assert tools["edit_file"].annotations == {"readOnlyHint": False, "destructiveHint": True}
        path = repo / "example.py"
        good = client.call_tool("edit_file", {
            "path": "example.py", "old_str": "    return 'hello ' + name    ", "new_str": "    return name",
        })
        assert not good.is_error and path.read_text(encoding="utf-8").endswith("    return name\n")
        bad = client.call_tool("edit_file", {
            "path": "example.py", "old_str": "def greet(name):", "new_str": "def greet(:",
        })
        assert bad.is_error and "SyntaxError" in bad.text
        assert path.read_text(encoding="utf-8") == "def greet(name):\n    return name\n"
        for bad_path in ("external.txt", "../../etc/passwd"):
            assert client.call_tool("edit_file", {
                "path": bad_path, "old_str": "needle", "new_str": "changed",
            }).is_error
        assert (repo.parent / "outside.txt").read_text(encoding="utf-8") == "synthetic-outside-marker needle\n"
    assert pid is not None
    no_process(pid)


class _HTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _write(self, payload):
        with suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(payload)
            self.wfile.flush()

    def _respond(self, status, *, body=b"", content_type="application/json", session=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if session is not None:
            self.send_header("Mcp-Session-Id", session)
        self.end_headers()
        self._write(body)

    def do_GET(self):
        self.server.seen.append(("GET", self.path, dict(self.headers), None))
        self._respond(200)

    def do_DELETE(self):
        self.server.seen.append(("DELETE", self.path, dict(self.headers), None))
        self._respond(405)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(("POST", self.path, dict(self.headers), request))
        method = request["method"]
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/landing")
            self.end_headers()
            return
        if self.path == "/landing":
            self._respond(200)
            return
        if method == "notifications/initialized":
            self._respond(202)
            return
        if method == "initialize":
            body = encode_message(make_result(request["id"], {
                "protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "demo", "version": "0"},
            }))
            self._respond(200, body=body, session=SESSION if self.path != "/bad-session" else "bad value")
            return
        if self.path == "/slow":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            for _ in range(12):
                self._write(b" ")
                time.sleep(0.04)
            return
        if self.path == "/oversized":
            self._respond(200, body=b"x" * 2048)
            return
        if self.path == "/unbounded":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self._write(b":" + b"x" * 2048)
            return
        if self.path == "/wrong-content":
            self._respond(200, body=b"hello", content_type="text/plain")
            return
        if self.path == "/wrong-id":
            self._respond(200, body=encode_message(make_result("wrong", {})))
            return
        if method == "tools/call":
            body = encode_message(make_result(request["id"], {
                "content": [{"type": "text", "text": "SSE response"}],
            }))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.end_headers()
            push = encode_message(make_notification("notifications/message", {"level": "info"}))
            first, last = body.split(b',"result"', 1)
            event = b'data: ' + first + b',\rdata: "result"' + last + b'\r\r'
            self._write(b"\xef\xbb\xbf: keepalive\r\n\r\nid: 1\r\ndata: " + push + b"\r\n\r\n" + event)
            # Keep the SSE stream open until the test observes receipt of the reply.
            self.server.release_sse.wait(2)
            return
        self._respond(200, body=encode_message(make_result(request["id"], {})))


@contextmanager
def loopback_server():
    with ThreadingHTTPServer(("127.0.0.1", 0), _HTTPHandler) as server:
        server.seen = []
        server.release_sse = threading.Event()
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.release_sse.set()
            server.shutdown()
            worker.join()


def http_config(server, path="/mcp", **settings):
    return MCPServerConfig("loopback", url=f"http://127.0.0.1:{server.server_port}{path}", **settings)


def test_http_json_sse_session_and_delete():
    with loopback_server() as server:
        client = HttpMCPClient(http_config(server, headers={
            "Authorization": f"Bearer {AUTH_SECRET}", "ACCEPT": "ignored",
        }, timeout_seconds=1))
        try:
            with client:
                assert client.session_id == SESSION
                assert client.ping() is None
                assert client.call_tool("example", {"demo": True}).text == "SSE response"
        finally:
            server.release_sse.set()
        assert client.session_id is None and client.protocol_version is None
        assert [row[0] for row in server.seen] == ["POST", "POST", "POST", "POST", "DELETE"]
        for index, (method, path, raw_headers, request) in enumerate(server.seen):
            headers = {key.lower(): value for key, value in raw_headers.items()}
            assert path == "/mcp"
            assert headers["authorization"] == f"Bearer {AUTH_SECRET}"
            assert headers["accept"] == "application/json, text/event-stream"
            assert headers.get("mcp-session-id") == (None if index == 0 else SESSION)
            assert headers.get("mcp-protocol-version") == (
                None if index == 0 else SUPPORTED_PROTOCOL_VERSIONS[0]
            )
            if method == "POST":
                assert headers["content-type"] == "application/json"
                assert request["jsonrpc"] == "2.0"
        assert [row[3]["method"] for row in server.seen[:-1]] == [
            "initialize", "notifications/initialized", "ping", "tools/call",
        ]


def test_http_rejects_redirect_without_forwarding_credentials():
    with loopback_server() as server:
        with pytest.raises(MCPTransportError, match="302"):
            HttpMCPClient(http_config(server, "/redirect", headers={"Authorization": AUTH_SECRET})).start()
        assert [row[1] for row in server.seen] == ["/redirect"]


@pytest.mark.parametrize(("path", "error", "match"), [
    ("/oversized", MCPTransportError, "byte limit"),
    ("/unbounded", MCPTransportError, "byte limit"),
    ("/wrong-content", MCPTransportError, "Content-Type"),
    ("/wrong-id", MCPProtocolError, "Unexpected"),
    ("/slow", MCPTransportError, "timed out"),
])
def test_http_response_limits(path, error, match):
    with loopback_server() as server, HttpMCPClient(
        http_config(server, path, timeout_seconds=0.3), max_message_bytes=512,
    ) as client, pytest.raises(error, match=match):
        client.ping()


def test_http_rejects_bad_session():
    with loopback_server() as server, pytest.raises(MCPProtocolError, match="session identifier"):
        HttpMCPClient(http_config(server, "/bad-session")).start()


_FIXTURE_SERVER = """
import json
import os
import sys

def response(request, result):
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)

def tool(name):
    return {"name": name, "description": "synthetic description", "inputSchema": {"type": "object"}}

for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    if method == "initialize":
        response(request, {"protocolVersion": os.environ.get("DEMO_VERSION", "2024-11-05")})
    elif method == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}), flush=True)
        names = sys.argv[1].split(",")
        if os.environ.get("DEMO_PAGINATION"):
            cursor = request.get("params", {}).get("cursor")
            result = {"tools": [tool(name) for name in (names[1:] if cursor else names[:1])]}
            if not cursor or os.environ.get("DEMO_REPEAT"):
                result["nextCursor"] = "page-2"
            response(request, result)
        else:
            response(request, {"tools": [tool(name) for name in names]})
    elif method == "tools/call":
        name = request["params"]["name"]
        args = request["params"]["arguments"]
        secret = os.environ.get("DEMO_SECRET", "")
        if args.get("disconnect"):
            sys.exit(0)
        if args.get("rpc_error"):
            print(json.dumps({"jsonrpc": "2.0", "id": request["id"],
                              "error": {"code": -32603, "message": secret}}), flush=True)
            continue
        if args.get("long"):
            text = f"head {secret} " + "x" * 1000 + f" {secret} tail"
        else:
            text = f"{name}: {secret}"
        response(request, {"content": [{"type": "text", "text": text}], "isError": bool(args.get("fail"))})
    elif method == "ping":
        response(request, {})
"""


def test_stdio_pagination_and_push_notifications(tmp_path, monkeypatch):
    monkeypatch.setenv("SYNTHETIC_MCP_PAGE", "1")
    base = python_config(tmp_path, _FIXTURE_SERVER, "second,first")
    with StdioMCPClient(MCPServerConfig(
        base.name, command=base.command, args=base.args, cwd=base.cwd,
        env={**base.env, "DEMO_PAGINATION": "${SYNTHETIC_MCP_PAGE}"},
    )) as client:
        assert client.protocol_version == SUPPORTED_PROTOCOL_VERSIONS[1]
        assert [tool.name for tool in client.list_tools()] == ["second", "first"]
        client.ping()
    with StdioMCPClient(MCPServerConfig(
        base.name, command=base.command, args=base.args, cwd=base.cwd,
        env={**base.env, "DEMO_PAGINATION": "1", "DEMO_REPEAT": "1"},
    )) as client:
        with pytest.raises(MCPProtocolError, match="repeated"):
            client.list_tools()
        client.ping()


@pytest.mark.parametrize(("script", "error", "match"), [
    ("print('x' * 3000, flush=True)", MCPTransportError, "byte limit"),
    ("print('partial', end='', flush=True)", MCPTransportError, "Incomplete"),
    ("print('{bad', flush=True)", MCPProtocolError, "Invalid UTF-8 JSON"),
    ("import time; time.sleep(5)", MCPTransportError, "timed out"),
    ("pass", MCPTransportError, "stdout|stdin"),
])
def test_stdio_handshake_failures_clean_up(tmp_path, script, error, match):
    client = StdioMCPClient(python_config(tmp_path, script, timeout=0.3), max_message_bytes=512)
    with pytest.raises(error, match=match):
        client.start()
    assert client.pid is None
    assert client.protocol_version is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX process group checks")
def test_stdio_group_cleanup_reaches_descendants(tmp_path):
    program = """
import json
import signal
import subprocess
import sys
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])

def reap(signum, frame):
    child.wait(timeout=2)
    sys.exit(0)

signal.signal(signal.SIGTERM, reap)
for line in sys.stdin:
    message = json.loads(line)
    if message["method"] == "initialize":
        result = {"protocolVersion": "2025-03-26"}
    elif message["method"] == "tools/call":
        result = {"content": [{"type": "text", "text": str(child.pid)}]}
    else:
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""
    with StdioMCPClient(python_config(tmp_path, program)) as client:
        pid = client.pid
        child_pid = int(client.call_tool("pid", {}).text)
        assert os.getpgid(child_pid) == pid
    assert pid is not None
    no_process(pid)
    no_process(child_pid)


@pytest.mark.skipif(os.name == "nt", reason="POSIX SIGKILL fallback")
def test_stdio_write_timeout_kills_unresponsive_process(tmp_path):
    program = """
import json
import signal
import sys
import time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
message = json.loads(sys.stdin.readline())
print(json.dumps({"jsonrpc": "2.0", "id": message["id"],
                  "result": {"protocolVersion": "2025-03-26"}}), flush=True)
time.sleep(60)
"""
    with StdioMCPClient(python_config(tmp_path, program, timeout=0.3)) as client:
        pid = client.pid
        with pytest.raises(MCPTransportError, match="timed out"):
            client.call_tool("blocked", {"payload": "x" * 2_000_000})
        assert client.pid is None
    assert pid is not None
    no_process(pid)


def fixture_config(tmp_path, name, tools, **settings):
    base = python_config(tmp_path, _FIXTURE_SERVER, ",".join(tools), name=name)
    return MCPServerConfig(
        name, command=base.command, args=base.args, cwd=base.cwd,
        env={**base.env, "DEMO_SECRET": SECRET}, timeout_seconds=2, **settings,
    )


def test_manager_mount_order_filters_truncation_redaction_and_errors(tmp_path):
    registry = ToolRegistry()
    registry.register(ToolSpec("local_tool", "a local tool", {}, lambda: Observation("local_tool", "ok", "")))
    original_schemas = registry.schemas()
    configs = [
        fixture_config(tmp_path, "zed", ["a", "z"]),
        MCPServerConfig("off", command=str(tmp_path / "missing"), enabled=False),
        fixture_config(tmp_path, "alpha", ["z", "soft.tool", "a", "denied"], allowed_tools=(
            "mcp__alpha__soft_tool", "a", "denied",
        ), denied_tools=("mcp__alpha__denied",)),
        fixture_config(tmp_path, "mid", ["f", "d", "x" * 80], denied_tools=("f", "x" * 80)),
    ]
    with MCPToolManager(registry, configs, strict=True, max_output_chars=120) as manager:
        assert not manager.errors
        assert registry.schemas()[:1] == original_schemas
        assert [row["function"]["name"] for row in registry.schemas()] == [
            "local_tool", "mcp__alpha__a", "mcp__alpha__soft_tool", "mcp__mid__d", "mcp__zed__a", "mcp__zed__z",
        ]
        name = "mcp__alpha__soft_tool"
        obs = registry.execute(name, {"long": True, "name": "no binding collision"}, call_id="example")
        assert obs.status == "ok" and obs.call_id == "example" and obs.truncated
        assert obs.content.startswith("head [redacted]")
        assert obs.content.endswith("[redacted] tail") and "truncated" in obs.content
        assert SECRET not in obs.content
        is_error = registry.execute(name, {"fail": True})
        assert is_error.status == "error" and is_error.content == "soft.tool: [redacted]"
        protocol_error = registry.execute(name, {"rpc_error": True})
        assert protocol_error.status == "error" and protocol_error.content == "[redacted]"
        assert registry.execute(name, {"disconnect": True}).status == "error"
        assert registry.execute("mcp__zed__z", {}).status == "ok"
    assert registry.execute("mcp__zed__z", {}).status == "error"


def test_manager_skip_or_strict_and_collision(tmp_path, caplog, monkeypatch):
    good = fixture_config(tmp_path, "alpha", ["valid"])
    bad = MCPServerConfig("broken", command=str(tmp_path / "missing"))
    collision = fixture_config(tmp_path, "omega", ["a-b", "dot.x", "dot_x"])
    registry = ToolRegistry()
    with MCPToolManager(registry, [collision, bad, good]) as manager:
        assert list(manager.errors) == ["broken", "omega"]
        assert "Duplicate tool registration" in manager.errors["omega"]
        assert registry.has("mcp__alpha__valid") and not registry.has("mcp__omega__a-b")
        assert "broken skipped" in caplog.text

    pids = []
    start = StdioMCPClient.start

    def record_started(self):
        start(self)
        pids.append(self.pid)

    monkeypatch.setattr(StdioMCPClient, "start", record_started)
    target = ToolRegistry()
    with (
        pytest.raises(MCPTransportError, match="broken"),
        MCPToolManager(target, {"first": bad, "second": good}, strict=True),
    ):
        pytest.fail("strict connection should fail")
    assert not target.schemas()
    if os.name != "nt":
        assert len(pids) == 1 and pids[0] is not None
        no_process(pids[0])

    assert namespace_tool_name("ext", "lib.tool") == "mcp__ext__lib_tool"
    assert len(namespace_tool_name("x", "a" * 56)) == 64
    with pytest.raises(ValueError, match="64"):
        namespace_tool_name("x", "a" * 57)
    with pytest.raises(ValueError, match="nonempty"):
        namespace_tool_name("x", "")


def test_unsupported_stdio_version(tmp_path):
    base = python_config(tmp_path, _FIXTURE_SERVER, "tool")
    config = MCPServerConfig(
        base.name, command=base.command, args=base.args, cwd=base.cwd,
        env={**base.env, "DEMO_VERSION": "future"},
    )
    client = StdioMCPClient(config)
    with pytest.raises(MCPProtocolError, match="unsupported"):
        client.start()
    assert client.pid is None


def test_server_bounds_output_and_continues(repo):
    server = HarnessMCPServer(repo, max_message_bytes=256)
    output = io.BytesIO()
    requests = [
        make_request("initialize", 1, {"protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[0]}),
        make_notification("notifications/initialized"),
        make_request("tools/list", 2),
        make_request("ping", 3),
    ]
    server.serve_stdio(io.BytesIO(b"".join(encode_message(item) + b"\n" for item in requests)), output)
    first, second, third = (decode_message(line, 256) for line in output.getvalue().splitlines())
    assert first["result"]["protocolVersion"] == SUPPORTED_PROTOCOL_VERSIONS[0]
    assert second["id"] == 2 and second["error"]["code"] == INTERNAL_ERROR
    assert third == make_result(3, {})


@pytest.mark.parametrize("tool", [None, {}, {"name": "tool", "inputSchema": {"type": "array"}}])
def test_stdio_rejects_malformed_tool_definitions(tmp_path, tool):
    script = """
import json
import sys

for line in sys.stdin:
    message = json.loads(line)
    if message["method"] == "initialize":
        result = {"protocolVersion": "2025-03-26"}
    elif message["method"] == "tools/list":
        result = {"tools": [json.loads(sys.argv[1])]}
    else:
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""
    with (
        StdioMCPClient(python_config(tmp_path, script, json.dumps(tool))) as client,
        pytest.raises(MCPProtocolError, match="Invalid MCP tool definition"),
    ):
        client.list_tools()
