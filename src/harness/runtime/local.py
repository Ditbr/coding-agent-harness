"""Local filesystem & stateless subprocess runtime for development and unit tests."""

from __future__ import annotations

import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path, PureWindowsPath
from uuid import uuid4

from harness.config import SandboxConfig
from harness.runtime.base import CommandResult, SandboxRuntime, SearchResult, truncate_head_tail
from harness.runtime.search import search_files, workspace_files

MAX_READ_BYTES = 10 * 1024 * 1024


def _valid_windows_path_part(part: str) -> bool:
    isreserved = getattr(os.path, "isreserved", None)
    return (not part.endswith((" ", ".")) and not any(c in '<>:"|?*' or ord(c) < 32 for c in part)
            and not (isreserved(part) if isreserved else PureWindowsPath(part).is_reserved()))


def _resolve_shell_argv(command: str, *, pipefail: bool, login: bool = True) -> list[str]:
    bash_options = ["-o", "pipefail"] if pipefail else []
    if os.name == "posix":
        return ["bash", *bash_options, "-lc" if login else "-c", command]
    if bash := shutil.which("bash"):
        return [bash, *bash_options, "-c", command]
    if powershell := shutil.which("pwsh") or shutil.which("powershell"):
        return [powershell, "-NoProfile", "-NonInteractive", "-Command", command]
    return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", command]


def _taskkill_process_tree(pid: int, *, force: bool) -> None:
    subprocess.run(
        ["taskkill.exe", "/PID", str(pid), "/T", *(["/F"] if force else [])],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=5, check=True,
    )


def _terminate_process_tree(process: subprocess.Popen[str] | subprocess.Popen[bytes]) -> None:
    if os.name == "posix":
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        return
    try:
        _taskkill_process_tree(process.pid, force=True)
    except (OSError, subprocess.SubprocessError):
        with suppress(ProcessLookupError):
            process.kill()


def _resolve_without_reparse_points(path: Path, root: Path) -> Path:
    try:
        parts = path.relative_to(root).parts
    except ValueError as exc:
        raise PermissionError("Path escapes workspace root") from exc
    isjunction = getattr(os.path, "isjunction", None)
    candidate = root
    for part in ("", *parts):
        if part == "..":
            candidate = candidate.parent
            if not candidate.is_relative_to(root):
                raise PermissionError("Path escapes workspace root")
        else:
            candidate /= part
        if isjunction is not None and isjunction(candidate):
            raise PermissionError("Directory junctions are not allowed in workspace paths")
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise PermissionError("Symbolic links and reparse points are not allowed in workspace paths")
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root)
    except (RuntimeError, ValueError) as exc:
        raise PermissionError("Path escapes workspace root") from exc
    return resolved


def _supports_nofollow_open() -> bool:
    return os.name == "posix" and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd


@contextmanager
def _open_directory_no_follow(path: Path, *, create: bool = False) -> Iterator[int]:
    # Open each ancestor relative to its parent without following links.
    # O_PATH, where available, also supports execute-only directories.
    directory_flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    parts = path.parts
    directory = os.open(parts[0], directory_flags)
    try:
        for part in parts[1:]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, dir_fd=directory)
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


@contextmanager
def _pin_windows_directory(path: Path, *, parent_pinned: bool = False) -> Iterator[None]:
    if sys.platform != "win32":
        yield
        return
    # Keep each directory in place during path-based Windows operations. Opening
    # the reparse point itself and excluding write/delete sharing prevents swaps.
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    with ExitStack() as stack:
        for directory in (path,) if parent_pinned else (*reversed(path.parents), path):
            before = directory.lstat()
            handle = create_file(
                str(directory), 0x80, 1, None, 3, 0x02200000, None,
            )  # FILE_READ_ATTRIBUTES, FILE_SHARE_READ, OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT
            if handle == ctypes.c_void_p(-1).value:
                raise ctypes.WinError(ctypes.get_last_error())
            stack.callback(close_handle, handle)
            current = directory.lstat()
            if (
                not stat.S_ISDIR(current.st_mode)
                or current.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not os.path.samestat(before, current)
            ):
                raise PermissionError("Workspace directory changed or is a reparse point")
        yield


def _open_without_symlinks(path: Path, *, root: Path | None = None) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if not _supports_nofollow_open():
        root = root if root is not None else Path(path.anchor)
        with _pin_windows_directory(path.parent):
            resolved = _resolve_without_reparse_points(path, root)
            before = resolved.lstat()
            if not stat.S_ISREG(before.st_mode):
                raise FileNotFoundError(path.name)
            fd = os.open(resolved, flags | getattr(os, "O_BINARY", 0))
            try:
                current = _resolve_without_reparse_points(path, root).lstat()
                opened = os.fstat(fd)
                if not os.path.samestat(before, opened) or not os.path.samestat(opened, current):
                    raise PermissionError("Workspace path changed while opening it")
            except BaseException:
                os.close(fd)
                raise
        return fd
    if hasattr(os, "O_NOFOLLOW_ANY"):
        return os.open(path, flags | os.O_NOFOLLOW_ANY)
    with _open_directory_no_follow(path.parent) as directory:
        return os.open(path.name or ".", flags | os.O_NOFOLLOW, dir_fd=directory)


