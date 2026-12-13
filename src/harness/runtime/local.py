"""Local filesystem & stateless subprocess runtime for development and unit tests."""

from __future__ import annotations

import os
import shutil
import signal
import stat
import subprocess
import tempfile
import time
from contextlib import suppress
from pathlib import Path

from harness.config import SandboxConfig
from harness.runtime.base import CommandResult, SandboxRuntime, SearchResult, truncate_head_tail
from harness.runtime.search import search_files, workspace_files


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
    return hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd


def _open_without_symlinks(path: Path, *, root: Path | None = None) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if not _supports_nofollow_open():
        root = root if root is not None else Path(path.anchor)
        resolved = _resolve_without_reparse_points(path, root)
        fd = os.open(resolved, flags | getattr(os, "O_BINARY", 0))
        try:
            # Reject a substituted path before the caller can read from the descriptor.
            current = _resolve_without_reparse_points(path, root)
            if not os.path.samestat(os.fstat(fd), current.stat()):
                raise PermissionError("Workspace path changed while opening it")
        except BaseException:
            os.close(fd)
            raise
        return fd
    if hasattr(os, "O_NOFOLLOW_ANY"):
        return os.open(path, flags | os.O_NOFOLLOW_ANY)

    # Open each ancestor relative to its parent without following links.
    # O_PATH, where available, also supports execute-only directories.
    directory_flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_NOFOLLOW
    parts = path.parts
    directory = os.open(parts[0], directory_flags)
    try:
        for part in parts[1:-1]:
            child = os.open(part, directory_flags, dir_fd=directory)
            os.close(directory)
            directory = child
        return os.open(parts[-1], flags | os.O_NOFOLLOW, dir_fd=directory)
    finally:
        os.close(directory)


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
        if relative.anchor or (os.name != "posix" and any(":" in part for part in relative.parts)):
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
        target = self._resolve_safe(rel_path)
        if os.name != "posix":
            return self._read_regular_file(self.workspace_root / rel_path)
        if not target.is_file():
            raise FileNotFoundError(rel_path)
        return target.read_text(encoding="utf-8")

    def write_file(self, rel_path: str, content: str) -> None:
        target = self._resolve_safe(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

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
            or os.open not in os.supports_dir_fd
        ):
            return super().search(query, path, file_glob, max_matches)
        base = self._resolve_safe(path)
        paths = workspace_files(self.workspace_root, base, regular_only=True)
        return search_files(query, file_glob, paths, self._read_search_file, max_matches)

    def _read_search_file(self, rel_path: str) -> str:
        try:
            return self._read_regular_file(self.workspace_root / rel_path)
        except OSError:
            if not _supports_nofollow_open():
                raise
            # Resolve links through the same containment check as ordinary reads.
            return self.read_file(rel_path)

    def _read_regular_file(self, path: Path) -> str:
        fd = _open_without_symlinks(path, root=self.workspace_root)
        with os.fdopen(fd, encoding="utf-8") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise FileNotFoundError(path.name)
            return file.read()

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
