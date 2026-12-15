"""Exercise Windows runtime branches without changing the test host's platform."""

import os
import stat
import subprocess
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from harness.config import SandboxConfig
from harness.desktop import service
from harness.runtime import local


@pytest.fixture
def windows(monkeypatch):
    windows_os = SimpleNamespace(**vars(os))
    windows_os.name = "nt"
    windows_os.path = SimpleNamespace(**vars(os.path))
    windows_os.supports_dir_fd = set()
    monkeypatch.setattr(local, "os", windows_os)
    monkeypatch.setattr(service, "os", windows_os)
    return windows_os


@pytest.mark.parametrize(("available", "comspec", "pipefail", "prefix"), [
    ({"bash": "Git Bash", "pwsh": "PowerShell"}, None, True, ["Git Bash", "-o", "pipefail", "-c"]),
    ({"bash": "Git Bash"}, None, False, ["Git Bash", "-c"]),
    ({"pwsh": "pwsh", "powershell": "powershell"}, None, True,
     ["pwsh", "-NoProfile", "-NonInteractive", "-Command"]),
    ({"powershell": "powershell"}, None, True, ["powershell", "-NoProfile", "-NonInteractive", "-Command"]),
    ({}, "custom-cmd.exe", True, ["custom-cmd.exe", "/d", "/s", "/c"]),
    ({}, None, True, ["cmd.exe", "/d", "/s", "/c"]),
])
def test_windows_shell_fallbacks(windows, monkeypatch, available, comspec, pipefail, prefix):
    monkeypatch.setattr(local.shutil, "which", available.get)
    windows.environ = {"COMSPEC": comspec} if comspec else {}
    command = 'echo "中文 and spaces"'
    assert local._resolve_shell_argv(command, pipefail=pipefail) == [*prefix, command]


def test_posix_shell_login_modes(windows):
    windows.name = "posix"
    assert local._resolve_shell_argv("echo ok", pipefail=True) == ["bash", "-o", "pipefail", "-lc", "echo ok"]
    assert local._resolve_shell_argv("echo ok", pipefail=False, login=False) == ["bash", "-c", "echo ok"]


@pytest.mark.parametrize("failure", [None, OSError(), subprocess.TimeoutExpired("taskkill.exe", 5),
                                     subprocess.CalledProcessError(1, "taskkill.exe")])
def test_windows_terminate_process_tree(windows, monkeypatch, failure):
    run = Mock(side_effect=failure)
    monkeypatch.setattr(local.subprocess, "run", run)
    process = Mock(pid=4321)

    local._terminate_process_tree(process)

    run.assert_called_once_with(
        ["taskkill.exe", "/PID", "4321", "/T", "/F"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=5, check=True,
    )
    assert process.kill.call_count == int(failure is not None)


@pytest.mark.parametrize("failure", ["none", "wait", "taskkill"])
def test_windows_stop_process_group_escalates(windows, monkeypatch, failure):
    taskkill_error = subprocess.CalledProcessError(1, "taskkill.exe")
    run = Mock(side_effect=[taskkill_error, taskkill_error] if failure == "taskkill" else None)
    monkeypatch.setattr(local.subprocess, "run", run)
    process = Mock(pid=4321)
    if failure == "wait":
        process.wait.side_effect = [subprocess.TimeoutExpired("fixture", 0.25), 0]

    service._stop_process_group(process)

    args = [entry.args[0] for entry in run.call_args_list]
    graceful = ["taskkill.exe", "/PID", "4321", "/T"]
    assert args == ([graceful] if failure == "none" else [graceful, [*graceful, "/F"]])
    assert process.kill.call_count == int(failure == "taskkill")
    expected_waits = {"none": [call(timeout=0.25)], "wait": [call(timeout=0.25), call()], "taskkill": [call()]}
    assert process.wait.call_args_list == expected_waits[failure]


@pytest.mark.parametrize("solve", [False, True])
@pytest.mark.parametrize("failure", ["timeout", "exception"])
def test_windows_runtimes_create_and_reap_process_group(windows, tmp_path, monkeypatch, solve, failure):
    windows.environ = {"BASH_ENV": "startup.sh"}
    monkeypatch.setattr(local.shutil, "which", lambda name: "fixture-bash.exe" if name == "bash" else None)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False)
    run = Mock()
    monkeypatch.setattr(subprocess, "run", run)
    process = Mock(pid=4321)
    command = 'echo "fixture output"'
    error = subprocess.TimeoutExpired(command, 1, output=b"fixture output") if failure == "timeout" else OSError()
    process.communicate.side_effect = error
    context = Mock()
    context.__enter__ = Mock(return_value=process)
    context.__exit__ = Mock(return_value=False)
    popen = Mock(return_value=context)
    monkeypatch.setattr(subprocess, "Popen", popen)
    if solve:
        runtime = service._SolveWorkspaceRuntime(tmp_path, SandboxConfig(), Lock(), None)
        monkeypatch.setattr(service.time, "monotonic", Mock(side_effect=[0.0, 1.0, 1.0]))
    else:
        runtime = local.LocalWorkspaceRuntime(tmp_path)

    if failure == "timeout":
        result = runtime.run_command(command, timeout=1)
        assert result.timed_out and result.exit_code == 124
        assert result.stdout == "fixture output"
    else:
        with pytest.raises(OSError):
            runtime.run_command(command, timeout=1)

    assert popen.call_args.args[0] == ["fixture-bash.exe", "-o", "pipefail", "-c", command]
    assert popen.call_args.kwargs["creationflags"] == 512
    assert popen.call_args.kwargs["start_new_session"] is False
    if solve:
        assert "BASH_ENV" not in popen.call_args.kwargs["env"]
    assert run.call_args.args[0] == ["taskkill.exe", "/PID", "4321", "/T", "/F"]
    process.wait.assert_called_once_with()


