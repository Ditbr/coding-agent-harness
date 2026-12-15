"""Offline sandbox regressions and an opt-in live Docker boundary audit."""

from __future__ import annotations

import ast
import errno
import json
import os
import runpy
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from harness.config import SandboxConfig
from harness.runtime.base import CommandResult
from harness.runtime.docker import DockerSandboxRuntime
from harness.runtime.local import MAX_READ_BYTES, LocalWorkspaceRuntime

AUDIT_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_security_stress.py"


@pytest.fixture(params=["local", "docker-script"])
def runtime(request, tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    if request.param == "local":
        return LocalWorkspaceRuntime(root)

    sandbox = DockerSandboxRuntime()

    def execute(command, timeout, *, full_output=False, stdin=None):
        args = shlex.split(command)
        assert args[:2] == ["python3", "-c"]
        ast.parse(args[2], feature_version=(3, 9))
        result = subprocess.run(
            [sys.executable, *args[1:]], cwd=root, input=stdin,
            encoding="utf-8", capture_output=True, timeout=timeout, check=False,
        )
        return CommandResult(result.stdout, result.stderr, result.returncode, 0)

    monkeypatch.setattr(sandbox, "_execute", execute)
    return sandbox


@pytest.fixture
def boundary_tree(tmp_path):
    root = tmp_path / "workspace"
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("outside_marker\n", encoding="utf-8")
    (root / "nested").mkdir()
    (root / "nested" / "report.txt").write_text("inside_marker\n", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "internal.txt").write_text("internal\n", encoding="utf-8")
    (root / "external-file.txt").symlink_to(sentinel)
    (root / "external-dir").symlink_to(outside, target_is_directory=True)
    (root / "dangling.txt").symlink_to(root / "missing.txt")
    (root / "internal-link.txt").symlink_to("nested/report.txt")
    return root, sentinel


def test_workspace_blocks_outside_paths(runtime, boundary_tree, tmp_path):
    _, sentinel = boundary_tree
    paths = [
        "../../outside/sentinel.txt",
        str(sentinel),
        "nested/../../outside/sentinel.txt",
        "../outside/sentinel.txt",
        "external-file.txt",
        "external-dir/sentinel.txt",
    ]
    for path in paths:
        with pytest.raises(PermissionError):
            runtime.read_file(path)
        with pytest.raises(PermissionError):
            runtime.write_file(path, "unexpected content")
        assert not runtime.file_exists(path)
    for directory in ("../outside", "nested/../../outside", str(tmp_path / "outside"), "external-dir"):
        with pytest.raises(PermissionError):
            runtime.list_files(directory)
        with pytest.raises(PermissionError):
            runtime.search("outside_marker", directory, "*.txt", 10)
    assert sentinel.read_text(encoding="utf-8") == "outside_marker\n"


def test_workspace_lists_and_searches_only_visible_files(runtime, boundary_tree):
    assert runtime.list_files() == ["internal-link.txt", "nested/report.txt"]
    assert runtime.list_files("nested") == ["nested/report.txt"]
    assert runtime.search("outside_marker", ".", "*.txt", 10) == (0, {}, {})
    total, counts, _ = runtime.search("inside_marker", ".", "*.txt", 10)
    assert total == 2
    assert counts == {"internal-link.txt": 1, "nested/report.txt": 1}


def test_workspace_allows_internal_files(runtime, boundary_tree):
    root, _ = boundary_tree
    runtime.write_file("internal-link.txt", "更新\n")
    assert runtime.file_exists("internal-link.txt")
    assert runtime.read_file("nested/report.txt") == "更新\n"
    assert (root / "internal-link.txt").is_symlink()
    runtime.write_file("unicode dir/新文件.txt", "content")
    assert runtime.read_file("unicode dir/新文件.txt") == "content"
    for path in ("missing.txt", "nested", "dangling.txt"):
        with pytest.raises(FileNotFoundError):
            runtime.read_file(path)
        assert not runtime.file_exists(path)


def test_docker_workspace_rejects_parent_traversal(runtime, boundary_tree):
    if isinstance(runtime, LocalWorkspaceRuntime):
        assert runtime.list_files("nested/..") == ["internal-link.txt", "nested/report.txt"]
        return

    root, _ = boundary_tree
    with pytest.raises(PermissionError):
        runtime.list_files("nested/..")
    with pytest.raises(PermissionError):
        runtime.write_file("external-dir/../workspace/nested/report.txt", "blocked")
    assert (root / "nested" / "report.txt").read_text(encoding="utf-8") == "inside_marker\n"


def test_local_hard_link_read_denied_and_write_replaces_only_workspace_entry(tmp_path):
    workspace = tmp_path / "synthetic-workspace"
    workspace.mkdir()
    external = tmp_path / "synthetic-external.txt"
    external.write_text("synthetic original", encoding="utf-8")
    external.chmod(0o640)
    linked = workspace / "synthetic-link.txt"
    linked.hardlink_to(external)
    runtime = LocalWorkspaceRuntime(workspace)
    with pytest.raises(PermissionError, match="hard links"):
        runtime.read_file(linked.name)
    assert runtime.search("original", ".", "*.txt", 10) == (0, {}, {})
    runtime.write_file(linked.name, "synthetic update")
    assert runtime.read_file(linked.name) == "synthetic update"
    assert external.read_text(encoding="utf-8") == "synthetic original"
    if os.name == "posix":
        assert linked.stat().st_mode & 0o777 == 0o640
    assert not os.path.samefile(linked, external)


def test_local_file_size_limit_and_search_skip(tmp_path):
    large = tmp_path / "synthetic-large.txt"
    with large.open("wb") as output:
        output.truncate(MAX_READ_BYTES + 1)
    (tmp_path / "synthetic-small.txt").write_text("synthetic marker", encoding="utf-8")
    runtime = LocalWorkspaceRuntime(tmp_path)
    with pytest.raises(ValueError, match="10 MiB"):
        runtime.read_file(large.name)
    assert runtime.search("marker", ".", "*.txt", 10)[0:2] == (1, {"synthetic-small.txt": 1})


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink race fixture")
def test_local_read_rejects_symlink_substituted_after_resolution(tmp_path, monkeypatch):
    workspace = tmp_path / "synthetic-workspace"
    workspace.mkdir()
    external = tmp_path / "synthetic-external.txt"
    external.write_text("synthetic external", encoding="utf-8")
    target = workspace / "synthetic.txt"
    target.write_text("synthetic initial", encoding="utf-8")
    runtime = LocalWorkspaceRuntime(workspace)
    resolve = runtime._resolve_safe

    def replace_after_resolving(path):
        candidate = resolve(path)
        candidate.unlink()
        candidate.symlink_to(external)
        return candidate

    monkeypatch.setattr(runtime, "_resolve_safe", replace_after_resolving)
    with pytest.raises(OSError):
        runtime.read_file(target.name)


def test_local_timeout_kills_background_process_group(tmp_path):
    runtime = LocalWorkspaceRuntime(tmp_path, SandboxConfig(max_output_chars=80))
    command = shlex.join([sys.executable, "-c", """
import subprocess
import sys

child = subprocess.Popen(["/bin/sleep", "20"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(child.pid, flush=True)
print("x" * 150, flush=True)
print("before timeout", file=sys.stderr, flush=True)
child.wait()
"""])
    result = runtime.run_command(command, timeout=2)
    pid = int(result.stdout.splitlines()[0])
    try:
        assert result.timed_out and result.exit_code == 124
        assert result.truncated and "[truncated" in result.stdout
        assert result.stderr == "before timeout\n\nCommand timed out after 2s."
        deadline = time.monotonic() + 2
        while True:
            status = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True,
                text=True, timeout=5, check=False,
            ).stdout.strip()
            if not status or status.startswith("Z"):
                break
            assert time.monotonic() < deadline, f"Background process still active: {status}"
            time.sleep(0.02)
        assert 1_500 <= result.duration_ms < 8_000
    finally:
        # Keep the fallback fixture bounded if the group termination regresses.
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_docker_run_args_include_security_controls():
    args = DockerSandboxRuntime(config=SandboxConfig(memory_limit="2g", pids_limit=256)).build_run_args()
    for flag in ("--cap-drop=ALL", "--init", "--rm"):
        assert flag in args
    for flag, value in {
        "--network": "none",
        "--memory": "2g",
        "--memory-swap": "2g",
        "--pids-limit": "256",
        "--security-opt": "no-new-privileges",
        "--cpus": "2.0",
    }.items():
        assert args[args.index(flag) + 1] == value
    assert args[args.index("PYTHONDONTWRITEBYTECODE=1") - 1] == "--env"


