"""Tests for DockerSandboxRuntime startup health probe and exponential backoff retries."""

import subprocess
import tarfile
from unittest.mock import Mock

import pytest

from harness.runtime.docker import DockerSandboxRuntime


def _proc(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["docker"], returncode=returncode, stdout=stdout, stderr=stderr)


def test_docker_run_disables_python_bytecode_writes():
    args = DockerSandboxRuntime().build_run_args()
    setting = args.index("PYTHONDONTWRITEBYTECODE=1")
    assert args[setting - 1] == "--env"


def test_docker_git_diff_excludes_caches_without_gitignore(monkeypatch, tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    (tmp_path / "value.py").write_text("value = 1\n")
    git("add", "value.py")
    rt = DockerSandboxRuntime()
    monkeypatch.setattr(rt, "_patch_base", git("write-tree"))
    (tmp_path / "value.py").write_text("value = 2\n")
    (tmp_path / "new.py").write_text("new_value = 3\n")
    for name in (
        "__pycache__/root.data", "pkg/sub/__pycache__/nested.data", "standalone.pyc",
        "pkg/standalone.pyo", ".pytest_cache/v/cache/nodeids", "pkg/.pytest_cache/data",
        "pkg/.ruff_cache/data", "pkg/sub/.mypy_cache/data",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x00cache")

    def run_diff(command, *, retry_timeout):
        assert retry_timeout
        return subprocess.check_output(["sh", "-c", command], cwd=tmp_path / "pkg", text=True)

    monkeypatch.setattr(rt, "_checked_command", run_diff)
    diff = rt.git_diff()
    assert [line for line in diff.splitlines() if line.startswith("diff --git ")] == [
        "diff --git a/new.py b/new.py",
        "diff --git a/value.py b/value.py",
    ]
    assert git("ls-files") == "value.py"
    assert "+value = 2" in diff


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


def test_workspace_src_and_host_mount_are_mutually_exclusive():
    with pytest.raises(ValueError, match="Specify at most one of host_mount and workspace_src"):
        DockerSandboxRuntime(host_mount="/mount", workspace_src="/source")


def test_workspace_copy_precedes_git_checks_and_uses_docker_context(monkeypatch):
    calls = Mock()
    calls.run.side_effect = [_proc(0, stdout="cid\n"), _proc(0)]
    calls.checked.side_effect = ["", "", "", "abc\n\nbaseline\n"]
    env = {"DOCKER_CONTEXT": "win-docker"}
    monkeypatch.setattr("harness.runtime.docker.docker_environment", lambda: env)
    monkeypatch.setattr("harness.runtime.docker.open_exec_client", calls.open_client)
    monkeypatch.setattr("harness.runtime.docker.subprocess.run", calls.run)
    rt = DockerSandboxRuntime(workspace_src="/local workspace", workdir="/new work", base_commit="abc")
    monkeypatch.setattr(rt, "_checked_command", calls.checked)

    rt.start()

    assert "-v" not in calls.run.call_args_list[0].args[0]
    assert calls.run.call_args.args[0] == ["docker", "cp", "/local workspace/.", "cid:/new work"]
    assert calls.run.call_args.kwargs["env"] == env
    assert [call[0] for call in calls.mock_calls] == [
        "run", "open_client", "checked", "run", "checked", "checked", "checked",
    ]
    assert calls.checked.call_args_list[0].args[0] == "rm -rf '/new work' && mkdir -p '/new work'"
    assert "safe.directory" in calls.checked.call_args_list[2].args[0]
    assert calls.checked.call_args_list[3].args[0].startswith("git log")


def test_workspace_copy_retries_with_container_ownership(monkeypatch, tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n")

    def copy_archive(args, *, stdin, **kwargs):
        assert args == ["docker", "cp", "-", "cid:/testbed"]
        with tarfile.open(fileobj=stdin, mode="r") as tar:
            head = tar.getmember("./.git/HEAD")
            assert (head.uid, head.gid) == (123, 456)
            assert tar.extractfile(head).read() == b"ref: refs/heads/main\n"

    def run(args, **kwargs):
        if args[1] == "run":
            return _proc(0, stdout="cid\n")
        if args[2] == "-":
            copy_archive(args, **kwargs)
        return _proc(0)

    monkeypatch.setattr("harness.runtime.docker.open_exec_client", lambda: None)
    monkeypatch.setattr("harness.runtime.docker.subprocess.run", run)
    rt = DockerSandboxRuntime(workspace_src=str(tmp_path))
    checked = Mock(side_effect=["", "./.git\n", "123\n456\n", "", ""])
    monkeypatch.setattr(rt, "_checked_command", checked)

    rt.start()

    assert checked.call_args_list[1] == checked.call_args_list[3]
    assert checked.call_args_list[2].args[0] == "id -u && id -g"


@pytest.mark.parametrize("workdir", ["/", "//.", "/testbed/..", "relative"])
def test_workspace_copy_rejects_unsafe_workdir_and_removes_container(monkeypatch, workdir):
    run = Mock(side_effect=[_proc(0, stdout="cid\n"), _proc(0)])
    client = Mock()
    monkeypatch.setattr("harness.runtime.docker.open_exec_client", lambda: client)
    monkeypatch.setattr("harness.runtime.docker.subprocess.run", run)
    rt = DockerSandboxRuntime(workspace_src="/source", workdir=workdir)
    checked = Mock()
    monkeypatch.setattr(rt, "_checked_command", checked)

    with pytest.raises(ValueError, match="absolute, non-root workdir"):
        rt.start()

    checked.assert_not_called()
    assert run.call_count == 2
    assert run.call_args.args[0] == ["docker", "rm", "-f", "cid"]
    client.close.assert_called_once()
    assert rt._container_id is None


@pytest.mark.parametrize(
    ("failure", "message"),
    [(_proc(1, stderr="copy failed"), "copy failed"),
     (subprocess.TimeoutExpired("docker cp", 40), "workspace copy timed out")],
)
def test_workspace_copy_failure_removes_container(monkeypatch, failure, message):
    run = Mock(side_effect=[_proc(0, stdout="cid\n"), failure, _proc(0)])
    client = Mock()
    monkeypatch.setattr("harness.runtime.docker.open_exec_client", lambda: client)
    monkeypatch.setattr("harness.runtime.docker.subprocess.run", run)
    rt = DockerSandboxRuntime(workspace_src="/source")
    checked = Mock()
    monkeypatch.setattr(rt, "_checked_command", checked)

    with pytest.raises(RuntimeError, match=message):
        rt.start()

    checked.assert_called_once_with("rm -rf /testbed && mkdir -p /testbed")
    assert run.call_args.args[0] == ["docker", "rm", "-f", "cid"]
    client.close.assert_called_once()
    assert rt._container_id is None
