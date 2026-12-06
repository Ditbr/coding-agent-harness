"""Offline tests for runtime and ACI branches using synthetic inputs."""

import ast
import io
import json
import runpy
import struct
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from harness.runtime import search
from harness.runtime.docker_exec import exec_output, open_exec_client
from harness.runtime.local import LocalWorkspaceRuntime
from harness.tools.aci import build_default_tool_registry


def _search_script():
    return Path(search.__file__)


def test_search_script_keeps_python39_syntax():
    script = _search_script()
    ast.parse(script.read_text(encoding="utf-8"), filename=str(script), feature_version=(3, 9))


def test_search_script_counts_all_matches_and_caps_excerpts(tmp_path, monkeypatch, capsys):
    (tmp_path / "notes.txt").write_text("  [sample]\n[second]\nno matches here\n", encoding="utf-8")
    (tmp_path / "binary.txt").write_bytes(b"\xff[ignored]\n")
    (tmp_path / "skip.md").write_text("[ignored]\n", encoding="utf-8")
    script = _search_script()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", [str(script), "[", ".", "*.txt", "1"])

    runpy.run_path(str(script), run_name="__main__")

    assert json.loads(capsys.readouterr().out) == [2, {"notes.txt": 2}, {"notes.txt": [[1, "[sample]"]]}]


@pytest.mark.parametrize(
    ("path", "message"),
    [("/", "Expected a repository-relative path"), ("..", "Path escapes the repository")],
)
def test_search_script_rejects_invalid_workspace_path(tmp_path, monkeypatch, capsys, path, message):
    script = _search_script()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", [str(script), "sample", path, "", "10"])

    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(script), run_name="__main__")

    assert exc.value.code == message
    assert capsys.readouterr().out == ""


def _frame(channel, payload):
    return struct.pack(">BxxxI", channel, len(payload)) + payload


def _exec_client(*, payload=b"", exit_code=0):
    stream = Mock(spec=["recv", "settimeout", "close"])
    stream.recv.side_effect = io.BytesIO(payload).read
    client = Mock(spec=["exec_start", "exec_inspect"])
    client.exec_start.return_value = stream
    client.exec_inspect.return_value = {"ExitCode": exit_code}
    return client, stream


def test_docker_exec_reads_buffered_stdout_and_stderr():
    client, stream = _exec_client(exit_code=3)
    response = Mock()
    response.raw._fp.fp = io.BytesIO(_frame(1, b"normal\n") + _frame(2, b"diagnostic\n"))
    stream._response = response

    assert exec_output(client, "synthetic-exec", 1, time.monotonic() + 10) == (
        "normal\n", "diagnostic\n", 3,
    )
    client.exec_start.assert_called_once_with("synthetic-exec", socket=True)
    client.exec_inspect.assert_called_once_with("synthetic-exec")
    stream.recv.assert_not_called()
    stream.close.assert_called_once()
    response.close.assert_called_once()


@pytest.mark.parametrize(
    ("payload", "exit_code", "message"),
    [
        (b"abc", 0, "Incomplete Docker exec output frame"),
        (_frame(2, b"text")[:-1], 0, "Invalid Docker exec output frame"),
        (_frame(1, b"done"), None, "Docker exec exited without a status"),
    ],
)
def test_docker_exec_reports_incomplete_output_and_closes_stream(payload, exit_code, message):
    client, stream = _exec_client(payload=payload, exit_code=exit_code)

    with pytest.raises(RuntimeError, match=message):
        exec_output(client, "synthetic-exec", 1, time.monotonic() + 10)

    stream.close.assert_called_once()
    assert client.exec_inspect.called is (exit_code is None)


def test_docker_exec_timeout_preserves_output_already_read():
    client, stream = _exec_client()
    stream.recv.side_effect = [
        _frame(1, b"partial")[:8], b"partial", TimeoutError("synthetic read timeout"),
    ]

    with pytest.raises(subprocess.TimeoutExpired) as exc:
        exec_output(client, "synthetic-exec", 1, time.monotonic() + 10)

    assert exc.value.stdout == b"partial"
    assert exc.value.stderr == b""
    assert exc.value.timeout == 11
    stream.close.assert_called_once()
    client.exec_inspect.assert_not_called()


@pytest.mark.parametrize(
    ("context", "use_sdk"),
    [
        ({"Endpoints": {"docker": {"Host": "unix:///synthetic/docker.sock"}}}, True),
        ({"TLSMaterial": {"docker": ["certificate.pem"]}}, False),
        ({"Endpoints": {"docker": {"Host": "ssh://docker.example.invalid"}}}, False),
        ({}, False),
    ],
)
def test_docker_exec_client_selects_supported_context(monkeypatch, context, use_sdk):
    env = {"DOCKER_CONTEXT": "synthetic"}
    monkeypatch.setattr("harness.runtime.docker_exec.docker_environment", lambda: env)
    inspect_context = Mock(return_value=json.dumps(context))
    monkeypatch.setattr("harness.runtime.docker_exec.subprocess.check_output", inspect_context)
    factory = Mock()
    monkeypatch.setitem(sys.modules, "docker", SimpleNamespace(APIClient=factory))

    client = open_exec_client()

    inspect_context.assert_called_once_with(
        ["docker", "context", "inspect", "--format", "{{json .}}"],
        env=env, text=True, stderr=subprocess.DEVNULL, timeout=5,
    )
    if use_sdk:
        factory.assert_called_once_with(
            base_url="unix:///synthetic/docker.sock", version="1.44", timeout=10,
        )
        assert client is factory.return_value
        assert client.trust_env is False
    else:
        assert client is None
        factory.assert_not_called()


def test_aci_search_handles_empty_missing_and_large_results(tmp_path):
    runtime = LocalWorkspaceRuntime(tmp_path)
    runtime.write_file("many.txt", "sample\n" * 41)
    runtime.write_file("one.txt", "sample\n")
    tools = build_default_tool_registry(runtime)

    empty = tools.execute("search_code", {"query": "  "})
    missing = tools.execute("search_code", {"query": "absent"})
    large = tools.execute("search_code", {"query": "sample"})

    assert empty.status == "error"
    assert empty.content == "Query must not be empty."
    assert missing.status == "ok"
    assert "No matches found" in missing.content
    assert large.status == "ok"
    assert large.truncated
    assert "42 matches across 2 files" in large.content
    assert large.content.splitlines()[1:] == ["- many.txt (41 matches)", "- one.txt (1 matches)"]


@pytest.mark.parametrize(
    ("original", "old_str", "message"),
    [
        ("count = 1\ncount = 1\n", "count = 1", "matched 2 locations"),
        ("count = 1  \ncount = 1 \n", "count = 1\n", "whitespace-tolerant match found 2"),
        ("count = 1\n", "count = 2", "Similar text was found near lines 1"),
    ],
)
def test_aci_rejected_edits_preserve_the_file(tmp_path, original, old_str, message):
    runtime = LocalWorkspaceRuntime(tmp_path)
    runtime.write_file("sample.py", original)
    tools = build_default_tool_registry(runtime)

    result = tools.execute("edit_file", {"path": "sample.py", "old_str": old_str, "new_str": "count = 3"})

    assert result.status == "error"
    assert message in result.content
    assert runtime.read_file("sample.py") == original