@pytest.mark.parametrize("missing", ["O_NOFOLLOW", "dir_fd"])
def test_fallback_opens_regular_file_and_rejects_symlink_and_junction(windows, tmp_path, missing):
    root = tmp_path.resolve()
    directory = root / "正常 directory"
    directory.mkdir()
    regular = directory / "file.txt"
    regular.write_bytes(b"fixture")
    windows.open = os.open
    if missing == "O_NOFOLLOW":
        vars(windows).pop("O_NOFOLLOW", None)
        windows.supports_dir_fd = {os.open}

    fd = local._open_without_symlinks(regular, root=root)
    with os.fdopen(fd, "rb") as source:
        assert source.read() == b"fixture"

    windows.path.isjunction = lambda path: path == directory
    with pytest.raises(PermissionError, match="junctions"):
        local._open_without_symlinks(regular, root=root)
    windows.path.isjunction = lambda path: False

    link = root / "linked-directory"
    try:
        link.symlink_to(directory, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable")
    with pytest.raises(PermissionError, match="Symbolic links"):
        local._open_without_symlinks(link / "file.txt", root=root)


def test_fallback_rejects_reparse_attributes_without_isjunction(windows, tmp_path, monkeypatch):
    root = tmp_path.resolve()
    directory = root / "junction"
    directory.mkdir()
    vars(windows.path).pop("isjunction", None)
    lstat = type(directory).lstat

    def reparse_stat(path):
        if path == directory:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return lstat(path)

    monkeypatch.setattr(type(directory), "lstat", reparse_stat)
    with pytest.raises(PermissionError, match="reparse points"):
        local._open_without_symlinks(directory / "file.txt", root=root)
    with pytest.raises(PermissionError, match="escapes workspace root"):
        local._open_without_symlinks(root / ".." / "file.txt", root=root)


def test_windows_terminal_argv_rejects_even_when_a_shell_is_available(windows, tmp_path, monkeypatch):
    which = Mock(return_value="fixture-bwrap")
    monkeypatch.setattr(service.shutil, "which", which)
    with pytest.raises(ValueError, match="Terminal workspace sandbox is unavailable"):
        service._terminal_argv(tmp_path, tmp_path, "echo fixture")
    which.assert_not_called()


def test_windows_studio_files_list_search_read_write_mkdir_rename_and_delete(windows, tmp_path, monkeypatch):
    studio = service.DesktopStudioService(tmp_path, load_workspace_dotenv=False)
    try:
        assert studio.create_directory("synthetic/nested") == {"path": "synthetic/nested"}
        assert studio.create_directory("synthetic/nested") == {"path": "synthetic/nested"}
        path = "synthetic/nested/synthetic.txt"
        assert studio.write_file(path, "synthetic 演示\n")["size"] == len("synthetic 演示\n".encode())
        assert studio.read_file(path)["content"] == "synthetic 演示\n"
        assert studio.write_file(path, "synthetic replaced\n")["size"] == 19
        listing = studio.list_files("synthetic/nested")
        assert listing["parent"] == "synthetic"
        assert [entry["path"] for entry in listing["entries"]] == [path]
        matches = studio.list_files("synthetic/nested", query="SYNTHETIC.TXT")
        assert [entry["path"] for entry in matches["entries"]] == [path]
        dest = "synthetic/renamed.txt"
        studio.write_file(dest, "synthetic existing")
        with pytest.raises(ValueError, match="already exists"):
            studio.rename_path(path, dest)
        assert studio.read_file(dest)["content"] == "synthetic existing"
        assert studio.delete_path(dest) == {"deleted": dest}
        assert studio.rename_path(path, dest) == {"path": dest}
        assert studio.read_file(dest)["content"] == "synthetic replaced\n"
        assert not (tmp_path / path).exists()

        with monkeypatch.context() as patch:
            def fail_replace(*_args, **_kwargs):
                raise OSError("synthetic replace failure")

            patch.setattr(windows, "replace", fail_replace)
            with pytest.raises(ValueError, match="Unable to access"):
                studio.write_file(dest, "synthetic partial update")
        assert studio.read_file(dest)["content"] == "synthetic replaced\n"
        assert not list(tmp_path.rglob(".harness-write-*"))
        assert studio.delete_path("synthetic") == {"deleted": "synthetic"}
        assert studio.list_files()["entries"] == []
    finally:
        studio.shutdown()


@pytest.mark.parametrize("junction", [True, False])
def test_windows_studio_files_reject_reparse_points_and_protected_descendants(windows, tmp_path, monkeypatch, junction):
    root = tmp_path / "synthetic-workspace"
    root.mkdir()
    studio = service.DesktopStudioService(root, load_workspace_dotenv=False, settings_path=root / "settings.json")
    subdir = root / "synthetic-tree"
    reparse = subdir / "synthetic-reparse"
    reparse.mkdir(parents=True)
    untouched = reparse / "synthetic-inside.txt"
    untouched.write_text("synthetic content", encoding="utf-8")
    regular = subdir / "synthetic.txt"
    regular.write_text("synthetic regular", encoding="utf-8")
    private = subdir / ".EnV.synthetic"
    private.write_text("synthetic private fixture", encoding="utf-8")
    upgrade = root / "upgrade-backups"
    upgrade.mkdir()
    hardlink = root / "synthetic-hardlink.txt"
    hardlink.hardlink_to(untouched)
    if junction:
        windows.path.isjunction = lambda path: path == reparse
    else:
        windows.path.isjunction = lambda _path: False
        original_lstat = type(reparse).lstat

        def tagged_lstat(path, *args, **kwargs):
            if path == reparse:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original_lstat(path, *args, **kwargs)

        monkeypatch.setattr(type(reparse), "lstat", tagged_lstat)
    try:
        names = {entry["name"] for entry in studio.list_files()["entries"]}
        assert "synthetic-tree" in names and not {hardlink.name, upgrade.name} & names
        entries = studio.list_files(query="synthetic")["entries"]
        assert {entry["path"] for entry in entries} == {"synthetic-tree", "synthetic-tree/synthetic.txt"}
        over_limit = root / "synthetic-oversized.txt"
        with over_limit.open("wb") as output:
            output.truncate(512 * 1024 + 1)
        with pytest.raises(ValueError, match="512 KiB"):
            studio.read_file(over_limit.name)
        with pytest.raises(ValueError, match="512 KiB"):
            studio.write_file("synthetic-oversized-write.txt", "x" * (512 * 1024 + 1))
        for path in (untouched.relative_to(root).as_posix(), hardlink.name, private.relative_to(root).as_posix(),
                     "upgrade-backups/synthetic.txt", "synthetic-tree/.EnV.synthetic.", "synthetic.txt:stream", "NUL"):
            with pytest.raises(ValueError):
                studio.read_file(path)
            with pytest.raises(ValueError):
                studio.write_file(path, "synthetic blocked write")
        for action in (
            lambda: studio.list_files(reparse.relative_to(root).as_posix()),
            lambda: studio.create_directory("synthetic-tree/synthetic-reparse/new"),
            lambda: studio.create_directory("synthetic-tree/.env/new"),
            lambda: studio.rename_path("synthetic-tree", "synthetic-moved"),
            lambda: studio.rename_path("synthetic-tree/synthetic.txt", ".env"),
            lambda: studio.delete_path("synthetic-tree"),
            lambda: studio.delete_path(hardlink.name),
        ):
            with pytest.raises(ValueError):
                action()
        assert untouched.read_text(encoding="utf-8") == "synthetic content"
        assert regular.read_text(encoding="utf-8") == "synthetic regular"
        assert private.exists()
    finally:
        studio.shutdown()