def _atomic_file_write(
    path: Path | str, raw: bytes, *, mode: int, parent_fd: int | None = None,
) -> os.stat_result:
    temporary = f".harness-write-{uuid4().hex}"
    if parent_fd is None:
        temporary = os.path.join(os.path.dirname(path), temporary)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                 0o600, dir_fd=parent_fd)
    try:
        with os.fdopen(fd, "wb") as destination:
            destination.write(raw)
            destination.flush()
            if parent_fd is not None:
                os.fchmod(fd, mode)
            elif os.name != "posix" and not mode & stat.S_IWRITE:
                os.chmod(temporary, mode)
            os.fsync(fd)
            info = os.fstat(fd)
        os.replace(temporary, path, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        return info
    finally:
        with suppress(FileNotFoundError):
            if parent_fd is None and os.name != "posix" and not mode & stat.S_IWRITE:
                os.chmod(temporary, stat.S_IWRITE)
            os.unlink(temporary, dir_fd=parent_fd)


class LocalWorkspaceRuntime(SandboxRuntime):
    """Executes commands statelessly inside a local directory with path-escape protection."""

    def __init__(self, workspace_root: Path | str, config: SandboxConfig | None = None) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.config = config or SandboxConfig(backend="local")
        self._checkpoints: dict[str, tuple[str, str]] = {}
        self._patch_base: str | None = None

    def start(self) -> None:
        if not self.workspace_root.exists():
            raise FileNotFoundError(f"Workspace does not exist: {self.workspace_root}")

    def stop(self) -> None:
        return None

    def _resolve_safe(self, rel_path: str) -> Path:
        relative = Path(rel_path)
        if relative.anchor or (os.name != "posix" and any(
            part != ".." and not _valid_windows_path_part(part) for part in relative.parts
        )):
            raise PermissionError(f"Expected a workspace-relative path: {rel_path}")
        if os.name != "posix":
            return _resolve_without_reparse_points(self.workspace_root / relative, self.workspace_root)
        try:
            candidate = (self.workspace_root / relative).resolve()
            candidate.relative_to(self.workspace_root)
        except (RuntimeError, ValueError) as exc:
            raise PermissionError(f"Path escapes workspace root: {rel_path}") from exc
        return candidate

    def run_command(self, command: str, timeout: int | None = None) -> CommandResult:
        effective_timeout = timeout or self.config.cmd_timeout_seconds
        start_ts = time.monotonic()
        timed_out = False
        with subprocess.Popen(
            _resolve_shell_argv(command, pipefail=self.config.pipefail),
            cwd=self.workspace_root,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=os.name == "posix",
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name != "posix" else 0,
        ) as proc:
            try:
                stdout, stderr = proc.communicate(timeout=effective_timeout)
                exit_code = proc.returncode
            except BaseException as exc:
                _terminate_process_tree(proc)
                proc.wait()
                if not isinstance(exc, subprocess.TimeoutExpired):
                    raise
                timed_out = True
                timeout_stdout = exc.stdout or ""
                timeout_stderr = exc.stderr or ""
                if isinstance(timeout_stdout, bytes):
                    timeout_stdout = timeout_stdout.decode("utf-8", errors="replace")
                if isinstance(timeout_stderr, bytes):
                    timeout_stderr = timeout_stderr.decode("utf-8", errors="replace")
                stdout = timeout_stdout
                stderr = f"{timeout_stderr}\nCommand timed out after {effective_timeout}s.".strip()
                exit_code = 124

        duration_ms = int((time.monotonic() - start_ts) * 1000)
        stdout_t, t1 = truncate_head_tail(stdout, self.config.max_output_chars)
        stderr_t, t2 = truncate_head_tail(stderr, max(1000, self.config.max_output_chars // 2))
        return CommandResult(
            stdout=stdout_t,
            stderr=stderr_t,
            exit_code=exit_code,
            duration_ms=duration_ms,
            timed_out=timed_out,
            truncated=t1 or t2,
        )

    def read_file(self, rel_path: str) -> str:
        return self._read_regular_file(self._resolve_safe(rel_path))

    def write_file(self, rel_path: str, content: str) -> None:
        target = self._resolve_safe(rel_path)
        raw = content.encode("utf-8")
        if _supports_nofollow_open():
            with _open_directory_no_follow(target.parent, create=True) as parent_fd:
                mode = 0o600
                with suppress(FileNotFoundError):
                    info = os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("Expected a regular workspace file")
                    mode = stat.S_IMODE(info.st_mode)
                _atomic_file_write(target.name, raw, mode=mode, parent_fd=parent_fd)
        else:
            with ExitStack() as stack:
                # Validate and pin each ancestor before creating the next one.
                parent = self.workspace_root
                stack.enter_context(_pin_windows_directory(parent))
                for part in target.parent.relative_to(parent).parts:
                    parent = _resolve_without_reparse_points(parent / part, self.workspace_root)
                    parent.mkdir(exist_ok=True)
                    stack.enter_context(_pin_windows_directory(parent, parent_pinned=True))
                target = _resolve_without_reparse_points(target, self.workspace_root)
                mode = 0o600
                with suppress(FileNotFoundError):
                    info = target.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("Expected a regular workspace file")
                    mode = stat.S_IMODE(info.st_mode)
                _atomic_file_write(target, raw, mode=mode)

    def file_exists(self, rel_path: str) -> bool:
        try:
            return self._resolve_safe(rel_path).is_file()
        except PermissionError:
            return False

    def list_files(self, rel_dir: str = ".") -> list[str]:
        return list(workspace_files(self.workspace_root, self._resolve_safe(rel_dir)))

    def search(self, query: str, path: str, file_glob: str, max_matches: int) -> SearchResult:
        if (
            type(self).list_files is not LocalWorkspaceRuntime.list_files
            or type(self).read_file is not LocalWorkspaceRuntime.read_file
        ):
            return super().search(query, path, file_glob, max_matches)
        base = self._resolve_safe(path)
        paths = workspace_files(self.workspace_root, base, regular_only=_supports_nofollow_open())
        return search_files(query, file_glob, paths, self._read_search_file, max_matches)

    def _read_search_file(self, rel_path: str) -> str:
        try:
            try:
                return self._read_regular_file(self.workspace_root / rel_path)
            except OSError:
                if not _supports_nofollow_open():
                    raise
                # Resolve links through the same containment check as ordinary reads.
                return self.read_file(rel_path)
        except UnicodeDecodeError:
            raise
        except ValueError as exc:
            # Search skips unreadable files, including those above the read limit.
            raise OSError(str(exc)) from exc

    def _read_regular_file(self, path: Path) -> str:
        fd = _open_without_symlinks(path, root=self.workspace_root)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise FileNotFoundError(path.name)
            if info.st_nlink != 1:
                raise PermissionError("Workspace file has hard links")
            if info.st_size > MAX_READ_BYTES:
                raise ValueError("Workspace file exceeds 10 MiB")
            with os.fdopen(fd, "rb", closefd=False) as file:
                raw = file.read(MAX_READ_BYTES + 1)
            if len(raw) > MAX_READ_BYTES:
                raise ValueError("Workspace file exceeds 10 MiB")
            return raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        finally:
            os.close(fd)

    def _git(self, *args: str, index: Path | None = None, stdin: bytes = b"", required: bool = True) -> str:
        proc = subprocess.run(
            ["git", *args], cwd=self.workspace_root, capture_output=True, input=stdin,
            env=None if index is None else {**os.environ, "GIT_INDEX_FILE": str(index)},
            timeout=30, check=False,
        )
        if proc.returncode != 0 and required:
            raise RuntimeError(f"git {args[0]} failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
        return proc.stdout.decode("utf-8", "surrogateescape")

    def _snapshot_worktree(self, index: Path, staged: str) -> str:
        # Seed from the real index so tracked paths stay tracked even when ignored.
        self._git("read-tree", staged, index=index)
        self._git("add", "-A", "--", ".", index=index)
        return self._git("write-tree", index=index).strip()

    def _diff_snapshot(self, worktree: str) -> str:
        base = self._patch_base or self._git("rev-parse", "--verify", "HEAD", required=False).strip()
        if not base:
            base = self._git("mktree").strip()
        return self._git("diff", "--binary", "--no-ext-diff", "--no-textconv", base, worktree, "--", ".")

    def git_diff(self) -> str:
        if not self._git("rev-parse", "--show-toplevel", required=False):
            return ""
        with tempfile.TemporaryDirectory() as directory:
            staged = self._git("write-tree").strip()
            worktree = self._snapshot_worktree(Path(directory) / "index", staged)
            return self._diff_snapshot(worktree)

    def checkpoint(self, label: str, *, as_patch_base: bool = False) -> str:
        with tempfile.TemporaryDirectory() as directory:
            staged = self._git("write-tree").strip()
            worktree = self._snapshot_worktree(Path(directory) / "index", staged)
        self._checkpoints[label] = (staged, worktree)
        if as_patch_base:
            self._patch_base = worktree
            return ""
        return self._diff_snapshot(worktree)

    def apply_patch(self, patch: str) -> None:
        if patch.strip():
            self._git("apply", "--whitespace=nowarn", "-", stdin=patch.encode("utf-8", "surrogateescape"))

    def rollback(self, label: str) -> None:
        if label not in self._checkpoints:
            raise KeyError(f"Unknown checkpoint: {label}")
        saved_index, saved_worktree = self._checkpoints[label]
        current_index = self._git("write-tree").strip()
        with tempfile.TemporaryDirectory() as directory:
            index = Path(directory) / "index"
            current_worktree = self._snapshot_worktree(index, current_index)
            if current_worktree != saved_worktree:
                # Index attempt-created files so restore can remove paths absent from the checkpoint.
                self._git("restore", f"--source={saved_worktree}", "--worktree", "--", ".", index=index)
        if current_index != saved_index:
            self._git("restore", f"--source={saved_index}", "--staged", "--", ".")