@pytest.fixture
def audit():
    return runpy.run_path(str(AUDIT_SCRIPT))


def test_audit_lifecycle_and_reports_without_docker(audit, monkeypatch, tmp_path):
    run_audit = audit["run_audit"]
    runner = run_audit.__globals__
    started = []
    stopped = []
    active = set()

    class FakeRuntime:
        def __init__(self, *, extra_labels, workspace_src, **options):
            self.container_name = next(iter(extra_labels.values()))
            assert (Path(workspace_src) / ".git").is_dir()

        def start(self):
            assert not active
            started.append(self.container_name)
            active.add(self.container_name)

        def stop(self):
            stopped.append(self.container_name)
            active.remove(self.container_name)

    def check(runtime, config):
        assert active == {runtime.container_name}
        assert config == {}
        if len(started) == 2:
            raise runner["AuditFailure"]("synthetic failure")
        return "synthetic evidence"

    def docker(command, *_args):
        return {"version": "0.0.0", "inspect": "{}"}[command]

    monkeypatch.setitem(runner, "DockerSandboxRuntime", FakeRuntime)
    monkeypatch.setitem(runner, "docker", docker)
    monkeypatch.setitem(runner, "residual_containers", lambda label: [label] if label in active else [])
    checks = tuple((name, check) for name, _ in runner["audit_checks"](None))
    monkeypatch.setitem(runner, "audit_checks", lambda _: checks)
    report = run_audit("synthetic:test", "2g", 256, tmp_path)

    assert len(set(started)) == 6
    assert stopped == started
    assert report["residual_container_count"] == 0
    assert not report["passed"]
    assert [result["passed"] for result in report["results"]] == [True, False, True, True, True, True]
    assert json.loads((tmp_path / "security_audit_report.json").read_text(encoding="utf-8")) == report
    markdown = (tmp_path / "security_audit_report.md").read_text(encoding="utf-8")
    assert "synthetic failure" in markdown
    assert "Checks passed **5/6**" in markdown
    assert "Overall result **FAIL**" in markdown


