"""Tests for DockerSandboxRuntime startup health probe and exponential backoff retries."""

import subprocess
from unittest.mock import Mock

import pytest

from harness.runtime.docker import DockerSandboxRuntime


def _proc(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["docker"], returncode=returncode, stdout=stdout, stderr=stderr)


def test_docker_start_retries_health_probe_with_exponential_backoff(monkeypatch):
    sleeps = []
    monkeypatch.setattr("harness.runtime.docker.time.sleep", sleeps.append)
    monkeypatch.setattr("harness.runtime.docker.open_exec_client", lambda: None)

    calls = [
        _proc(1, stderr="Cannot connect to the Docker daemon"),
        _proc(1, stderr="connection reset by peer"),
        _proc(0, stdout="29.9.3\n"),
        _proc(0, stdout="cid-123\n"),
    ]
    run_mock = Mock(side_effect=calls)
    monkeypatch.setattr("harness.runtime.docker.subprocess.run", run_mock)

    rt = DockerSandboxRuntime(
        image="example:latest", startup_retries=3, startup_backoff_seconds=5.0, probe_before_start=True,
    )
    monkeypatch.setattr(rt, "_checked_command", Mock(return_value=""))
    rt.start()

    assert rt._container_id == "cid-123"
    assert sleeps == [5.0, 10.0]
    assert run_mock.call_count == 4


def test_docker_start_retries_transient_docker_run_failure_and_cleans_container(monkeypatch):
    sleeps = []
    monkeypatch.setattr("harness.runtime.docker.time.sleep", sleeps.append)
    monkeypatch.setattr("harness.runtime.docker.open_exec_client", lambda: None)

    calls = [
        _proc(125, stderr="Error response from daemon: connection refused"),  # failed docker run
        _proc(0),  # docker rm -f cleanup
        _proc(0, stdout="29.9.3\n"),  # re-probe before retry
        _proc(0, stdout="cid-456\n"),  # retry docker run succeeds
    ]
    run_mock = Mock(side_effect=calls)
    monkeypatch.setattr("harness.runtime.docker.subprocess.run", run_mock)

    rt = DockerSandboxRuntime(image="example:latest", startup_retries=2, startup_backoff_seconds=2.0)
    monkeypatch.setattr(rt, "_checked_command", Mock(return_value=""))
    rt.start()

    assert rt._container_id == "cid-456"
    assert sleeps == [2.0]
    assert any(call.args[0][:3] == ["docker", "rm", "-f"] for call in run_mock.call_args_list)


def test_docker_start_fails_fast_on_non_transient_run_error(monkeypatch):
    sleeps = []
    monkeypatch.setattr("harness.runtime.docker.time.sleep", sleeps.append)
    calls = [
        _proc(125, stderr="Unable to find image 'missing:latest' locally"),
    ]
    monkeypatch.setattr("harness.runtime.docker.subprocess.run", Mock(side_effect=calls))

    rt = DockerSandboxRuntime(image="missing:latest", startup_retries=3, startup_backoff_seconds=5.0)
    with pytest.raises(RuntimeError, match="Unable to find image"):
        rt.start()
    assert sleeps == []