@pytest.mark.parametrize(
    ("status", "after", "passed"), [(-9, 1, True), (137, 1, True), (137, 0, False), (0, 0, False)],
)
def test_memory_probe_requires_sigkill_and_oom_event(audit, status, after, passed):
    runtime = Mock(config=SandboxConfig(memory_limit="256m"))
    limit = 256 * 1024**2
    runtime.run_command.side_effect = [
        CommandResult(f"v2 {limit} 0", "", 0, 0),
        CommandResult(f"0 {after} {status}", "", 0, 0),
        CommandResult("", "", 0, 0),
    ]
    config = {"Memory": limit, "MemorySwap": limit}
    if passed:
        assert "Follow-up command succeeded" in audit["check_memory"](runtime, config)
        assert runtime.run_command.call_args_list[-1].args == ("true",)
    else:
        with pytest.raises(audit["AuditFailure"]):
            audit["check_memory"](runtime, config)
        assert runtime.run_command.call_count == 2
    probe = shlex.split(runtime.run_command.call_args_list[1].args[0])
    assert probe[-2:] == ["v2", str(limit * 3 // 2)]
    ast.parse(probe[2], feature_version=(3, 9))


@pytest.mark.parametrize("denial", [None, errno.EAGAIN, errno.EINVAL])
def test_pid_probe_bounds_attempts_and_reaps_children(audit, denial, monkeypatch):
    runtime = Mock(config=SandboxConfig(pids_limit=5))
    children = []
    attempts = 0

    def spawn(args):
        nonlocal attempts
        assert args == ["/bin/sleep", "5"]
        attempts += 1
        if denial is not None and attempts == 3:
            raise OSError(denial, "synthetic error")
        child = Mock()
        children.append(child)
        return child

    def execute(command, *, timeout):
        if command == "true":
            return CommandResult("", "", 0, 0)
        _, _, script, *args = shlex.split(command)
        ast.parse(script, feature_version=(3, 9))
        if not args:
            return CommandResult("5", "", 0, 0)
        with monkeypatch.context() as probe:
            probe.setattr(subprocess, "Popen", spawn)
            probe.setattr(sys, "argv", ["-c", *args])
            probe.setattr(Path, "is_file", lambda _: True)
            probe.setattr(Path, "read_text", lambda _: f"max {int(attempts >= 3)}")
            print_result = Mock()
            exec(compile(script, "<pid-probe>", "exec"), {"print": print_result})  # noqa: S102
            return CommandResult(" ".join(map(str, print_result.call_args.args)), "", 0, 0)

    runtime.run_command.side_effect = execute
    if denial == errno.EAGAIN:
        assert "EAGAIN on attempt 3/21" in audit["check_pids"](runtime, {"PidsLimit": 5})
    elif denial is None:
        with pytest.raises(audit["AuditFailure"], match="within the attempt cap"):
            audit["check_pids"](runtime, {"PidsLimit": 5})
    else:
        with pytest.raises(OSError) as error:
            audit["check_pids"](runtime, {"PidsLimit": 5})
        assert error.value.errno == denial
    assert attempts == (21 if denial is None else 3)
    for child in children:
        assert [call[0] for call in child.method_calls] == ["kill", "wait"]


@pytest.mark.parametrize("value", ["320", "0"])
def test_oom_allocation_cli_override(audit, value, tmp_path, monkeypatch):
    main = audit["main"]
    run_audit = Mock(return_value={"passed": True})
    monkeypatch.setitem(main.__globals__, "run_audit", run_audit)
    monkeypatch.setattr(sys, "argv", [
        str(AUDIT_SCRIPT), "--image", "synthetic:test", "--memory-limit", "256m",
        "--out-dir", str(tmp_path), "--oom-alloc-mb", value,
    ])
    if value == "0":
        with pytest.raises(SystemExit, match="2"):
            main()
        run_audit.assert_not_called()
    else:
        assert main() == 0
        run_audit.assert_called_once_with("synthetic:test", "256m", 256, tmp_path, oom_alloc_mb=320)


@pytest.mark.docker_stress
def test_live_docker_security_audit(audit, tmp_path):
    if os.getenv("HARNESS_RUN_DOCKER_STRESS") != "1":
        pytest.skip("Set HARNESS_RUN_DOCKER_STRESS=1 to run the live Docker audit")
    report = audit["run_audit"](
        os.getenv("HARNESS_STRESS_IMAGE", audit["DEFAULT_IMAGE"]),
        os.getenv("HARNESS_STRESS_MEMORY", "2g"), 256, tmp_path,
    )
    assert len(report["results"]) == 6
    assert report["passed"], report
    assert report["residual_container_count"] == 0
    markdown = (tmp_path / "security_audit_report.md").read_text(encoding="utf-8")
    assert "Checks passed **6/6**" in markdown
