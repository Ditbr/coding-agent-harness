"""Local desktop operations and the lifecycle of an interactive Solve."""

from __future__ import annotations

import ctypes
import ipaddress
import json
import math
import os
import re
import selectors
import shlex
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from _thread import LockType
from collections import ChainMap, Counter, deque
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from concurrent.futures import Future
from contextlib import ExitStack, closing, contextmanager, suppress
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from http.client import HTTPConnection, HTTPException
from pathlib import Path, PureWindowsPath
from threading import BoundedSemaphore, Condition, Lock, Thread, current_thread
from threading import Event as StopEvent
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urlsplit
from uuid import uuid4
from weakref import WeakValueDictionary

from harness import __version__
from harness.agent.controller import AgentController
from harness.agent.explorer import READ_TOOLS
from harness.config import (
    HarnessConfig,
    LLMConfig,
    SandboxConfig,
    parse_api_keys,
    redact_api_keys,
    redact_diagnostic_text,
)
from harness.context.manager import ContextManager
from harness.events.schema import Event, EventType, Observation, utc_now_iso
from harness.events.stream import EventStream, JsonlTrajectoryLogger
from harness.llm.client import (
    LLMClient,
    LLMResponse,
    OpenAICompatibleClient,
    estimate_request_cost,
    is_loopback_url,
)
from harness.mcp import MCPProtocolError, MCPToolManager, MCPTransportError, load_mcp_config
from harness.mcp.config import MCPServerConfig, render_client_config, render_codex_toml_config
from harness.mcp.protocol import parse_json
from harness.runtime.base import CommandResult, SearchResult, truncate_head_tail
from harness.runtime.health import TunnelHealthMonitor, ZombieReaper
from harness.runtime.local import (
    LocalWorkspaceRuntime,
    _atomic_file_write,
    _open_without_symlinks,
    _pin_windows_directory,
    _resolve_shell_argv,
    _resolve_without_reparse_points,
    _taskkill_process_tree,
    _terminate_process_tree,
    _valid_windows_path_part,
)
from harness.runtime.search import search_files, workspace_files
from harness.tools.aci import build_default_tool_registry
from harness.tools.registry import ToolRegistry, ToolSpec

from .budget import RECONCILIATION_MARKER, BudgetLedger, BudgetReconciliationError, micro_usd
from .history import _VERSION as _HISTORY_VERSION
from .history import HISTORY_FILES, ROLLBACK_UNAVAILABLE, DesktopHistoryStore, workspace_key


class SolveConflictError(RuntimeError):
    """The service cannot accept another operation right now."""


def classify_error_code(status_code: int | None, detail: str, *, local_auth: bool = False) -> str | None:
    if local_auth:
        return "workspace_session_expired" if status_code == 401 else None
    detail = detail.casefold()
    if detail == "budget ledger requires reconciliation":
        return "budget_reconciliation_required"
    if status_code is None and (match := re.search(r"\bhttp(?: error)?\s+([1-5]\d{2})\b", detail)):
        status_code = int(match[1])
    if status_code in (401, 403):
        return "provider_auth_failed"
    if status_code == 402 or any(marker in detail for marker in (
        "insufficient_quota", "insufficient quota", "quota exceeded", "quota has been exceeded",
        "quota exhausted", "out of quota", "insufficient balance", "balance is insufficient",
        "insufficient funds", "payment required", "credit balance is too low", "out of credits",
        "billing_hard_limit_reached", "budget has been exceeded", "exceededbudget", "max budget",
        "余额不足", "配额不足", "额度不足",
    )):
        return "provider_quota_exceeded"
    if status_code == 429 or any(marker in detail for marker in ("rate limit", "rate_limit", "too many requests")):
        return "provider_rate_limited"
    if re.search(r"\b(?:missing git|git\b.{0,35}\b(?:not installed|not found|unavailable))", detail) or (
        "no such file or directory" in detail and re.search(r"""['"]git['"]""", detail)
    ):
        return "missing_git"
    if any(marker in detail for marker in (
        "llm budget would be exceeded", "budget limit exceeded", "budget_exceeded",
    )) or re.search(r"\bcost \$[\d.]+ reached ceiling\b", detail):
        return "budget_limit_exceeded"
    if status_code in (408, 504) or any(marker in detail for marker in (
        "timed out", "timeout", "connection refused", "connection reset", "connection aborted",
        "connection unavailable", "connection unreachable", "could not connect", "failed to connect", "unable to connect",
        "network is unreachable", "no route to host", "name or service not known", "nodename nor servname",
        "temporary failure in name resolution", "server closed connection", "remote end closed connection",
    )):
        return "provider_timeout"
    return None


_FILE_LIMIT = 512 * 1024
_OUTPUT_LIMIT = 128 * 1024
_SEARCH_LIMIT = 200
_SEARCH_SKIP = {"node_modules", "__pycache__", ".venv"}
_SECRET_ENV_NAME = re.compile(r"(?:KEY|TOKEN|SECRET|PASSWORD|AUTH)", re.IGNORECASE)
_DIFF_INTERVAL = 1.0
_FINISHED_JOB_LIMIT = 50
_JOB_EVENT_LIMIT = 2000
_TASK_CHECKPOINT = "desktop-task-start"
_DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_UPGRADE_FILES = (RECONCILIATION_MARKER, "upgrade-backups")
_DIAGNOSTIC_ERRORS = {
    "request_failed": "Studio request failed",
    "solve_failed": "Solve failed",
    "provider_error": "Provider connection check failed",
    "provider_auth_failed": "Provider authentication failed",
    "provider_quota_exceeded": "Provider quota exceeded",
    "provider_rate_limited": "Provider rate limited the request",
    "provider_timeout": "Provider connection timed out",
    "missing_git": "Git is unavailable",
    "budget_limit_exceeded": "Budget limit exceeded",
    "budget_reconciliation_required": "Budget ledger requires reconciliation",
}


def classify_command_risk(command: str) -> tuple[bool, str]:
    """Recognize simple read-only commands and require approval for other shell syntax."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        words = list(lexer)
    except ValueError:
        return True, "Shell syntax could not be classified"
    if not words or any(char in command for char in "\n\r`$") or any(
        word and all(char in "();<>|&" for char in word) for word in words
    ):
        return True, "Shell operators, expansions, or redirection"
    name, *args = words
    subcommand = args[0] if args else ""
    for arg in args:
        value = arg.partition("=")[2] if arg.startswith("-") and "=" in arg else arg
        if name in {"grep", "rg"} and value.startswith(("-f", "-g")):
            value = value[2:]
        path = value.replace("\\", "/")
        if (path.startswith(("/", "~")) or ".." in path.split("/") or PureWindowsPath(value).drive
                or re.search(r"[a-zA-Z]:[\\/]", value)):
            return True, "Command references a path outside the workspace"
        if any(_protected_name(part, dotenv=True) for part in re.split(r"[/\\:]", value)):
            return True, "Command references a protected path"
    # Unquoted globs and brace expansion can select protected files even without a literal path.
    unquoted = re.sub(r"""'[^']*'|"(?:[^"\\]|\\.)*["]""", "", command)
    if re.search(r"""[\\*?\[\]{}]|(?:^|\s)~""", unquoted) or (
        os.name != "posix" and re.search(r"[%!]", command)
    ):
        return True, "Shell operators, expansions, or redirection"
    if name == "rm":
        return True, "File deletion"
    if name == "git":
        if subcommand in {"push", "clean", "reset"}:
            return True, "Git operation can discard changes or publish them"
        if subcommand in {"status", "diff", "log", "show", "ls-files", "rev-parse"}:
            for arg in args[1:]:
                if arg == "--":
                    break
                if arg.startswith("-") and not re.fullmatch(
                    r"(?:-[0-9]+|-[squnp]|--(?:short|porcelain(?:=v[12])?|branch|name-only|name-status|"
                    r"stat|cached|staged|no-ext-diff|no-textconv|oneline|no-patch|verify|show-toplevel|"
                    r"is-inside-work-tree|abbrev-ref|no-renames|no-color))", arg,
                ):
                    return True, "Git option has unclassified effects"
            return False, ""
        return True, "Git operation may modify the repository"
    if name in {"pip", "pip3", "npm", "pnpm", "yarn", "brew", "apt", "apt-get"}:
        return True, "Package management can change installed software"
    if name in {"curl", "wget", "ssh", "scp", "rsync"}:
        return True, "Network access or external transfer"
    if name in {"sudo", "chmod", "chown", "chgrp"}:
        return True, "Privilege or permission change"
    if name in {"pytest", "mypy"}:
        return True, "Command executes repository code"
    if name == "rg" and any(
        arg.partition("=")[0] in {"--pre", "--pre-glob", "--hostname-bin", "--search-zip", "--hidden", "--follow",
                                  "--glob", "--iglob"}
        or arg.startswith("--no-ignore") or re.match(r"^-[^-]*[uzLg]", arg) for arg in args
    ):
        return True, "Ripgrep may run another program or traverse protected paths"
    if name == "grep" and any(
        (arg.startswith("--") and arg != "--"
         and ("--recursive".startswith(arg) or "--dereference-recursive".startswith(arg)))
        or re.match(r"^-[^-]*[rR]", arg) for arg in args
    ):
        return True, "Recursive grep may traverse protected paths"
    if name == "ruff" and (subcommand != "check" or any(arg.startswith(("--fix", "--add-noqa")) for arg in args)):
        return True, "Ruff can rewrite files"
    if name == "ruff" and any(arg.startswith((
        "-o", "--log-file", "--debug", "--cache-dir", "--output-file", "--generate",
    )) or re.match(r"^-[qv]+o", arg) or "-report" in arg for arg in args):
        return True, "Command can write reports, logs, or caches to a specified path"
    if name in {"ls", "cat", "pwd", "head", "tail", "wc", "grep", "rg", "ruff", "echo"}:
        return False, ""
    return True, "Command may modify files or has unclassified effects"


def _protected_name(name: str, *, dotenv: bool = False) -> bool:
    name = name.casefold()
    return name == ".git" or (dotenv and name.startswith(".env"))


def _read_only_argv(command: str) -> list[str] | None:
    """Suppress external helpers from configuration for auto-approved commands."""
    name, *args = shlex.split(command)
    if name == "rg":
        return [name, "--no-config", *args]
    if name == "git":
        subcommand, *options = args
        if subcommand in {"diff", "log", "show"}:
            options = ["--no-ext-diff", "--no-textconv", *options]
        return [name, "--no-pager", "-c", "core.fsmonitor=false", "-c", "log.showSignature=false",
                subcommand, *options]
    return None


def _clean_subprocess_env(environment: Mapping[str, str]) -> dict[str, str]:
    return {
        name: value for name, value in environment.items()
        if name != "HARNESS_DESKTOP_TOKEN" and not (value and _SECRET_ENV_NAME.search(name))
    }


def _workspace_parts(
    value: str, *, base: tuple[str, ...] = (), dotenv: bool = False, root: bool = True,
    allow_parent: bool = False,
) -> tuple[str, ...]:
    if not isinstance(value, str) or value.startswith("/") or "\\" in value or "\0" in value:
        raise ValueError("Expected a relative workspace path")
    parts = list(base)
    for part in Path(value).parts:
        if part == "..":
            if not allow_parent or not parts:
                raise ValueError("Path escapes the workspace")
            parts.pop()
        elif _protected_name(part, dotenv=dotenv):
            raise ValueError("Path is protected")
        else:
            parts.append(part)
    if not parts and not root:
        raise ValueError("Operation requires a path below the workspace root")
    return tuple(parts)


@contextmanager
def _windows_files_access() -> Iterator[None]:
    try:
        yield
    except FileExistsError:
        raise ValueError("Destination already exists") from None
    except OSError:
        raise ValueError("Unable to access workspace path") from None


def _rename_exclusive(src_fd: int, src: str, dst_fd: int, dst: str) -> None:
    # A separate existence check cannot prevent an external writer from racing the rename.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = libc.renameatx_np
        flag = 0x00000004  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rename = libc.renameat2
        flag = 1  # RENAME_NOREPLACE
    else:
        raise ValueError("Exclusive workspace rename is unavailable")
    if rename(src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), flag) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _workspace_stat(
    fd: int, name: str, *, allow_directory: bool = True,
) -> os.stat_result:
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if stat.S_ISREG(info.st_mode) or (allow_directory and stat.S_ISDIR(info.st_mode)):
        return info
    raise ValueError("Expected a regular workspace file or directory")


def _workspace_tree(fd: int, name: str) -> Iterator[tuple[int, str, bool]]:
    """Visit a subtree in postorder without following symlinks."""
    directories: list[tuple[int, str, Iterator[str]]] = []

    def descend(parent: int, child: str) -> None:
        directory = os.open(child, _DIRECTORY_FLAGS, dir_fd=parent)
        try:
            directories.append((directory, child, iter(os.listdir(directory))))
        except BaseException:
            os.close(directory)
            raise

    try:
        descend(fd, name)
        while directories:
            directory, child, entries = directories[-1]
            entry = next(entries, None)
            if entry is None:
                directories.pop()
                os.close(directory)
                parent = directories[-1][0] if directories else fd
                yield parent, child, True
            elif _protected_name(entry, dotenv=True):
                raise ValueError("Directory contains a protected path")
            elif stat.S_ISDIR(os.stat(entry, dir_fd=directory, follow_symlinks=False).st_mode):
                descend(directory, entry)
            else:
                yield directory, entry, False
    finally:
        for directory, _, _ in reversed(directories):
            os.close(directory)


@dataclass(slots=True)
class _TerminalRun:
    secrets: set[str]
    id: str = field(default_factory=lambda: uuid4().hex)
    stop: StopEvent = field(default_factory=StopEvent)
    done: StopEvent = field(default_factory=StopEvent)


@dataclass(slots=True)
class _Approval:
    details: dict[str, str | None]
    deadline: float
    stop: StopEvent
    disconnected: Callable[[], bool] | None
    decision: str | None = None

    def rejection(self) -> str | None:
        if self.stop.is_set():
            return "cancelled"
        if time.monotonic() >= self.deadline:
            return "expired"
        if self.disconnected is not None and self.disconnected():
            return "disconnected"
        return None


@dataclass(slots=True)
class _ApprovalEvent(Event):
    approval_type: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {**Event.to_dict(self), "event_type": self.approval_type}


_MAC_TERMINAL_PROFILE = """
(version 1)
(deny default)
(allow process-exec process-fork sysctl-read file-read-metadata)
(allow file-read-data
  (literal "/" "/dev/null" "/dev/zero" "/dev/urandom")
  (subpath "/System" "/usr/lib" "/usr/share" "/usr/bin" "/bin" "/private/var/db/dyld")
  (subpath (param "WORKSPACE")))
(allow file-write* (literal "/dev/null") (subpath (param "WORKSPACE")))
"""


def _terminal_argv(repo: Path, directory: Path, command: str) -> list[str]:
    if os.name != "posix":
        raise ValueError("Terminal workspace sandbox is unavailable")
    shell = ["/bin/sh", "-c", command]
    if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
        # Recheck the physical cwd after spawn, before evaluating the user's command.
        guard = (
            'actual=$(pwd -P) || exit 125; '
            'case "$actual" in "$1"|"$1"/*) exec /bin/sh -c "$2";; '
            '*) printf "%s\\n" "Terminal working directory is outside the workspace" >&2; exit 125;; '
            'esac'
        )
        return ["/usr/bin/sandbox-exec", "-D", f"WORKSPACE={repo}",
                "-p", _MAC_TERMINAL_PROFILE, "/bin/sh", "-c", guard, "sh", str(repo), command]
    if sys.platform.startswith("linux") and (bwrap := shutil.which("bwrap", path=os.defpath)):
        mounts = [part for path in ("/usr", "/bin", "/lib", "/lib64")
                  if Path(path).exists() for part in ("--ro-bind", path, path)]
        return [bwrap, "--unshare-all", "--die-with-parent", "--dev", "/dev", *mounts,
                "--bind", str(repo), str(repo), "--remount-ro", "/",
                "--chdir", str(directory), "--", *shell]
    raise ValueError("Terminal workspace sandbox is unavailable")


def _standalone_cd(command: str) -> str | None:
    # Interpret literal paths, including quoted names, without shell expansion.
    command = command.strip()
    if "\n" in command or not re.match(r"^cd(?:\s|$)", command):
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        words = list(lexer)
    except ValueError:
        return None
    if len(words) == 1:
        return ""
    if len(words) == 2 and words[1] and not any(c in words[1] for c in ";&|()<>\n"):
        return words[1]
    return None


def _stop_process_group(process: subprocess.Popen[bytes]) -> None:
    if os.name != "posix":
        try:
            _taskkill_process_tree(process.pid, force=False)
            process.wait(timeout=0.25)
        except (OSError, subprocess.SubprocessError):
            _terminate_process_tree(process)
            process.wait()
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
        deadline = time.monotonic() + 0.25
        while time.monotonic() < deadline:
            process.poll()
            # Darwin can report EPERM for a group containing only exiting processes.
            with suppress(PermissionError):
                os.killpg(process.pid, 0)
            time.sleep(0.01)
    except ProcessLookupError:
        process.wait()
        return
    except PermissionError:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (PermissionError, ProcessLookupError):
        if process.poll() is None:
            process.kill()
    process.wait()


def _capture_terminal(
    process: subprocess.Popen[bytes], stop: StopEvent, deadline: float, capture_limit: int,
) -> tuple[bytearray, bool, bool]:
    assert process.stdout is not None
    output = bytearray()
    truncated = timed_out = False
    with selectors.DefaultSelector() as ready:
        fd = process.stdout.fileno()
        os.set_blocking(fd, False)
        ready.register(fd, selectors.EVENT_READ)
        while not stop.is_set():
            exited = process.poll() is not None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            if not ready.get_map():
                if exited:
                    break
                stop.wait(min(remaining, 0.05))
            elif ready.select(0 if exited else min(remaining, 0.05)):
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    continue
                if not chunk:
                    ready.unregister(fd)
                    continue
                available = capture_limit - len(output)
                output.extend(chunk[:available])
                truncated |= len(chunk) > available
                if exited and truncated:
                    break
            elif exited:
                break
    return output, timed_out, truncated


class _SolveWorkspaceRuntime(LocalWorkspaceRuntime):
    def __init__(
        self, repo: Path, config: SandboxConfig, git_lock: LockType, settings_path: Path | None,
        *, stop: StopEvent | None = None, approve: Callable[[str, str], None] | None = None,
        before_write: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(repo, config)
        self._git_lock = git_lock
        self._settings_path = settings_path
        self._stop = stop if stop is not None else StopEvent()
        self._approve = approve
        self._before_write = before_write

    def _check_path(self, relative: Path) -> None:
        candidate = self.workspace_root / relative
        if (
            any(_protected_name(part, dotenv=True) for part in relative.parts)
            or (self._settings_path is not None and (
                candidate.is_relative_to(self._settings_path)
                or any(candidate.is_relative_to(self._settings_path.with_name(name))
                       for name in (*HISTORY_FILES, *_UPGRADE_FILES))
            ))
        ):
            raise PermissionError("Path is protected")

    def _resolve_safe(self, rel_path: str) -> Path:
        self._check_path(Path(rel_path))
        target = super()._resolve_safe(rel_path)
        self._check_path(target.relative_to(self.workspace_root))
        return target

    def _visible_files(self, rel_dir: str, *, regular_only: bool = False) -> Iterator[str]:
        base = self._resolve_safe(rel_dir)
        for path in workspace_files(self.workspace_root, base, regular_only=regular_only):
            try:
                self._resolve_safe(path)
            except PermissionError:
                continue
            yield path

    def list_files(self, rel_dir: str = ".") -> list[str]:
        return list(self._visible_files(rel_dir))

    def search(self, query: str, path: str, file_glob: str, max_matches: int) -> SearchResult:
        return search_files(
            query, file_glob, self._visible_files(path, regular_only=True), self._read_search_file, max_matches,
        )

    def _read_search_file(self, rel_path: str) -> str:
        self._resolve_safe(rel_path)
        return super()._read_search_file(rel_path)

    def _git(self, *args: str, index: Path | None = None, stdin: bytes = b"", required: bool = True) -> str:
        if args[0] in {"add", "restore", "diff"} and args[-2:] == ("--", "."):
            args += (":(exclude,glob,icase)**/.env*",)
            if self._settings_path is not None:
                for private in (self._settings_path, *(
                    self._settings_path.with_name(name)
                    for name in ("credentials.enc.json", "budget.sqlite", "budget.sqlite-wal", "budget.sqlite-shm",
                                 *HISTORY_FILES, *_UPGRADE_FILES)
                )):
                    if private.is_relative_to(self.workspace_root):
                        args += (f":(exclude,literal){private.relative_to(self.workspace_root)}",)
        return super()._git(*args, index=index, stdin=stdin, required=required)

    def run_command(self, command: str, timeout: int | None = None) -> CommandResult:
        argv = None
        if self._approve is not None:
            self._approve(command, str(self.workspace_root))
        if self._approve is not None or self._before_write is not None:
            if classify_command_risk(command)[0]:
                if self._before_write is not None:
                    self._before_write()
            elif self._approve is not None:
                argv = _read_only_argv(command)
        effective_timeout = timeout or self.config.cmd_timeout_seconds
        environment = _clean_subprocess_env(os.environ)
        # Skip shell startup files so they cannot reload credentials.
        environment.pop("BASH_ENV", None)
        start = time.monotonic()
        deadline = start + effective_timeout
        timed_out = False
        _check_cancelled(self._stop)
        with subprocess.Popen(
            argv or _resolve_shell_argv(command, pipefail=self.config.pipefail, login=False),
            cwd=self.workspace_root, env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=os.name == "posix",
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name != "posix" else 0,
        ) as process:
            try:
                while True:
                    _check_cancelled(self._stop)
                    remaining = deadline - time.monotonic()
                    try:
                        stdout, stderr = process.communicate(timeout=min(remaining, 0.1))
                        break
                    except subprocess.TimeoutExpired:
                        if remaining <= 0.1:
                            raise
                exit_code = process.returncode
            except BaseException as exc:
                _terminate_process_tree(process)
                process.wait()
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
                stderr = timeout_stderr
                stderr = f"{stderr}\nCommand timed out after {effective_timeout}s.".strip()
                exit_code = 124

        duration_ms = int((time.monotonic() - start) * 1000)
        stdout, stdout_truncated = truncate_head_tail(stdout, self.config.max_output_chars)
        stderr, stderr_truncated = truncate_head_tail(stderr, max(1000, self.config.max_output_chars // 2))
        return CommandResult(stdout, stderr, exit_code, duration_ms, timed_out, stdout_truncated or stderr_truncated)

    def git_diff(self) -> str:
        # Even git write-tree can briefly lock the shared index.
        with self._git_lock:
            return super().git_diff()

    def checkpoint(self, label: str, *, as_patch_base: bool = False) -> str:
        with self._git_lock:
            return super().checkpoint(label, as_patch_base=as_patch_base)

    def apply_patch(self, patch: str) -> None:
        if self._before_write is not None:
            self._before_write()
        with self._git_lock:
            super().apply_patch(patch)

    def write_file(self, rel_path: str, content: str) -> None:
        if self._before_write is not None:
            self._before_write()
        super().write_file(rel_path, content)

    def rollback(self, label: str) -> None:
        if self._before_write is not None:
            self._before_write()
        with self._git_lock:
            super().rollback(label)

    def has_task_changes(self, snapshot: tuple[str, str, str]) -> bool:
        return snapshot[1:] != self._checkpoints[_TASK_CHECKPOINT]

    def end_snapshot(self) -> tuple[str, str, str]:
        with self._git_lock:
            return self._snapshot()

    def _snapshot(self) -> tuple[str, str, str]:
        with tempfile.TemporaryDirectory() as directory:
            head = self._git("rev-parse", "--verify", "HEAD", required=False).strip()
            staged = self._git("write-tree").strip()
            worktree = self._snapshot_worktree(Path(directory) / "index", staged)
        return head, staged, worktree

    def rollback_if_unchanged(self, snapshot: tuple[str, str, str]) -> bool:
        with self._git_lock:
            if self._snapshot() != snapshot:
                return False
            super().rollback(_TASK_CHECKPOINT)
            return True


class _SolveCancelled(BaseException):
    """Unwind through Agent and Explorer tool handlers that catch Exception."""


def _check_cancelled(stop: StopEvent) -> None:
    if stop.is_set():
        raise _SolveCancelled


class _SolveBudget:
    def __init__(self, ledger: BudgetLedger, config: HarnessConfig, stop: StopEvent) -> None:
        self.ledger = ledger
        self.config = config
        self.stop = stop
        self._lock = Lock()
        self._used = 0
        self._pending: dict[str, int] = {}

    def reserve(self, estimated_usd: float) -> str:
        _check_cancelled(self.stop)
        amount = micro_usd(estimated_usd)
        with self._lock:
            if self._used + amount > micro_usd(self.config.max_cost_usd):
                raise RuntimeError("The task LLM budget would be exceeded")
            request_id = uuid4().hex
            self.ledger.reserve(
                request_id, estimated_usd, daily_limit_usd=self.config.daily_max_cost_usd,
                monthly_limit_usd=self.config.monthly_max_cost_usd,
            )
            self._pending[request_id] = amount
            self._used += amount
            return request_id

    def settle(self, request_id: str, actual_usd: float) -> None:
        with self._lock:
            self.ledger.settle(request_id, actual_usd)
            self._used += micro_usd(actual_usd) - self._pending.pop(request_id)

    def release(self, request_id: str) -> None:
        with self._lock:
            self.ledger.release(request_id)
            self._used -= self._pending.pop(request_id)


class _CancellableLLM(LLMClient):
    def __init__(
        self, llm: LLMClient, budget: _SolveBudget, redactor: Callable[[], _Redactor], *, per_attempt: bool,
    ) -> None:
        self.llm = llm
        self.budget = budget
        self.per_attempt = per_attempt
        self._redactor = redactor

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        return self._chat(messages, tools, report=False)

    def chat_report(self, messages: list[dict[str, Any]]) -> LLMResponse:
        return self._chat(messages, None, report=True)

    def _chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, *, report: bool,
    ) -> LLMResponse:
        _check_cancelled(self.budget.stop)
        messages = self._redactor().clean(messages, redact_keys=False)
        request_id = None
        if not self.per_attempt:
            cfg = self.budget.config.llm
            max_tokens = (min(cfg.max_tokens, 4096) if report else
                          max(cfg.max_tokens, 16384) if cfg.thinking == "enabled" else cfg.max_tokens)
            request_id = self.budget.reserve(estimate_request_cost(
                cfg, json.dumps((messages, tools)).encode(), len(messages), len(tools or ()), max_tokens,
            ))
        try:
            response = self.llm.chat_report(messages) if report else self.llm.chat(messages, tools)
        except (ConnectionRefusedError, URLError) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            if request_id is not None and isinstance(reason, ConnectionRefusedError):
                self.budget.release(request_id)
            raise
        if request_id is not None:
            self.budget.settle(request_id, response.usage.cost_usd)
        return response


class _CancellableTools(ToolRegistry):
    def __init__(
        self, registry: ToolRegistry, stop: StopEvent, redactor: Callable[[], _Redactor],
        before_write: Callable[[], None], approve_tool: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__()
        self.registry = registry
        self.stop = stop
        self._redactor = redactor
        self._before_write = before_write
        self._approve_tool = approve_tool

    def has(self, name: str) -> bool:
        return self.registry.has(name)

    def schemas(self) -> list[dict[str, Any]]:
        return self.registry.schemas()

    def with_tool(self, spec: ToolSpec) -> ToolRegistry:
        return _CancellableTools(
            self.registry.with_tool(spec), self.stop, self._redactor, self._before_write, self._approve_tool,
        )

    def execute(self, name: str, arguments: dict[str, Any], call_id: str = "") -> Observation:
        _check_cancelled(self.stop)
        if self._approve_tool is not None and name.startswith("mcp__") and self.registry.has(name):
            try:
                self._approve_tool(name, arguments)
            except PermissionError as exc:
                return Observation(name, "error", str(exc), call_id=call_id)
            _check_cancelled(self.stop)
        if name == "edit_file":
            self._before_write()
        observation = self.registry.execute(name, arguments, call_id)
        redactor = self._redactor()
        return replace(
            observation, content=redactor.text(observation.content), metadata=redactor.mapping(observation.metadata),
        )


def _url_secrets(url: str) -> Iterator[str]:
    with suppress(ValueError):
        parts = urlsplit(url)
        for credential in (parts.username, parts.password):
            if credential:
                yield credential
                yield unquote(credential)
        yield from (value for _, value in parse_qsl(parts.query))
        yield from (parameter.partition("=")[2] for parameter in parts.query.split("&"))


def _mcp_secrets(configs: Iterable[MCPServerConfig]) -> Iterator[str]:
    for config in configs:
        yield from config.secret_values()
        if config.url:
            yield from _url_secrets(config.url)
        for idx, argument in enumerate(config.args):
            name, equals, value = argument.partition("=")
            if re.search(r"(?:key|token|secret|password|auth)(?:$|-)", name, re.IGNORECASE):
                if equals:
                    yield value
                elif name.startswith("-") and idx + 1 < len(config.args):
                    yield config.args[idx + 1]


class _Redactor:
    def __init__(self, secrets: Iterable[str]) -> None:
        self.secrets = tuple(dict.fromkeys(secret for secret in secrets if secret))
        variants = {
            variant for secret in self.secrets
            for variant in (secret, quote(secret, safe="", errors="surrogatepass"),
                            quote_plus(secret, errors="surrogatepass"), *(
                json.dumps(secret, ensure_ascii=ascii_only)[1:-1] for ascii_only in (True, False)
            ))
        }
        self.pattern = re.compile("|".join(
            re.escape(value) for value in sorted(variants, key=len, reverse=True)
        )) if variants else None
        self.max_variant_bytes = max(
            (len(value.encode("utf-8", errors="surrogatepass")) for value in variants), default=0,
        )

    def text(self, value: str) -> str:
        return self.pattern.sub("[redacted]", value) if self.pattern else value

    def clean(self, value: Any, *, redact_keys: bool = True) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return self.mapping(value, redact_keys=redact_keys)
        if isinstance(value, (list, tuple)):
            return [self.clean(item, redact_keys=redact_keys) for item in value]
        return value

    def mapping(self, value: dict[str, Any], *, redact_keys: bool = True) -> dict[str, Any]:
        return {
            (self.text(key) if redact_keys else key): self.clean(item, redact_keys=redact_keys)
            for key, item in value.items()
        }

    def terminal_output(self, raw: bytearray, *, truncated: bool) -> tuple[str, bool]:
        # Scan past the output boundary before redacting a credential that straddles it.
        boundary = _OUTPUT_LIMIT
        if truncated:
            boundary = min(boundary, max(0, len(raw) - self.max_variant_bytes))
        prefix = raw[:boundary].decode("utf-8", errors="replace")
        if len(raw) > boundary and self.pattern:
            complete = raw.decode("utf-8", errors="replace")
            for match in self.pattern.finditer(complete):
                if match.start() < len(prefix) < match.end():
                    prefix = complete[:match.end()]
                    break
        result = self.text(prefix).encode("utf-8")
        return result[:_OUTPUT_LIMIT].decode("utf-8", errors="ignore"), (
            len(raw) > _OUTPUT_LIMIT or len(result) > _OUTPUT_LIMIT
        )


@dataclass(slots=True)
class _Job:
    id: str
    repo: Path
    task: str
    rate: float
    redactor: _Redactor
    model: str
    git_root: Path | None = None
    require_approval: bool = False
    overlapping: bool = False
    rollback_status: str = "running"
    rollback_reason: str | None = None
    rollback_handle: tuple[_SolveWorkspaceRuntime, tuple[str, str, str]] | None = None
    event_streams: set[Callable[[], bool]] = field(default_factory=set)
    stop: StopEvent = field(default_factory=StopEvent)
    events: list[dict[str, Any]] = field(default_factory=list)
    discarded_events: int = 0
    status: str = "running"
    created_at: str = field(default_factory=utc_now_iso)
    finished_at: str | None = None
    steps: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    patch: str = ""
    summary: str = ""
    errors: list[str] = field(default_factory=list)
    error_code: str | None = None

    def snapshot(self, *, brief: bool = False) -> dict[str, Any]:
        data = {
            "job_id": self.id,
            "repo": self.redactor.text(str(self.repo)),
            "task": self.redactor.text(self.task),
            "model": self.redactor.text(self.model),
            "status": self.status,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "steps": self.steps,
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "completion_tokens": self.completion_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "cost_cny": round(self.cost_usd * self.rate, 6),
            "cache_hit_rate": self.cached_tokens / self.prompt_tokens if self.prompt_tokens else None,
            "summary": self.summary,
            "errors": self.errors.copy(),
            "error_code": self.error_code,
            "rollback_available": self.rollback_status == "available",
            "rollback_status": self.rollback_status,
            "rollback_reason": self.rollback_reason,
        }
        if not brief:
            data["patch"] = self.patch
        return data


def _local_repo(repo: str | Path) -> Path:
    if not isinstance(repo, (str, Path)) or not str(repo).strip() or "\0" in str(repo):
        raise ValueError("repo must be an existing local directory")
    try:
        path = Path(repo).expanduser().resolve()
        if path.is_dir():
            return path
    except (OSError, RuntimeError):
        pass
    raise ValueError("repo must be an existing local directory")


def _git_root(workspace: Path) -> Path | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=workspace, capture_output=True,
            timeout=5, check=False,
        )
        if result.returncode == 0:
            return Path(os.fsdecode(result.stdout.rstrip(b"\n"))).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _project_verification(runtime: _SolveWorkspaceRuntime) -> str | None:
    """Return guidance for non-Python projects, which use the generic command tool."""
    for manifests, executable, command in (
        (("package.json",), "npm", "npm test"),
        (("go.mod", "go.work"), "go", "GOPROXY=off GOTOOLCHAIN=local go test ./..."),
        (("Cargo.toml",), "cargo", "cargo test --offline"),
    ):
        if any(runtime.file_exists(name) for name in manifests):
            if shutil.which(executable) is None:
                return f"{executable} is unavailable. Skip automated verification and report it as unverified."
            return f"Use the project's test command (such as `{command}`) when relevant."
    if any(runtime.file_exists(name) for name in ("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini")) or any(
        Path(path).suffix == ".py" for path in runtime._visible_files(".", regular_only=True)
    ):
        return None
    return ("Review the resulting diff and use any checks documented by the project. "
            "Report the result as unverified if no automated check is available.")


def _load_mcp(path: str | Path) -> dict[str, MCPServerConfig]:
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ValueError("MCP config must be a local file path")
    try:
        config_file = Path(path).expanduser()
        if not config_file.is_file():
            raise ValueError
        return load_mcp_config(config_file)
    except (OSError, ValueError, TypeError, RuntimeError, MCPProtocolError, MCPTransportError):
        # A malformed config can contain credentials even before secret extraction succeeds.
        raise ValueError("Unable to load MCP config. Check its path, settings, and environment.") from None


_MODEL_PRESETS = (
    "deepseek-flash", "deepseek-chat", "glm-5.3-flash", "qwen3.8-reasoner",
    "gpt-5.2-codex", "claude-sonnet-4-6",
)
_RATE_FIELDS = (
    "input_cost_per_1m", "cached_input_cost_per_1m", "output_cost_per_1m",
)
# Use standard OpenAI and peak DeepSeek. Qwen uses the highest Beijing
# input tier and thinking output rate for conservative budget estimates.
PROVIDER_PRESETS = (
    ("deepseek", "DeepSeek", "https://api.deepseek.com", True, "https://api-docs.deepseek.com/quick_start/pricing/",
     (("deepseek-flash", 0.30, 0.006, 1.20), ("deepseek-v4-pro", 1.32, 0.044, 3.96))),
    ("openai", "OpenAI", "https://api.openai.com/v1", True,
     "https://developers.openai.com/api/docs/models/gpt-5.4-mini", (("gpt-5.4-mini", 0.75, 0.075, 4.50),)),
    ("glm", "GLM", "https://api.z.ai/api/paas/v4", True, "https://docs.z.ai/guides/overview/pricing",
     (("glm-5.3-flash", 0.15, 0.03, 0.50), ("glm-4.7-flash", 0.0, 0.0, 0.0))),
    ("qwen", "Qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", True,
     "https://docs.modelstudio.console.alibabacloud.com/en/model-studio/qwen-plus",
     (("qwen-plus", 0.689, 0.138, 9.175),)),
    ("ollama", "Ollama", "http://localhost:11434/v1", False, "https://docs.ollama.com/api/openai-compatibility",
     (("gpt-oss:20b", 0.0, 0.0, 0.0),)),
)
_SETTINGS_LIMIT = 256 * 1024
_PROBE_LIMIT = 64 * 1024
_PROBE_TIMEOUT = 15
Probe = Callable[[str, str, int], tuple[int, bytes]]


def _string(value: Any, field: str, *, empty: bool = False) -> str:
    if isinstance(value, str):
        stripped = value.strip()
        if (stripped or empty) and not any(
            ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in value
        ):
            return stripped
    raise ValueError(f"{field} must be a valid {'string' if empty else 'nonempty string'}")


def _api_key(value: Any, field: str) -> str:
    if isinstance(value, str) and not value.strip():
        return ""
    key = _string(value, field)
    if not key.isascii() or any(char.isspace() for char in key):
        raise ValueError(f"{field} must contain valid API keys")
    return key


def _api_keys(value: Any) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[,\r\n]", value)
    if isinstance(value, list):
        return list(dict.fromkeys(key for item in value if (key := _api_key(item, "api_keys"))))
    raise ValueError("api_keys must be a string or an array of strings")


def _base_url(value: Any) -> str:
    try:
        url = _string(value, "base_url")
        parts = urlsplit(url)
        hostname = parts.hostname
        port = parts.port
        authority = r"\[[^\]]+\](?::[0-9]+)?" if "[" in parts.netloc else r"[^:]+(?::[0-9]+)?"
        if (parts.scheme in ("http", "https") and hostname and parts.username is None
                and parts.password is None and port != 0 and "#" not in url
                and not re.search(r"[\s\\]|%(?![0-9a-fA-F]{2})", url)
                and re.fullmatch(authority, parts.netloc)
                and (":" in hostname or re.fullmatch(
                    r"[a-zA-Z0-9_.-]+", hostname.encode("idna").decode(),
                ))):
            return url
    except ValueError:
        pass
    raise ValueError("base_url must be a valid HTTP(S) URL without credentials or a fragment")


def _normalized_base_url(value: str) -> str:
    parts = urlsplit(_base_url(value))
    host = parts.hostname or ""
    authority = f"[{host}]" if ":" in host else host.encode("idna").decode()
    default_port = 443 if parts.scheme == "https" else 80
    if parts.port is not None and parts.port != default_port:
        authority += f":{parts.port}"
    return parts._replace(netloc=authority, path=parts.path.rstrip("/")).geturl()


def _provider_presets(rate: float) -> list[dict[str, Any]]:
    return [
        {
            "id": provider, "label": label, "base_url": url, "requires_api_key": requires_key,
            "pricing_date": "2026-12-12", "pricing_source": source,
            "models": [
                {"id": model, **{
                    f"{field}_{currency}": round(usd * multiplier, 8)
                    for field, usd in zip(_RATE_FIELDS, rates, strict=True)
                    for currency, multiplier in (("usd", 1.0), ("cny", rate))
                }}
                for model, *rates in models
            ],
        }
        for provider, label, url, requires_key, source, models in PROVIDER_PRESETS
    ]


def _default_model_rates(config: LLMConfig) -> dict[str, float]:
    url = _normalized_base_url(config.base_url)
    for provider, _, base_url, _, _, models in PROVIDER_PRESETS:
        if url == base_url or (provider == "ollama" and is_loopback_url(url) and urlsplit(url).port == 11434):
            for model, *rates in models:
                if model == config.model or provider == "ollama":
                    return dict(zip(_RATE_FIELDS, rates, strict=True))
    return {}


def _number(
    value: Any, field: str, lower: float, upper: float = math.inf, *,
    integer: bool = False, exclusive: bool = False,
) -> int | float:
    valid_type = type(value) is int if integer else type(value) in (int, float)
    try:
        if (valid_type and isinstance(value, (int, float)) and math.isfinite(value)
                and lower <= value <= upper and (not exclusive or value > lower)):
            return value
    except OverflowError:
        pass
    raise ValueError(f"{field} must be a finite {'integer' if integer else 'number'} in range")


def _boolean(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{field} must be a boolean")
    return value


def _choice(value: Any, field: str, choices: tuple[str, ...]) -> str:
    if isinstance(value, str) and value in choices:
        return value
    raise ValueError(f"{field} must be one of {choices}")


_SETTING_FIELDS: dict[str, dict[str, Callable[[Any], Any]]] = {
    "llm": {
        "base_url": _base_url,
        "model": lambda v: _string(v, "model"),
        "temperature": lambda v: _number(v, "temperature", 0, 2),
        "max_tokens": lambda v: _number(v, "max_tokens", 64, 200_000, integer=True),
        "timeout_seconds": lambda v: _number(v, "timeout_seconds", 5, 600, integer=True),
        "thinking": lambda v: _choice(v, "thinking", ("", "disabled", "enabled")),
        "api_key": lambda v: _api_key(v, "api_key"),
        "api_keys": _api_keys,
        "usd_to_cny": lambda v: _number(v, "usd_to_cny", 0, exclusive=True),
        "input_cost_per_1m_cny": lambda v: _number(v, "input_cost_per_1m_cny", 0),
        "cached_input_cost_per_1m_cny": lambda v: _number(v, "cached_input_cost_per_1m_cny", 0),
        "output_cost_per_1m_cny": lambda v: _number(v, "output_cost_per_1m_cny", 0),
    },
    "harness": {
        "max_steps": lambda v: _number(v, "max_steps", 1, 100, integer=True),
        "max_cost_usd": lambda v: _number(v, "max_cost_usd", 0, exclusive=True),
        "daily_max_cost_usd": lambda v: None if v is None else _number(v, "daily_max_cost_usd", 0),
        "monthly_max_cost_usd": lambda v: None if v is None else _number(v, "monthly_max_cost_usd", 0),
        "require_command_approval": lambda v: _boolean(v, "require_command_approval"),
        "max_consecutive_duplicates": lambda v: _number(v, "max_consecutive_duplicates", 1, integer=True),
        "recover_tool_loops": lambda v: _boolean(v, "recover_tool_loops"),
    },
    "context": {
        "keep_recent_observations": lambda v: _number(v, "keep_recent_observations", 0, integer=True),
        "mask_threshold_chars": lambda v: _number(v, "mask_threshold_chars", 0, integer=True),
        "compaction_trigger_tokens": lambda v: _number(v, "compaction_trigger_tokens", 1000, integer=True),
        "repo_map_max_tokens": lambda v: _number(v, "repo_map_max_tokens", 100, 20_000, integer=True),
        "auto_compact": lambda v: _boolean(v, "auto_compact"),
    },
    "sandbox": {
        "backend": lambda v: _choice(v, "backend", ("local", "docker")),
        "docker_image": lambda v: _string(v, "docker_image"),
        "memory_limit": lambda v: _string(v, "memory_limit"),
        "cpu_cores": lambda v: _number(v, "cpu_cores", 0, exclusive=True),
        "pids_limit": lambda v: _number(v, "pids_limit", 1, integer=True),
        "cmd_timeout_seconds": lambda v: _number(v, "cmd_timeout_seconds", 1, integer=True),
        "max_output_chars": lambda v: _number(v, "max_output_chars", 1, integer=True),
        "pipefail": lambda v: _boolean(v, "pipefail"),
        "docker_context": lambda v: _string(v, "docker_context", empty=True),
    },
}


def _dotenv(repo: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        with (repo / ".env").open(encoding="utf-8-sig") as source:
            for line in source:
                match = re.fullmatch(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z_0-9]*)\s*=\s*(.*?)\s*", line)
                if not match:
                    continue
                name, raw = match.groups()
                quoted = re.fullmatch(r"""(['"])(.*?)\1\s*(?:#.*)?""", raw)
                values[name] = quoted[2] if quoted else re.split(r"(?:^|\s+)#", raw, 1)[0].rstrip()
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError):
        raise ValueError("Unable to read desktop environment defaults") from None
    return values


def _env_fields(env: ChainMap[str, str], section: str, defaults: Any) -> dict[str, Any]:
    values: dict[str, Any] = {}
    prefix = "HARNESS" if section == "context" else section.upper()
    for name in _SETTING_FIELDS[section]:
        if not hasattr(defaults, name):
            continue
        default = getattr(defaults, name)
        env_name = "SANDBOX_CMD_TIMEOUT" if name == "cmd_timeout_seconds" else f"{prefix}_{name.upper()}"
        if (raw := env.get(env_name)) is None:
            continue
        if isinstance(default, bool):
            values[name] = _choice(raw.lower(), env_name, ("true", "false", "1", "0")) in ("true", "1")
        elif isinstance(default, tuple):
            values[name] = parse_api_keys(raw)
        elif default is None:
            values[name] = _SETTING_FIELDS[section][name](float(raw)) if raw else None
        else:
            values[name] = type(default)(raw)
    return values


def _merge_settings(
    env: ChainMap[str, str], overrides: dict[str, dict[str, Any]],
    *, model: str | None = None,
) -> tuple[HarnessConfig, float, str]:
    cfg = HarnessConfig()
    rate = float(overrides.get("llm", {}).get("usd_to_cny", env.get("LLM_USD_TO_CNY", "7.2")))
    default_rate = float(env.get("LLM_USD_TO_CNY", "7.2"))
    _number(rate, "usd_to_cny", 0, exclusive=True)
    _number(default_rate, "LLM_USD_TO_CNY", 0, exclusive=True)
    for section, defaults in (("harness", cfg), ("llm", cfg.llm),
                              ("sandbox", cfg.sandbox), ("context", cfg.context)):
        values = _env_fields(env, section, defaults)
        saved = overrides.get(section, {})
        values.update({name: value for name, value in saved.items() if hasattr(defaults, name)})
        if section == "llm":
            values["api_keys"] = tuple(values.get("api_keys", ()))
            if model is not None:
                values["model"] = model
            preset_rates = _default_model_rates(replace(
                cfg.llm, base_url=values.get("base_url", cfg.llm.base_url), model=values.get("model", cfg.llm.model),
            ))
            for cost in _RATE_FIELDS:
                usd_name, cny_name = f"{cost}_usd", f"{cost}_cny"
                if cny_name in saved:
                    usd_cost = saved[cny_name] / rate
                elif raw_usd := env.get(f"LLM_{usd_name.upper()}"):
                    usd_cost = float(raw_usd)
                elif raw_cny := env.get(f"LLM_{cny_name.upper()}"):
                    usd_cost = float(raw_cny) / default_rate
                else:
                    usd_cost = preset_rates.get(cost, getattr(defaults, usd_name))
                _number(usd_cost, usd_name, 0)
                _number(usd_cost * rate, cny_name, 0)
                values[usd_name] = usd_cost
        for name, value in values.items():
            setattr(defaults, name, value)
    if "HARNESS_TRAJECTORIES_DIR" in env:
        cfg.trajectories_dir = Path(env["HARNESS_TRAJECTORIES_DIR"])
    docker_context = overrides.get("sandbox", {}).get("docker_context", env.get("DOCKER_CONTEXT", ""))
    return cfg, rate, docker_context


def _settings_file(path: Path) -> Path:
    path = path.expanduser()
    path = path.parent.resolve() / path.name
    if any(_protected_name(part, dotenv=True) for part in path.parts) or path.is_symlink():
        raise ValueError("settings_file must be a dedicated JSON file")
    git_env = {
        key: value for key, value in os.environ.items()
        if key not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"}
    }
    for directory in path.parents:
        if (directory / ".git").exists():
            try:
                result = subprocess.run(
                    ["git", "-C", str(directory), "--literal-pathspecs", "ls-files", "--",
                     str(path.relative_to(directory))],
                    capture_output=True, timeout=5, check=True, env=git_env,
                )
            except (OSError, subprocess.SubprocessError):
                raise ValueError("Unable to verify that settings_file is untracked") from None
            if result.stdout:
                raise ValueError("settings_file must be untracked")
    return path


def _read_settings(path: Path) -> dict[str, dict[str, Any]]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("settings_file must be a private regular file with mode 0600")
        data = source.read(_SETTINGS_LIMIT + 1)
    try:
        payload = parse_json(data, _SETTINGS_LIMIT)
    except (MCPProtocolError, MCPTransportError):
        raise ValueError("Invalid desktop settings file") from None
    return _validate_settings(payload, persisted=True)


def _write_settings(path: Path, overrides: dict[str, dict[str, Any]]) -> None:
    data = json.dumps(overrides, allow_nan=False, ensure_ascii=False).encode("utf-8")
    if len(data) > _SETTINGS_LIMIT:
        raise ValueError("Saved settings exceed 256 KiB")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".harness-settings-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as target:
            os.fchmod(target.fileno(), 0o600)
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temp_name, path)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp_name)


def _validate_settings(payload: Any, *, persisted: bool = False) -> dict[str, dict[str, Any]]:
    if not isinstance(payload, dict) or payload.keys() - (_SETTING_FIELDS.keys() | ({"reset"} if not persisted else set())):
        raise ValueError("Unknown settings or invalid settings object")
    sections = {}
    if "reset" in payload:
        _boolean(payload["reset"], "reset")
    for section, fields in _SETTING_FIELDS.items():
        if section not in payload:
            continue
        values = payload[section]
        clear_flags = {"clear_api_key", "clear_api_keys"} if section == "llm" and not persisted else set()
        if not isinstance(values, dict) or values.keys() - (fields.keys() | clear_flags):
            raise ValueError(f"Unknown fields or invalid object in {section} settings")
        sections[section] = {
            name: _boolean(value, name) if name in clear_flags else fields[name](value)
            for name, value in values.items()
        }
    return sections


def _validate_public_settings(
    overrides: dict[str, dict[str, Any]], secrets: tuple[str, ...], *, managed: bool = False,
) -> None:
    # Keep credentials out of public overrides so rotating a key cannot unmask it.
    redactor = _Redactor(secrets)
    for values in overrides.values():
        for name, value in values.items():
            if name == "api_key" or not isinstance(value, str):
                continue
            public = value
            if name == "base_url" and not managed:
                parts = urlsplit(value)
                names = [part.partition("=")[0] for part in parts.query.split("&")]
                public = "\n".join((parts._replace(query="").geturl(), *names))
            if redactor.text(public) != public:
                raise ValueError(f"{name} must not contain an API key")


def _validate_probe_host(host: str) -> None:
    try:
        address = ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        return
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_link_local or address.is_unspecified:
        raise ValueError("Connection probes cannot target link-local or unspecified addresses")
    if str(address) in {"fd00:ec2::254", "100.100.100.200"}:
        raise ValueError("Connection probes cannot target cloud metadata addresses")


def _probe_models(url: str, key: str, timeout: int) -> tuple[int, bytes]:
    parts = urlsplit(url)
    host = (parts.hostname or "").encode("idna").decode()
    _validate_probe_host(host)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    deadline = time.monotonic() + timeout
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for _, _, _, _, sockaddr in addresses:
        _validate_probe_host(str(sockaddr[0]))
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    last_error: OSError = OSError("No address available for the connection probe")
    # Connect to a validated DNS answer directly and keep the original host for HTTP and TLS.
    for family, socktype, protocol, _, sockaddr in addresses:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        with ExitStack() as stack:
            sock = stack.enter_context(socket.socket(family, socktype, protocol))
            sock.settimeout(remaining)
            try:
                sock.connect(sockaddr)
            except OSError as exc:
                last_error = exc
                continue
            if parts.scheme == "https":
                sock = stack.enter_context(ssl.create_default_context().wrap_socket(sock, server_hostname=host))
            connection = HTTPConnection(host, port)
            connection.sock = sock
            stack.callback(connection.close)
            connection.request("GET", target, headers=headers)
            with connection.getresponse() as response:
                if not (200 <= response.status < 300 or 400 <= response.status < 500):
                    return response.status, b""
                body = bytearray()
                while len(body) <= _PROBE_LIMIT and not response.isclosed():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    sock.settimeout(remaining)
                    chunk = response.read1(_PROBE_LIMIT + 1 - len(body))
                    if not chunk:
                        break
                    body.extend(chunk)
                return response.status, bytes(body)
    raise last_error


def _probe_error(body: bytes) -> tuple[str, str]:
    try:
        payload = parse_json(body, _PROBE_LIMIT)
    except (MCPProtocolError, MCPTransportError):
        return "", ""
    if not isinstance(payload, dict):
        return "", ""
    error = payload.get("error")
    message = error.get("message") if isinstance(error, dict) else error
    if not isinstance(message, str):
        message = payload.get("message")
    if not isinstance(message, str):
        return "", ""
    code = error.get("code", payload.get("code")) if isinstance(error, dict) else payload.get("code")
    return message, code if isinstance(code, str) else ""


def _model_found(body: bytes, model: str) -> bool | None:
    try:
        payload = parse_json(body, _PROBE_LIMIT)
    except (MCPProtocolError, MCPTransportError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        return None
    return any(isinstance(item, dict) and item.get("id") == model for item in payload["data"])


def _run_docker(
    context: str, command: list[str], *, capture_output: bool, text: bool,
    timeout: int, env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, capture_output=capture_output, text=text, timeout=timeout, check=False,
        env={**env, "DOCKER_CONTEXT": context},
    )


class DesktopStudioService:
    """Manage settings, local Solve jobs, MCP discovery, and Docker maintenance."""

    def __init__(
        self, repo: str | Path = ".", runs_dir: str | Path = "runs", *,
        llm_factory: Callable[[HarnessConfig], LLMClient] | None = None,
        settings_path: Path | None = None, probe_fn: Probe | None = None,
        max_concurrent_jobs: int = 4,
        load_workspace_dotenv: bool = True, restricted: bool = False,
        no_persist_secrets: bool = False, approval_timeout: float = 120.0,
    ) -> None:
        if type(max_concurrent_jobs) is not int or max_concurrent_jobs < 1:
            raise ValueError("max_concurrent_jobs must be a positive integer")
        if not math.isfinite(approval_timeout) or approval_timeout <= 0:
            raise ValueError("approval_timeout must be finite and positive")
        self.repo = _local_repo(repo)
        self.runs_dir = Path(runs_dir).expanduser().resolve()
        self._llm_factory = llm_factory
        self._changed = Condition()
        self._started = time.monotonic()
        self._recent_errors: deque[dict[str, Any]] = deque(maxlen=20)
        self._stage_timings: deque[dict[str, Any]] = deque(maxlen=30)
        self._jobs: dict[str, _Job] = {}
        self._max_concurrent_jobs = max_concurrent_jobs
        self._active_jobs: dict[str, _Job] = {}
        self._workers: dict[str, Thread] = {}
        self._git_locks: WeakValueDictionary[Path, LockType] = WeakValueDictionary()
        self._git_writers: dict[Path, str] = {}
        self._rolling_back: set[Path] = set()
        self._approvals: dict[str, _Approval] = {}
        self._approval_timeout = approval_timeout
        self._closing = False
        self._files_lock = Lock()
        self._terminal_cwd: tuple[str, ...] = ()
        self._terminal_run: _TerminalRun | None = None
        self._auth_token = ""
        self._restricted = restricted
        self._managed_secrets = no_persist_secrets or restricted or os.getenv("HARNESS_DESKTOP_NO_PERSIST_SECRETS") == "1"
        self._credentials: dict[str, tuple[str, tuple[str, ...]]] = {}
        self._probe = probe_fn if probe_fn is not None else _probe_models
        self._probe_slots = BoundedSemaphore(4)
        self._env = ChainMap(os.environ)
        if load_workspace_dotenv and not self._restricted:
            self._env.maps.append(_dotenv(self.repo))
        self._settings_path = _settings_file(settings_path) if settings_path is not None else None
        if self._settings_path is not None:
            if self._settings_path.is_relative_to(self.runs_dir):
                raise ValueError("settings_file must be outside the runs directory")
            if self._settings_path.name in {
                "budget.sqlite", "budget.sqlite-shm", "budget.sqlite-wal", RECONCILIATION_MARKER,
            }:
                raise ValueError("settings_file must be separate from the budget ledger")
            if self._settings_path.name in HISTORY_FILES:
                raise ValueError("settings_file must be separate from Solve history")
        self._overrides = _read_settings(self._settings_path) if self._settings_path is not None else {}
        self._legacy_secrets: tuple[str, ...] = ()
        if self._managed_secrets and (llm := self._overrides.get("llm")) is not None:
            self._legacy_secrets = (llm.pop("api_key", ""), *llm.pop("api_keys", ()))
            self._legacy_secrets = tuple(filter(None, self._legacy_secrets))
            if not llm:
                del self._overrides["llm"]
        config, _, _ = self._config()
        _validate_public_settings(self._overrides, config.llm.resolved_api_keys())
        self._budget = BudgetLedger(self._settings_path.parent / "budget.sqlite" if self._settings_path else ":memory:")
        self._workspace_key = workspace_key(self.repo)
        self._history = DesktopHistoryStore(
            self._settings_path, limit=_FINISHED_JOB_LIMIT,
            read_only=restricted and self._settings_path is not None and self._settings_path.is_relative_to(self.repo),
        )
        self._restored_jobs = {
            job["job_id"]: job for job in self._history.recover_workspace(self._workspace_key, limit=_FINISHED_JOB_LIMIT)
        }

    def _require_trusted_workspace(self) -> None:
        if self._restricted:
            raise PermissionError("Workspace is in restricted mode; trust the workspace to run code or modify files")

    def record_diagnostic_stage(
        self, stage: str, started: float, status_code: int | None, *, ok: bool, error_code: str | None = None,
    ) -> None:
        if stage not in {"http", "solve", "provider_probe"}:
            return
        timestamp = utc_now_iso()
        with self._changed:
            self._stage_timings.append({
                "stage": stage, "duration_ms": int((time.monotonic() - started) * 1000),
                "status_code": status_code, "ok": ok, "timestamp": timestamp,
            })
            if not ok:
                fallback = {"http": "request_failed", "solve": "solve_failed", "provider_probe": "provider_error"}
                code = error_code if error_code in _DIAGNOSTIC_ERRORS else fallback[stage]
                assert code is not None
                # A provider response, request body or task can contain arbitrary workspace data.
                # Emit a short message derived from the error code instead of copying that data.
                summary = redact_diagnostic_text(_Redactor(self._secrets()).text(_DIAGNOSTIC_ERRORS[code]))
                self._recent_errors.append({
                    "timestamp": timestamp, "error_code": code, "status_code": status_code,
                    "component": stage, "summary": summary,
                })

    def diagnostics(self) -> dict[str, Any]:
        with self._changed:
            cfg, _, _ = self._config()
            keys = tuple(key for key in self._secrets() if key)
            errors = [
                {**error, "summary": redact_diagnostic_text(redact_api_keys(error["summary"], keys), keys)}
                for error in self._recent_errors
            ]
            timings = list(self._stage_timings)
            count = self._history.persisted_count(self._workspace_key)
            degraded = self._history.degraded
            active_job_count = len(self._active_jobs)
        budget = self._budget.summary(
            daily_limit_usd=cfg.daily_max_cost_usd, monthly_limit_usd=cfg.monthly_max_cost_usd,
        )
        return {
            "schema_version": 1,
            "app_backend_version": __version__,
            "platform": sys.platform,
            "python_version": ".".join(map(str, sys.version_info[:3])),
            "restricted": self._restricted,
            "uptime_ms": int((time.monotonic() - self._started) * 1000),
            "git_status": self.check_git()["status"],
            "llm_configured": bool(cfg.llm.resolved_api_keys()) or is_loopback_url(cfg.llm.base_url),
            "history": {"schema_version": _HISTORY_VERSION, "persisted_count": count, "degraded": degraded,
                        "degraded_reason": "storage_unavailable" if degraded else None},
            "budget": {
                "daily_limit_configured": cfg.daily_max_cost_usd is not None,
                "monthly_limit_configured": cfg.monthly_max_cost_usd is not None,
                "reconciliation_required": budget.get("reconciliation_required", False),
                "unreconciled_count": budget.get("unreconciled_count", 0),
            },
            "active_job_count": active_job_count,
            "stage_timings": timings,
            "recent_errors": errors,
        }

    def _secrets(self) -> tuple[str, ...]:
        with self._changed:
            llm = self._overrides.get("llm", {})
            return (
                self._auth_token, llm.get("api_key", ""), *llm.get("api_keys", ()),
                *self._legacy_secrets,
                *(key for primary, secondary in self._credentials.values() for key in (primary, *secondary)),
                *_url_secrets(llm.get("base_url", "")),
                *(key for env in self._env.maps for key in (
                    env.get("LLM_API_KEY", "").strip(),
                    *parse_api_keys(env.get("LLM_API_KEYS", "")),
                    *_url_secrets(env.get("LLM_BASE_URL", "")),
                )),
                *(value for env in self._env.maps for name, raw in env.items()
                  if _SECRET_ENV_NAME.search(name) and len(value := raw.strip()) >= 8),
            )

    def _config(self, *, model: str | None = None) -> tuple[HarnessConfig, float, str]:
        cfg, rate, context = _merge_settings(self._env, self._overrides, model=model)
        if self._managed_secrets:
            cfg.llm.api_key = ""
            cfg.llm.api_keys = ()
        credentials = self._credentials.get(_normalized_base_url(cfg.llm.base_url))
        if credentials is not None:
            cfg.llm.api_key, cfg.llm.api_keys = credentials
        return cfg, rate, context

    def _refresh_redactors(self) -> None:
        secrets = self._secrets()
        if self._terminal_run is not None:
            self._terminal_run.secrets.update(secrets)
        for job in self._active_jobs.values():
            job.redactor = _Redactor((*job.redactor.secrets, *secrets))

    def set_credentials(
        self, *, base_url: str, api_key: str = "", api_keys: str | list[str] | None = None,
    ) -> dict[str, Any]:
        url = _normalized_base_url(base_url)
        primary = _api_key(api_key, "api_key")
        secondary = tuple(_api_keys(api_keys)) if api_keys is not None else ()
        with self._changed:
            if self._closing:
                raise SolveConflictError("Desktop service is shutting down")
            _validate_public_settings(self._overrides, (primary, *secondary), managed=self._managed_secrets)
            if primary or secondary:
                self._credentials[url] = primary, secondary
            else:
                self._credentials.pop(url, None)
            self._refresh_redactors()
        return {"configured": bool(primary or secondary)}

    def pending_approvals(self) -> list[dict[str, str | None]]:
        with self._changed:
            return [
                approval.details.copy() for approval in self._approvals.values()
                if approval.decision is None and approval.rejection() is None
            ]

    def decide_approval(self, approval_id: str, *, decision: str) -> dict[str, str]:
        self._require_trusted_workspace()
        _choice(decision, "decision", ("allow_once", "deny"))
        with self._changed:
            approval = self._approvals[approval_id]
            if approval.decision is not None or self._closing or approval.rejection() is not None:
                raise SolveConflictError("Approval is no longer pending")
            approval.decision = decision
            self._changed.notify_all()
        return {"id": approval_id, "decision": decision}

    def _approve_command(
        self, command: str, cwd: str, stop: StopEvent, *,
        job: _Job | None = None, publish: Callable[[Event], None] | None = None,
        disconnected: Callable[[], bool] | None = None,
        reason: str | None = None,
    ) -> None:
        if reason is None:
            dangerous, reason = classify_command_risk(command)
            if not dangerous:
                return
        now = datetime.now(UTC)
        approval_id = uuid4().hex
        with self._changed:
            if self._closing or stop.is_set():
                raise PermissionError("Command approval cancelled")
            redactor = job.redactor if job else _Redactor(self._secrets())
            details = {
                "id": approval_id, "source": "solve" if job else "terminal", "job_id": job.id if job else None,
                "command": redactor.text(command), "reason": reason, "cwd": redactor.text(cwd),
                "created_at": now.isoformat(), "expires_at": (now + timedelta(seconds=self._approval_timeout)).isoformat(),
            }
            approval = _Approval(details, time.monotonic() + self._approval_timeout, stop, disconnected)
            self._approvals[approval_id] = approval
            self._changed.notify_all()

        def emit(event_type: str, payload: dict[str, Any]) -> None:
            if job is not None and publish is not None:
                publish(_ApprovalEvent(job.id, "local", job.steps, EventType.CHECKPOINT, payload,
                                       approval_type=event_type))

        resolution = "cancelled"
        try:
            emit("approval_required", details)
            with self._changed:
                while not self._closing:
                    auto_rejection = approval.rejection()
                    if auto_rejection is not None or approval.decision is not None:
                        resolution = auto_rejection or approval.decision or "deny"
                        break
                    remaining = approval.deadline - time.monotonic()
                    self._changed.wait(min(remaining, .1) if disconnected is not None else remaining)
        finally:
            with self._changed:
                self._approvals.pop(approval_id, None)
                self._changed.notify_all()
            emit("approval_resolved", {
                "id": approval_id, "decision": "allow_once" if resolution == "allow_once" else "deny",
                "resolution": resolution,
            })
        if resolution != "allow_once":
            raise PermissionError(f"Command approval {resolution}")

    @contextmanager
    def _workspace_directory(
        self, parts: tuple[str, ...], *, create: bool = False,
    ) -> Iterator[int]:
        # Every component is opened relative to its already-open parent.
        if os.name != "posix":
            raise ValueError("Secure workspace filesystem access is unavailable")
        with ExitStack() as stack:
            try:
                fd = os.open(self.repo, _DIRECTORY_FLAGS)
                stack.callback(os.close, fd)
                for part in parts:
                    if create:
                        with suppress(FileExistsError):
                            os.mkdir(part, dir_fd=fd)
                    child = os.open(part, _DIRECTORY_FLAGS, dir_fd=fd)
                    stack.callback(os.close, child)
                    fd = child
                yield fd
            except FileExistsError:
                raise ValueError("Destination already exists") from None
            except OSError:
                raise ValueError("Unable to access workspace path") from None

    def _upgrade_path(self, path: Path, *, include_parent: bool = False) -> bool:
        if self._settings_path is None:
            return False
        for name in _UPGRADE_FILES:
            private = self._settings_path.with_name(name)
            if path.is_relative_to(private) or (include_parent and private.is_relative_to(path)):
                return True
        return False

    def _file_parts(self, value: str, *, root: bool = False, include_parent: bool = False) -> tuple[str, ...]:
        parts = _workspace_parts(value, dotenv=True, root=root)
        if os.name != "posix" and any(not _valid_windows_path_part(part) for part in parts):
            raise ValueError("Expected a relative workspace path")
        if self._upgrade_path(self.repo.joinpath(*parts), include_parent=include_parent):
            raise ValueError("Path is protected")
        return parts

    def _windows_path(self, path: Path, *, include_parent: bool = False) -> Path:
        self._file_parts(path.relative_to(self.repo).as_posix(), root=True, include_parent=include_parent)
        resolved = _resolve_without_reparse_points(path, self.repo)
        self._file_parts(resolved.relative_to(self.repo).as_posix(), root=True, include_parent=include_parent)
        return resolved

    @contextmanager
    def _windows_directory(self, parts: tuple[str, ...], *, create: bool = False) -> Iterator[Path]:
        directory = self.repo
        with ExitStack() as stack:
            if create:
                stack.enter_context(_pin_windows_directory(directory))
                for part in parts:
                    directory = self._windows_path(directory / part)
                    directory.mkdir(exist_ok=True)
                    stack.enter_context(_pin_windows_directory(directory, parent_pinned=True))
            else:
                directory = self._windows_path(directory.joinpath(*parts))
                stack.enter_context(_pin_windows_directory(directory))
            yield self._windows_path(directory)

    def _windows_file_stat(self, path: Path, *, allow_directory: bool = True) -> os.stat_result:
        info = self._windows_path(path).lstat()
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Reparse points are not allowed in workspace paths")
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
            return info
        if allow_directory and stat.S_ISDIR(info.st_mode):
            return info
        raise ValueError("Expected a regular workspace file without hard links or a directory")

    @staticmethod
    def _entry_metadata(name: str, path: str, info: os.stat_result) -> dict[str, Any] | None:
        if stat.S_ISDIR(info.st_mode):
            kind = "dir"
        elif stat.S_ISREG(info.st_mode):
            kind = "file"
        else:
            return None
        return {"name": name, "path": path, "kind": kind, "size": info.st_size, "mtime": info.st_mtime}

    def _windows_entries(self, parts: tuple[str, ...]) -> Generator[dict[str, Any]]:
        with self._windows_directory(parts) as directory:
            for name in sorted(os.listdir(directory)):
                try:
                    info = self._windows_file_stat(directory / name)
                except (OSError, ValueError):
                    continue
                entry = self._entry_metadata(name, "/".join((*parts, name)), info)
                if entry is not None:
                    yield entry

    def _windows_search_files(self, query: str) -> list[dict[str, Any]]:
        matches: list[dict[str, Any]] = []
        with ExitStack() as stack:
            pending = [stack.enter_context(closing(self._windows_entries(())))]
            while pending and len(matches) < _SEARCH_LIMIT:
                try:
                    entry = next(pending[-1], None)
                except OSError:
                    entry = None
                if entry is None:
                    pending.pop()
                    continue
                name = entry["name"].casefold()
                if name in _SEARCH_SKIP:
                    continue
                if query in name:
                    matches.append(entry)
                if entry["kind"] == "dir" and len(matches) < _SEARCH_LIMIT:
                    parts = tuple(entry["path"].split("/"))
                    pending.append(stack.enter_context(closing(self._windows_entries(parts))))
        return matches

    def _windows_tree(self, path: Path) -> Iterator[tuple[Path, os.stat_result]]:
        """Validate descendants before yielding each directory in postorder."""
        pending = [(path, False)]
        while pending:
            child, visited = pending.pop()
            info = self._windows_file_stat(child)
            if stat.S_ISDIR(info.st_mode) and not visited:
                with _pin_windows_directory(child):
                    if not os.path.samestat(info, self._windows_file_stat(child)):
                        raise ValueError("Workspace path changed")
                    pending.append((child, True))
                    pending.extend((child / name, False) for name in os.listdir(child))
            else:
                yield child, info

    def _file_entry(self, fd: int, name: str, path: str) -> dict[str, Any] | None:
        if self._upgrade_path(self.repo / path):
            return None
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        return self._entry_metadata(name, path, info)

    def list_files(self, rel_path: str = "", *, query: str = "") -> dict[str, Any]:
        parts = self._file_parts(rel_path, root=True)
        if not isinstance(query, str):
            raise TypeError("query must be a string")
        entries: list[dict[str, Any]] = []
        with self._files_lock:
            if os.name != "posix":
                with _windows_files_access():
                    if query:
                        with self._windows_directory(parts) as directory:
                            if not directory.is_dir():
                                raise ValueError("Expected a workspace directory")
                        entries = self._windows_search_files(query.casefold())
                    else:
                        entries = list(self._windows_entries(parts))
            else:
                with self._workspace_directory(parts) as fd:
                    if query:
                        with self._workspace_directory(()) as root_fd:
                            entries = self._search_files(root_fd, query.casefold())
                    else:
                        for name in os.listdir(fd):
                            if not _protected_name(name, dotenv=True):
                                entry = self._file_entry(fd, name, "/".join((*parts, name)))
                                if entry is not None:
                                    entries.append(entry)
        entries.sort(key=lambda entry: (entry["kind"] != "dir", entry["name"]))
        return _Redactor(self._secrets()).mapping({
            "path": "/".join(parts), "parent": "/".join(parts[:-1]) if parts else None,
            "entries": entries,
        }, redact_keys=False)

    def _search_files(self, root_fd: int, query: str) -> list[dict[str, Any]]:
        matches: list[dict[str, Any]] = []
        pending = [(root_fd, "", iter(sorted(os.listdir(root_fd))))]
        try:
            while pending and len(matches) < _SEARCH_LIMIT:
                fd, path, names = pending[-1]
                name = next(names, None)
                if name is None:
                    pending.pop()
                    if fd != root_fd:
                        os.close(fd)
                    continue
                if _protected_name(name, dotenv=True) or name.casefold() in _SEARCH_SKIP:
                    continue
                relative = f"{path}/{name}" if path else name
                entry = self._file_entry(fd, name, relative)
                if entry is None:
                    continue
                if query in name.casefold():
                    matches.append(entry)
                if entry["kind"] == "dir" and len(matches) < _SEARCH_LIMIT:
                    try:
                        child = os.open(name, _DIRECTORY_FLAGS, dir_fd=fd)
                    except OSError:
                        continue
                    try:
                        pending.append((child, relative, iter(sorted(os.listdir(child)))))
                    except BaseException:
                        os.close(child)
                        raise
        finally:
            for fd, _, _ in reversed(pending):
                if fd != root_fd:
                    os.close(fd)
        return matches

    def read_file(self, rel_path: str) -> dict[str, Any]:
        parts = self._file_parts(rel_path)
        name = parts[-1]
        with self._files_lock, ExitStack() as stack:
            expected = None
            if os.name != "posix":
                stack.enter_context(_windows_files_access())
                directory = stack.enter_context(self._windows_directory(parts[:-1]))
                target = self._windows_path(directory / name)
                expected = self._windows_file_stat(target, allow_directory=False)
                fd = _open_without_symlinks(target, root=self.repo)
            else:
                parent = stack.enter_context(self._workspace_directory(parts[:-1]))
                _workspace_stat(parent, name, allow_directory=False)
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or (expected is not None and not os.path.samestat(expected, info))):
                    raise ValueError("Expected a regular workspace file without hard links")
                if info.st_size > _FILE_LIMIT:
                    raise ValueError("File exceeds 512 KiB")
                raw = source.read(_FILE_LIMIT + 1)
                if len(raw) > _FILE_LIMIT:
                    raise ValueError("File exceeds 512 KiB")
        binary = b"\0" in raw
        content = ""
        if not binary:
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError:
                binary = True
        return _Redactor(self._secrets()).mapping({
            "path": "/".join(parts), "name": name, "size": info.st_size, "mtime": info.st_mtime,
            "is_binary": binary, "truncated": False, "content": content,
        }, redact_keys=False)

    def write_file(self, rel_path: str, content: str) -> dict[str, Any]:
        self._require_trusted_workspace()
        parts = self._file_parts(rel_path)
        if not isinstance(content, str):
            raise TypeError("content must be a UTF-8 string")
        try:
            raw = content.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("content must be a UTF-8 string") from None
        if len(raw) > _FILE_LIMIT:
            raise ValueError("Content exceeds 512 KiB")
        name = parts[-1]
        with self._files_lock, ExitStack() as stack:
            mode = 0o600
            if os.name != "posix":
                stack.enter_context(_windows_files_access())
                directory = stack.enter_context(self._windows_directory(parts[:-1], create=True))
                target = self._windows_path(directory / name)
                with suppress(FileNotFoundError):
                    mode = self._windows_file_stat(target, allow_directory=False).st_mode & 0o777
                info = _atomic_file_write(target, raw, mode=mode)
            else:
                parent = stack.enter_context(self._workspace_directory(parts[:-1], create=True))
                with suppress(FileNotFoundError):
                    mode = _workspace_stat(parent, name, allow_directory=False).st_mode & 0o777
                info = _atomic_file_write(name, raw, mode=mode, parent_fd=parent)
        return _Redactor(self._secrets()).mapping({
            "path": "/".join(parts), "size": info.st_size, "mtime": info.st_mtime,
        }, redact_keys=False)

    def create_directory(self, rel_path: str) -> dict[str, Any]:
        self._require_trusted_workspace()
        parts = self._file_parts(rel_path)
        access = (self._workspace_directory(parts, create=True) if os.name == "posix"
                  else self._windows_directory(parts, create=True))
        with self._files_lock, _windows_files_access(), access:
            pass
        return _Redactor(self._secrets()).mapping({"path": "/".join(parts)}, redact_keys=False)

    def rename_path(self, rel_path: str, new_path: str) -> dict[str, Any]:
        self._require_trusted_workspace()
        source = self._file_parts(rel_path, include_parent=True)
        destination = self._file_parts(new_path)
        with self._files_lock:
            if os.name != "posix":
                with (_windows_files_access(), self._windows_directory(source[:-1]) as src_parent,
                      self._windows_directory(destination[:-1]) as dst_parent):
                    src = self._windows_path(src_parent / source[-1], include_parent=True)
                    dst = self._windows_path(dst_parent / destination[-1])
                    info = self._windows_file_stat(src)
                    if stat.S_ISDIR(info.st_mode):
                        for _ in self._windows_tree(src):
                            pass
                    if not os.path.samestat(info, self._windows_file_stat(src)):
                        raise ValueError("Workspace path changed")
                    # Windows os.rename fails atomically if the destination exists.
                    if os.path.lexists(dst):
                        raise FileExistsError(dst)
                    os.rename(src, dst)
            else:
                with self._workspace_directory(source[:-1]) as src_fd:
                    info = _workspace_stat(src_fd, source[-1])
                    if stat.S_ISDIR(info.st_mode):
                        for _ in _workspace_tree(src_fd, source[-1]):
                            pass
                    with self._workspace_directory(destination[:-1]) as dst_fd:
                        _rename_exclusive(src_fd, source[-1], dst_fd, destination[-1])
        return _Redactor(self._secrets()).mapping({"path": "/".join(destination)}, redact_keys=False)

    def delete_path(self, rel_path: str) -> dict[str, Any]:
        self._require_trusted_workspace()
        parts = self._file_parts(rel_path, include_parent=True)
        name = parts[-1]
        with self._files_lock:
            if os.name != "posix":
                with _windows_files_access(), self._windows_directory(parts[:-1]) as directory:
                    target = self._windows_path(directory / name, include_parent=True)
                    # Check for protected descendants before the first removal.
                    for child, previous in list(self._windows_tree(target)):
                        with _pin_windows_directory(child.parent):
                            info = self._windows_file_stat(child)
                            if not os.path.samestat(previous, info):
                                raise ValueError("Workspace path changed")
                            if stat.S_ISDIR(info.st_mode):
                                child.rmdir()
                            else:
                                child.unlink()
            else:
                with self._workspace_directory(parts[:-1]) as fd:
                    if stat.S_ISDIR(_workspace_stat(fd, name).st_mode):
                        # Check the whole tree before starting a destructive operation.
                        for _ in _workspace_tree(fd, name):
                            pass
                        for parent, child_name, is_dir in _workspace_tree(fd, name):
                            if is_dir:
                                os.rmdir(child_name, dir_fd=parent)
                            else:
                                os.unlink(child_name, dir_fd=parent)
                    else:
                        os.unlink(name, dir_fd=fd)
        return _Redactor(self._secrets()).mapping({"deleted": "/".join(parts)}, redact_keys=False)

    def terminal_status(self) -> dict[str, Any]:
        with self._changed:
            run = self._terminal_run
            return _Redactor(self._secrets()).mapping({
                "cwd": "/".join(self._terminal_cwd), "running": run is not None,
                "active_cmd_id": run.id if run else None,
            }, redact_keys=False)

    def exec_terminal(
        self, command: str, *, cwd: str | None = None, timeout_seconds: int = 60,
    ) -> dict[str, Any]:
        return self._exec_terminal(command, cwd=cwd, timeout_seconds=timeout_seconds)

    def _exec_terminal(
        self, command: str, *, cwd: str | None = None, timeout_seconds: int = 60,
        disconnected: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        self._require_trusted_workspace()
        if not isinstance(command, str) or not command.strip() or "\0" in command:
            raise ValueError("command must be a non-empty string")
        if type(timeout_seconds) is not int or not 1 <= timeout_seconds <= 300:
            raise ValueError("timeout_seconds must be an integer from 1 to 300")
        if os.name != "posix":
            raise ValueError("Terminal workspace sandbox is unavailable")
        cd = _standalone_cd(command)
        started = time.monotonic()
        with self._changed:
            if self._closing or self._terminal_run is not None or self._rolling_back:
                raise SolveConflictError("Terminal is busy or the service is shutting down")
            require_approval = self._config()[0].require_command_approval
            directory = self._terminal_cwd if cwd is None else _workspace_parts(cwd)
            with self._workspace_directory(directory):
                if cd is not None:
                    target = directory if cd else ()
                    for component in Path(cd).parts:
                        target = _workspace_parts(component, base=target, allow_parent=True)
                        # Validate before processing a later '..' component.
                        with self._workspace_directory(target):
                            pass
                    self._terminal_cwd = directory = target
            redactor = _Redactor(self._secrets())
            run = _TerminalRun(set(redactor.secrets))
            self._terminal_run = run

        try:
            output = bytearray()
            timed_out = truncated = False
            exit_code = 0
            if cd is None:
                environment = _clean_subprocess_env({
                    "PATH": os.defpath, "HOME": str(self.repo), "LANG": "C.UTF-8",
                    "TMPDIR": str(self.repo),
                })
                workdir = self.repo.joinpath(*directory)
                shell_command = command
                if require_approval:
                    self._approve_command(command, str(workdir), run.stop, disconnected=disconnected)
                    if not classify_command_risk(command)[0] and (argv := _read_only_argv(command)):
                        shell_command = shlex.join(argv)
                    started = time.monotonic()
                with self._workspace_directory(directory):
                    try:
                        process = subprocess.Popen(
                            _terminal_argv(self.repo, workdir, shell_command), cwd=workdir, env=environment,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            start_new_session=True,
                        )
                    except (OSError, UnicodeError):
                        raise ValueError("Unable to start workspace terminal") from None
                with process:
                    try:
                        output, timed_out, truncated = _capture_terminal(
                            process, run.stop, started + timeout_seconds,
                            _OUTPUT_LIMIT + redactor.max_variant_bytes + 4,
                        )
                    finally:
                        _stop_process_group(process)
                    exit_code = process.returncode
        finally:
            with self._changed:
                cancelled = run.stop.is_set()
                run.secrets.update(self._secrets())
                self._terminal_run = None
                run.done.set()
                self._changed.notify_all()
        final_redactor = _Redactor(run.secrets)
        safe_output, clipped = final_redactor.terminal_output(output, truncated=truncated)
        result = final_redactor.mapping({
            "cmd_id": run.id, "command": command, "cwd": "/".join(directory),
            "exit_code": exit_code, "timed_out": timed_out,
            "cancelled": cancelled, "truncated": truncated or clipped,
            "duration_ms": int((time.monotonic() - started) * 1000),
        }, redact_keys=False)
        result["output"] = safe_output
        return result

    def cancel_terminal(self) -> dict[str, Any]:
        with self._changed:
            run = self._terminal_run
            if run is not None:
                run.stop.set()
                self._changed.notify_all()
        if run is not None:
            run.done.wait()
        return _Redactor(self._secrets()).mapping({
            "cancelled": run is not None, "active_cmd_id": run.id if run else None,
        }, redact_keys=False)

    def _settings_snapshot(self, cfg: HarnessConfig, rate: float, docker_context: str) -> dict[str, Any]:
        redactor = _Redactor(self._secrets())
        keys = cfg.llm.resolved_api_keys()
        hint = ""
        if keys:
            suffix = f"...{keys[0][-4:]}"
            hint = suffix if not self._managed_secrets and len(keys[0]) > 8 and redactor.text(suffix) == suffix else "configured"
        llm = {
            "api_key_configured": bool(keys), "api_key_hint": hint, "api_key_count": len(keys),
            "usd_to_cny": rate,
            **{f"{cost}_cny": getattr(cfg.llm, f"{cost}_usd") * rate for cost in _RATE_FIELDS},
        }
        result: dict[str, Any] = {}
        for section, values in (("llm", cfg.llm), ("harness", cfg),
                                ("context", cfg.context), ("sandbox", cfg.sandbox)):
            result[section] = {
                name: redactor.clean(getattr(values, name))
                for name in _SETTING_FIELDS[section]
                if hasattr(values, name) and name not in ("api_key", "api_keys")
            }
        result["llm"].update({key: redactor.clean(value) for key, value in llm.items()})
        result["sandbox"]["docker_context"] = redactor.text(docker_context)
        result["model_presets"] = redactor.clean(_MODEL_PRESETS)
        result["provider_presets"] = redactor.clean(_provider_presets(rate))
        result["has_saved_overrides"] = bool(self._overrides)
        return result

    def get_settings(self) -> dict[str, Any]:
        with self._changed:
            return self._settings_snapshot(*self._config())

    def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        updates = _validate_settings(payload)
        with self._changed:
            if updates.get("sandbox") or (payload.get("reset") and self._overrides.get("sandbox")):
                self._require_trusted_workspace()
            overrides = {} if payload.get("reset") else deepcopy(self._overrides)
            if not payload.get("reset"):
                for section, values in updates.items():
                    saved = overrides.setdefault(section, {})
                    saved.update({
                        name: value for name, value in values.items()
                        if name not in ("clear_api_key", "clear_api_keys", "api_key", "api_keys")
                    })
                    if section == "llm" and not self._managed_secrets:
                        for key in ("api_key", "api_keys"):
                            if values.get(f"clear_{key}"):
                                saved.pop(key, None)
                            elif values.get(key):
                                saved[key] = values[key]
                    if not saved:
                        del overrides[section]
            effective = _merge_settings(self._env, overrides)
            previous_llm = self._overrides.get("llm", {})
            url = _normalized_base_url(effective[0].llm.base_url)
            new_credentials: tuple[str, tuple[str, ...]] | None = None
            if self._managed_secrets and not payload.get("reset"):
                llm_updates = updates.get("llm", {})
                primary, secondary = self._credentials.get(url, ("", ()))
                primary = "" if llm_updates.get("clear_api_key") else llm_updates.get("api_key") or primary
                secondary = (() if llm_updates.get("clear_api_keys")
                             else tuple(llm_updates.get("api_keys") or secondary))
                new_credentials = primary, secondary
            _validate_public_settings(overrides, (
                previous_llm.get("api_key", ""), *previous_llm.get("api_keys", ()),
                *effective[0].llm.resolved_api_keys(),
                *(key for primary, secondary in self._credentials.values() for key in (primary, *secondary)),
                *((new_credentials[0], *new_credentials[1]) if new_credentials else ()),
                *self._legacy_secrets,
            ), managed=self._managed_secrets)
            if self._settings_path is not None and overrides != self._overrides:
                if self._settings_path.is_relative_to(self.repo):
                    self._require_trusted_workspace()
                path = _settings_file(self._settings_path)
                if self._managed_secrets and {"api_key", "api_keys"} & _read_settings(path).get("llm", {}).keys():
                    raise SolveConflictError("Unlock credential storage to migrate the saved API keys before editing settings")
                _write_settings(path, overrides)
            self._overrides = overrides
            if new_credentials is not None:
                if any(new_credentials):
                    self._credentials[url] = new_credentials
                else:
                    self._credentials.pop(url, None)
            self._refresh_redactors()
            return self._settings_snapshot(*self._config())

    def _run_probe(self, url: str, key: str, timeout: int) -> tuple[int, bytes, str]:
        # DNS and slow response headers can outlast a socket timeout. Bound the caller's
        # wait and keep stalled probes from accumulating background threads.
        if not self._probe_slots.acquire(blocking=False):
            raise SolveConflictError("Connection probes are busy")
        result: Future[tuple[int, bytes, str]] = Future()

        def run() -> None:
            try:
                status, body = self._probe(url, key, timeout)
                result.set_result((status, body, f"HTTP {status}"))
            except HTTPError as exc:
                body = b""
                with suppress(OSError, HTTPException), exc:
                    if exc.fp is not None and 400 <= exc.code < 500:
                        body = exc.read(_PROBE_LIMIT + 1)
                result.set_result((exc.code, body, f"HTTP {exc.code}"))
            except Exception as exc:  # noqa: BLE001 - return probe errors to the waiting handler.
                result.set_exception(exc)
            finally:
                self._probe_slots.release()

        try:
            Thread(target=run, name="desktop-llm-probe", daemon=True).start()
        except RuntimeError:
            self._probe_slots.release()
            raise
        return result.result(timeout=timeout)

    def test_llm_connection(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        fields = _SETTING_FIELDS["llm"]
        if payload is None:
            payload = {}
        if not isinstance(payload, dict) or payload.keys() - {"base_url", "model", "api_key", "timeout_seconds"}:
            raise ValueError("Unknown fields or invalid connection test settings")
        candidate = {name: fields[name](value) for name, value in payload.items()}
        with self._changed:
            config, _, _ = self._config()
            llm = config.llm
            base_url = _base_url(candidate.get("base_url", llm.base_url))
            _validate_probe_host(urlsplit(base_url).hostname or "")
            probe_url = _normalized_base_url(base_url)
            if probe_url in self._credentials:
                primary, secondary = self._credentials[probe_url]
                keys = (primary, *secondary) if primary else secondary
            else:
                keys = llm.resolved_api_keys() if (
                    not self._managed_secrets or probe_url == _normalized_base_url(llm.base_url)
                ) else ()
            key = candidate.get("api_key") or (keys[0] if keys else "")
            if not key and not is_loopback_url(base_url):
                raise ValueError("LLM_API_KEY is required for a non-loopback LLM endpoint")
            model = candidate.get("model", llm.model)
            timeout = min(candidate.get("timeout_seconds", llm.timeout_seconds), _PROBE_TIMEOUT)
            redactor = _Redactor((*self._secrets(), key, *_url_secrets(base_url)))
        parts = urlsplit(base_url)
        endpoint = parts._replace(path=f"{parts.path.rstrip('/')}/models").geturl()
        started = time.monotonic()
        status_code = None
        model_found = None
        ok = False
        error_code = None
        try:
            status_code, body, detail = self._run_probe(endpoint, key, timeout)
            ok = 200 <= status_code < 300
            if ok:
                model_found = _model_found(body, model)
            else:
                message, provider_code = _probe_error(body) if 400 <= status_code < 500 else ("", "")
                error_code = classify_error_code(status_code, f"{detail}\n{provider_code}\n{message}")
                if message:
                    safe_message = redact_diagnostic_text(redactor.text(message))
                    detail += ": " + " ".join(safe_message.split())[:240]
        except SolveConflictError:
            raise
        except Exception as exc:  # noqa: BLE001 - surface probe failures as sanitized results.
            reason = exc.reason if isinstance(exc, URLError) else exc
            if isinstance(reason, TimeoutError):
                detail = "Connection timed out"
            elif isinstance(reason, HTTPException):
                detail = "Invalid HTTP response"
            else:
                detail = str(reason)
            error_code = classify_error_code(None, detail)
        self.record_diagnostic_stage("provider_probe", started, status_code, ok=ok, error_code=error_code)
        return {
            "ok": ok, "status_code": status_code, "latency_ms": int((time.monotonic() - started) * 1000),
            "model": redactor.text(model), "model_found": model_found, "detail": redactor.text(detail)[:1000],
            **({"error_code": error_code} if not ok else {}),
        }

    def check_git(self) -> dict[str, Any]:
        executable = shutil.which("git")
        result: dict[str, Any] = {
            "installed": executable is not None, "version": None, "is_repo": None,
            "status": "restricted", "message": "", "branch": None,
        }
        if self._restricted:
            return result
        if executable is None:
            return {**result, "status": "missing_git", "message": "Git is not installed or is unavailable on PATH."}

        env = _clean_subprocess_env(os.environ)
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
            env.pop(name, None)
        env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        try:
            version = subprocess.run(
                [executable, "--version"], env=env, stdin=subprocess.DEVNULL,
                capture_output=True, encoding="utf-8", errors="replace", timeout=5, check=True,
            )
            redactor = _Redactor(self._secrets())
            result["version"] = redactor.text(version.stdout.strip()) or None
            probe = subprocess.run(
                [executable, "-C", str(self.repo), "rev-parse", "--is-inside-work-tree"],
                env=env, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", errors="replace", timeout=5, check=False,
            )
            if probe.returncode == 0 and probe.stdout.strip() == "true":
                git = [executable, "-C", str(self.repo)]
                with suppress(OSError, subprocess.SubprocessError):
                    symbolic = subprocess.run(
                        [*git, "symbolic-ref", "--quiet", "--short", "HEAD"],
                        env=env, stdin=subprocess.DEVNULL, capture_output=True,
                        encoding="utf-8", errors="replace", timeout=5, check=False,
                    )
                    branch = symbolic.stdout if symbolic.returncode == 0 else ""
                    if not branch.strip():
                        head = subprocess.run(
                            [*git, "rev-parse", "--short", "HEAD"],
                            env=env, stdin=subprocess.DEVNULL, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=5, check=False,
                        )
                        sha = head.stdout.strip()
                        branch = f"HEAD@{sha}" if head.returncode == 0 and sha else ""
                    result["branch"] = redactor.text(branch).strip() or None
                return {**result, "status": "ready", "is_repo": True}
            if probe.returncode == 0 or "not a git repository" in probe.stderr.lower():
                return {**result, "status": "not_a_repo", "is_repo": False,
                        "message": "The workspace is not inside a Git work tree."}
        except subprocess.TimeoutExpired:
            return {**result, "status": "permission_denied", "message": "The Git check timed out."}
        except (OSError, subprocess.CalledProcessError):
            pass
        return {**result, "status": "permission_denied", "message": "Git could not inspect the workspace."}

    def status(self) -> dict[str, Any]:
        config_path = next((
            self.repo / name for name in (".mcp.json", ".mcp.json.example")
            if (self.repo / name).is_file()
        ), None)
        with self._changed:
            cfg, rate, _ = self._config()
            llm = cfg.llm
            active_jobs = [job.snapshot(brief=True) for job in reversed(self._active_jobs.values())]
            redactor = _Redactor(self._secrets())
            history = {
                "persisted_count": self._history.persisted_count(self._workspace_key),
                "degraded": self._history.degraded,
                "degraded_reason": self._history.degraded_reason,
            }
        return redactor.mapping({
            "version": __version__,
            "restricted": self._restricted,
            "default_repo": str(self.repo),
            "default_runs_dir": str(self.runs_dir),
            "default_mcp_config": str(config_path) if config_path else None,
            "llm_configured": bool(llm.resolved_api_keys()) or is_loopback_url(llm.base_url),
            "llm_model": llm.model,
            "model": llm.model,
            "llm_base_url": llm.base_url,
            "usd_to_cny": rate,
            "active_job": active_jobs[0] if active_jobs else None,
            "active_jobs": active_jobs,
            "active_job_count": len(active_jobs),
            "max_concurrent_jobs": self._max_concurrent_jobs,
            "git": self.check_git(),
            "history": history,
            "budget": self._budget.summary(
                daily_limit_usd=cfg.daily_max_cost_usd, monthly_limit_usd=cfg.monthly_max_cost_usd,
            ),
        })

    def start_solve(
        self, task: str, *, repo: str | Path | None = None, max_steps: int | None = None,
        max_cost_usd: float | None = None, explorer_mode: str | None = None,
        daily_max_cost_usd: float | None = None, monthly_max_cost_usd: float | None = None,
        model: str | None = None, thinking: str | None = None,
        with_repomap_tool: bool = False, with_verification: bool = False,
        with_compaction: bool | None = None, with_loop_recovery: bool | None = None,
        mcp_config: str | Path | None = None, mcp_strict: bool = False,
    ) -> dict[str, Any]:
        self._require_trusted_workspace()
        workspace = _local_repo(self.repo if repo is None else repo)
        if workspace != self.repo:
            raise ValueError("Solve repo must match the open workspace")
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must be nonempty")
        if explorer_mode not in (None, "preflight", "tool"):
            raise ValueError("explorer_mode must be null, preflight, or tool")
        if thinking not in (None, "", "disabled", "enabled"):
            raise ValueError("thinking must be empty, disabled, or enabled")
        if model is not None:
            model = _string(model, "model")
        if (any(type(flag) is not bool for flag in (with_repomap_tool, with_verification, mcp_strict))
                or any(flag is not None and type(flag) is not bool
                       for flag in (with_compaction, with_loop_recovery))):
            raise ValueError("Solve flags must be booleans")
        git_root = _git_root(workspace)

        with self._changed:
            if self._closing:
                raise SolveConflictError("Desktop service is shutting down")
            if len(self._active_jobs) >= self._max_concurrent_jobs:
                raise SolveConflictError("Too many active Solve jobs")
            cfg, rate, _ = self._config(model=model)
            if self._llm_factory is None and not (cfg.llm.resolved_api_keys() or is_loopback_url(cfg.llm.base_url)):
                raise ValueError("LLM_API_KEY is not configured")
            same_repo = [job for job in self._active_jobs.values() if git_root is not None and job.git_root == git_root]
            if git_root in self._rolling_back or (
                same_repo and (cfg.require_command_approval or any(job.require_approval for job in same_repo))
            ):
                raise SolveConflictError("A Solve or rollback is already running in this Git worktree")
            cfg.max_steps = cfg.max_steps if max_steps is None else max_steps
            if type(cfg.max_steps) is not int or not 1 <= cfg.max_steps <= 100:
                raise ValueError("max_steps must be an integer between 1 and 100")
            task_limit = _number(cfg.max_cost_usd, "max_cost_usd", 0, exclusive=True)
            if max_cost_usd is not None:
                task_limit = min(task_limit, _number(max_cost_usd, "max_cost_usd", 0, exclusive=True))
            cfg.max_cost_usd = task_limit
            for field_name, override in (
                ("daily_max_cost_usd", daily_max_cost_usd), ("monthly_max_cost_usd", monthly_max_cost_usd),
            ):
                if override is not None:
                    override = _number(override, field_name, 0)
                    limit = getattr(cfg, field_name)
                    setattr(cfg, field_name, override if limit is None else min(limit, override))
            if thinking is not None:
                cfg.llm.thinking = thinking
            cfg.sandbox.backend = "local"
            if with_compaction is not None:
                cfg.context.auto_compact = with_compaction
            if with_loop_recovery is not None:
                cfg.recover_tool_loops = with_loop_recovery
            configs = _load_mcp(mcp_config) if mcp_config is not None else {}
            redactor = _Redactor((*self._secrets(), *cfg.llm.resolved_api_keys(),
                                  *_mcp_secrets(configs.values())))
            job = _Job(uuid4().hex, workspace, task, rate, redactor, cfg.llm.model, git_root,
                       cfg.require_command_approval, overlapping=bool(same_repo))
            git_lock = self._git_locks.setdefault(git_root or workspace, Lock())
            worker = Thread(
                name=f"desktop-solve-{job.id}", target=self._run_solve, args=(
                    job, cfg, configs, mcp_strict, explorer_mode, with_repomap_tool, with_verification, git_lock,
                ),
            )
            worker.start()
            for sibling in same_repo:
                sibling.overlapping = True
            self._workers[job.id] = worker
            self._active_jobs[job.id] = self._jobs[job.id] = job
            self._history.upsert_job(self._workspace_key, job.snapshot())
            return job.snapshot()

    def _record(self, job: _Job, event: Event) -> Event:
        payload = job.redactor.mapping(event.payload)
        if event.event_type == EventType.TASK_STARTED:
            payload["task_preview"] = job.redactor.text(job.task)[:300]
        clean = replace(event, payload=payload)
        job.steps = max(job.steps, event.step)
        if event.usage:
            job.prompt_tokens += event.usage.prompt_tokens
            job.cached_tokens += event.usage.cached_tokens
            job.completion_tokens += event.usage.completion_tokens
            job.cost_usd += event.usage.cost_usd
        if event.event_type == EventType.ERROR or (
            event.event_type == EventType.OBSERVATION and event.payload.get("status") == "error"
        ):
            message = event.payload.get("message", event.payload.get("content", "Solve error"))
            job.errors.append(job.redactor.text(str(message)))
        if event.event_type == EventType.OBSERVATION:
            metadata = event.payload.get("metadata", {})
            if metadata.get("finished"):
                job.summary = job.redactor.text(str(metadata.get("summary", "")))
        entry = clean.to_dict()
        job.events.append(entry)
        if len(job.events) > _JOB_EVENT_LIMIT:
            del job.events[0]
            job.discarded_events += 1
        self._history.append_event(
            self._workspace_key, job.id, job.discarded_events + len(job.events), event.event_type.value, entry,
            snapshot=job.snapshot(),
        )
        self._changed.notify_all()
        return clean

    def _run_solve(
        self, job: _Job, cfg: HarnessConfig, configs: dict[str, MCPServerConfig],
        mcp_strict: bool, explorer_mode: str | None, with_repomap_tool: bool,
        with_verification: bool, git_lock: LockType,
    ) -> None:
        started = time.monotonic()
        status, summary = "error", "Solve failed"
        runtime: _SolveWorkspaceRuntime | None = None
        logger: JsonlTrajectoryLogger | None = None
        next_diff_at = -math.inf
        checkpoint = False
        end_snapshot = None
        rollback_reason = "Unable to record Git snapshots"

        def record(event: Event) -> None:
            nonlocal next_diff_at
            if event.event_type == EventType.TASK_FINISHED:
                return  # Publish the terminal event after resource cleanup.
            patch = None
            if (runtime is not None and event.event_type == EventType.OBSERVATION
                    and event.payload.get("tool") not in (*READ_TOOLS, "git_status_diff", "finish")
                    and time.monotonic() >= next_diff_at):
                with suppress(OSError, RuntimeError, subprocess.SubprocessError):
                    patch = runtime.git_diff()
                next_diff_at = time.monotonic() + _DIFF_INTERVAL
            with self._changed:
                if patch is not None:
                    job.patch = job.redactor.text(patch)
                clean = self._record(job, event)
            if logger is not None:
                logger(clean)
            _check_cancelled(job.stop)

        def error(message: str) -> None:
            with self._changed:
                clean = self._record(job, Event(
                    job.id, "local", job.steps, EventType.ERROR, {"message": message},
                ))
            if logger is not None:
                with suppress(OSError):
                    logger(clean)

        def current_redactor() -> _Redactor:
            return job.redactor

        def approve(command: str, cwd: str, *, reason: str | None = None) -> None:
            self._approve_command(
                command, cwd, job.stop, job=job, publish=record, reason=reason,
                disconnected=lambda: bool(job.event_streams) and all(closed() for closed in job.event_streams),
            )

        def approve_tool(name: str, arguments: dict[str, Any]) -> None:
            approve(f"{name} {json.dumps(arguments, ensure_ascii=False)}", str(job.repo),
                    reason="External MCP tool may have side effects")

        def before_write() -> None:
            root = job.git_root
            if root is None or runtime is None:
                return
            with self._changed:
                if self._git_writers.get(root) == job.id:
                    return
                self._changed.wait_for(lambda: root not in self._git_writers or job.stop.is_set())
                _check_cancelled(job.stop)
                self._git_writers[root] = job.id
                overlapping = job.overlapping
            # Overlapping jobs can read in parallel. Take the rollback base after a
            # previous writer has finished and before this job changes anything.
            if overlapping:
                try:
                    runtime.checkpoint(_TASK_CHECKPOINT, as_patch_base=True)
                except BaseException:
                    with self._changed:
                        del self._git_writers[root]
                        self._changed.notify_all()
                    raise

        try:
            runtime = _SolveWorkspaceRuntime(
                job.repo, cfg.sandbox, git_lock, self._settings_path, stop=job.stop,
                approve=approve if cfg.require_command_approval else None,
                before_write=before_write if job.git_root is not None else None,
            )
            logger = JsonlTrajectoryLogger(cfg.trajectories_dir / "desktop" / f"{job.id}.jsonl")
            with ExitStack() as resources:
                resources.enter_context(runtime)
                if job.git_root is not None:
                    runtime.checkpoint(_TASK_CHECKPOINT, as_patch_base=True)
                    checkpoint = True
                _check_cancelled(job.stop)
                verification = _project_verification(runtime)
                tools = build_default_tool_registry(
                    runtime, enable_verification=with_verification and verification is None, repo=job.repo.name,
                    repo_map_query=job.task if with_repomap_tool else None,
                    repo_map_max_tokens=cfg.context.repo_map_max_tokens,
                )
                if configs:
                    manager = MCPToolManager(
                        tools, configs, strict=mcp_strict, secrets=(
                            *self._secrets(), *cfg.llm.resolved_api_keys(), *_mcp_secrets(configs.values()),
                        ),
                        max_output_chars=cfg.sandbox.max_output_chars,
                    )
                    resources.callback(manager.close)
                    manager.start()
                    for message in manager.errors.values():
                        error(message)
                _check_cancelled(job.stop)
                budget = _SolveBudget(self._budget, cfg, job.stop)
                llm = (self._llm_factory(cfg) if self._llm_factory
                       else OpenAICompatibleClient(cfg.llm, budget=budget))
                stream = EventStream()
                stream.subscribe(record)
                controller = AgentController(
                    _CancellableLLM(llm, budget, current_redactor, per_attempt=self._llm_factory is None), runtime,
                    _CancellableTools(tools, job.stop, current_redactor, before_write,
                                      approve_tool if cfg.require_command_approval else None),
                    event_stream=stream, config=cfg, explorer_mode=explorer_mode,
                )
                if verification is not None:
                    prompt = re.sub(
                        r"^3\. Reproduce and verify cleanly:.*$",
                        f"3. Reproduce and verify in the foreground with tools already available in the workspace. "
                        f"{verification} Do not install dependencies automatically.",
                        controller.context.system_prompt, flags=re.MULTILINE,
                    )
                    controller.context = ContextManager(prompt, config=cfg.context)
                result = controller.run(job.task, run_id=job.id)
                with self._changed:
                    job.patch = job.redactor.text(result.patch)
                status, summary = result.status, result.summary
        except _SolveCancelled:
            pass  # A cancellation is finalized with the latest worktree diff below.
        except Exception as exc:  # noqa: BLE001 - worker failures are reported in the job.
            detail = str(exc)
            with self._changed:
                job.error_code = (
                    "budget_reconciliation_required" if isinstance(exc, BudgetReconciliationError)
                    else "provider_timeout" if isinstance(exc, (TimeoutError, ConnectionError))
                    else classify_error_code(exc.code if isinstance(exc, HTTPError) else None, detail)
                )
            error(detail)
        finally:
            if runtime is not None and (job.stop.is_set() or status == "error"):
                try:
                    patch = runtime.git_diff()
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    error(str(exc))
                else:
                    with self._changed:
                        job.patch = job.redactor.text(patch)
            if runtime is not None and checkpoint:
                try:
                    end_snapshot = runtime.end_snapshot()
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    error(str(exc))
            with self._changed:
                was_writer = job.git_root is not None and self._git_writers.get(job.git_root) == job.id
                if was_writer and job.git_root is not None:
                    del self._git_writers[job.git_root]
                if job.git_root is None:
                    job.rollback_status = "unavailable_non_git"
                    rollback_reason = "The workspace is outside a Git worktree"
                elif (not was_writer and runtime is not None and end_snapshot is not None
                      and (job.git_root in self._git_writers or runtime.has_task_changes(end_snapshot))):
                    job.rollback_status = "unavailable"
                    rollback_reason = "The Git worktree changed without a recorded task write"
                elif runtime is not None and end_snapshot is not None:
                    job.rollback_status = "available"
                    job.rollback_handle = runtime, end_snapshot
                else:
                    job.rollback_status = "unavailable"
                job.rollback_reason = None if job.rollback_handle is not None else rollback_reason
                if job.stop.is_set():
                    status, summary = "cancelled", "Solve cancelled"
                    job.error_code = None
                elif status == "budget_exceeded":
                    job.error_code = "budget_limit_exceeded"
                elif status == "error" and job.error_code is None:
                    job.error_code = classify_error_code(None, summary)
                job.status, job.summary = status, job.redactor.text(summary)
                self.record_diagnostic_stage(
                    "solve", started, None, ok=status in ("success", "cancelled"), error_code=job.error_code,
                )
                job.finished_at = utc_now_iso()
                clean = self._record(job, Event(job.id, "local", job.steps, EventType.TASK_FINISHED, {
                    "status": status, "summary": summary, "patch_chars": len(job.patch),
                }))
                if logger is not None:
                    try:
                        try:
                            logger(clean)
                        finally:
                            logger.close()
                    except OSError as exc:
                        job.errors.append(job.redactor.text(str(exc)))
                        self._history.upsert_job(self._workspace_key, job.snapshot())
                del self._active_jobs[job.id]
                del self._workers[job.id]
                finished = [(job_id, item["created_at"]) for job_id, item in reversed(self._restored_jobs.items())]
                finished.extend((item.id, item.created_at) for item in self._jobs.values()
                                if item.finished_at is not None)
                if len(finished) > _FINISHED_JOB_LIMIT:
                    oldest, _ = min(finished, key=lambda item: item[1])
                    self._jobs.pop(oldest, None)
                    self._restored_jobs.pop(oldest, None)
                self._changed.notify_all()

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._changed:
            restored = [{key: deepcopy(value) for key, value in job.items() if key != "patch"}
                        for job in self._restored_jobs.values()]
            return [job.snapshot(brief=True) for job in reversed(self._jobs.values())] + restored

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._changed:
            job = self._jobs.get(job_id)
            return job.snapshot() if job is not None else deepcopy(self._restored_jobs[job_id])

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._changed:
            job = self._jobs.get(job_id)
            if job is None:
                return deepcopy(self._restored_jobs[job_id])
            if job_id in self._active_jobs:
                job.stop.set()
                job.status = "cancelling"
                self._history.upsert_job(self._workspace_key, job.snapshot())
                self._changed.notify_all()
            return job.snapshot()

    def clear_history(self) -> dict[str, int]:
        self._require_trusted_workspace()
        with self._changed:
            self._changed.wait_for(lambda: not self._rolling_back)
            cleared = self._history.clear_workspace(self._workspace_key, exclude_job_ids=self._active_jobs)
            if not self._history.degraded:
                for job_id in self._jobs.keys() - self._active_jobs.keys():
                    del self._jobs[job_id]
                self._restored_jobs.clear()
            return {"cleared": cleared, "retained_active": len(self._active_jobs)}

    def rollback_job(self, job_id: str) -> dict[str, Any]:
        with self._changed:
            if job_id in self._restored_jobs:
                raise SolveConflictError(ROLLBACK_UNAVAILABLE)
            self._require_trusted_workspace()
            job = self._jobs[job_id]
            root = job.git_root
            if (self._closing or root is None or job.rollback_handle is None
                    or job.rollback_status != "available" or root in self._rolling_back
                    or self._terminal_run is not None
                    or any(other.git_root == root for other in self._active_jobs.values())):
                raise SolveConflictError(job.rollback_reason or "Rollback is currently unavailable")
            runtime, snapshot = job.rollback_handle
            self._rolling_back.add(root)
        try:
            with self._files_lock:
                try:
                    restored = runtime.rollback_if_unchanged(snapshot)
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    with self._changed:
                        job.rollback_status = "unavailable"
                        job.rollback_reason = "Git could not restore the task checkpoint"
                        self._history.upsert_job(self._workspace_key, job.snapshot())
                    raise SolveConflictError(job.rollback_reason) from None
            with self._changed:
                job.rollback_handle = None
                if not restored:
                    job.rollback_status = "unavailable_drifted"
                    job.rollback_reason = "The Git index or worktree changed after the task ended"
                    self._history.upsert_job(self._workspace_key, job.snapshot())
                    raise SolveConflictError(job.rollback_reason)
                job.rollback_status = "rolled_back"
                self._history.upsert_job(self._workspace_key, job.snapshot())
                return job.snapshot()
        finally:
            with self._changed:
                self._rolling_back.remove(root)
                self._changed.notify_all()

    @contextmanager
    def watch_job_stream(self, job_id: str, disconnected: Callable[[], bool]) -> Iterator[None]:
        with self._changed:
            job = self._jobs.get(job_id)
            if job is not None:
                job.event_streams.add(disconnected)
        try:
            yield
        finally:
            with self._changed:
                if job is not None:
                    job.event_streams.discard(disconnected)
                    if not job.event_streams:
                        for approval in self._approvals.values():
                            if approval.details["job_id"] == job_id:
                                approval.decision = "disconnected"
                    self._changed.notify_all()

    def subscribe_events(
        self, job_id: str, *, after: int = 0, heartbeat: float = 10.0,
    ) -> Iterator[tuple[int, dict[str, Any] | None]]:
        """Yield retained events with their original one-based IDs, plus heartbeat ticks."""
        events, _ = self._subscribe_job(job_id, after=after, heartbeat=heartbeat)
        return events

    def _subscribe_job(
        self, job_id: str, *, after: int, heartbeat: float,
    ) -> tuple[Iterator[tuple[int, dict[str, Any] | None]], Callable[[], dict[str, Any]]]:
        if after < 0 or not math.isfinite(heartbeat) or heartbeat <= 0:
            raise ValueError("Event cursor must be nonnegative and heartbeat finite and positive")
        with self._changed:
            job = self._jobs.get(job_id)
            if job is None:
                snapshot = deepcopy(self._restored_jobs[job_id])
                events = self._history.load_events(self._workspace_key, job_id, after=after)
                return iter(events), lambda: snapshot
        # An open stream can finish even if the job is evicted from history.
        return self._events(job, after, heartbeat), job.snapshot

    def _events(
        self, job: _Job, cursor: int, heartbeat: float,
    ) -> Iterator[tuple[int, dict[str, Any] | None]]:
        def available() -> bool:
            return cursor < job.discarded_events + len(job.events) or job.finished_at is not None

        while True:
            with self._changed:
                self._changed.wait_for(available, timeout=heartbeat)
                first = max(cursor, job.discarded_events)
                pending = job.events[first - job.discarded_events:]
                finished = job.finished_at is not None
            for sequence, event in enumerate(pending, start=first + 1):
                yield sequence, deepcopy(event)
            cursor = first + len(pending)
            if finished:
                return
            if not pending:
                yield cursor, None

    def discover_mcp(self, config_path: str | Path, *, strict: bool = False) -> dict[str, Any]:
        self._require_trusted_workspace()
        if type(strict) is not bool:
            raise ValueError("strict must be a boolean")
        configs = _load_mcp(config_path)
        secrets = (*self._secrets(), *_mcp_secrets(configs.values()))
        registry = ToolRegistry()
        try:
            with MCPToolManager(registry, configs, strict=strict, secrets=secrets) as manager:
                result = {
                    "tools": registry.schemas(), "errors": manager.errors,
                    "server_count": len(configs),
                }
        except (MCPProtocolError, MCPTransportError, ValueError) as exc:
            raise ValueError(_Redactor(secrets).text(str(exc))) from None
        return _Redactor(secrets).mapping(result)

    def mcp_config_example(
        self, repo: str | Path | None = None, *, allow_write: bool = False, fmt: str = "json",
    ) -> dict[str, Any] | str:
        workspace = _local_repo(self.repo if repo is None else repo)
        if type(allow_write) is not bool:
            raise ValueError("allow_write must be a boolean")
        redactor = _Redactor(self._secrets())
        if fmt == "json":
            return redactor.mapping(render_client_config(workspace, allow_write=allow_write))
        if fmt == "codex-toml":
            return redactor.text(render_codex_toml_config(workspace, allow_write=allow_write))
        raise ValueError("format must be json or codex-toml")

    def _pool_options(self) -> dict[str, Any]:
        with self._changed:
            _, _, context = _merge_settings(self._env, self._overrides)
        return {"runner": partial(_run_docker, context)} if context else {}

    def pool_status(self) -> dict[str, Any]:
        options = self._pool_options()
        monitor = TunnelHealthMonitor(failure_threshold=1, recover_cmd=[], **options)
        reachable = monitor.probe_once()
        health = monitor.snapshot()
        error = health["last_error"]
        containers = []
        if reachable:
            try:
                containers = [
                    container for container in ZombieReaper(**options).list_managed_containers()
                    if container.labels.get("coding-harness.managed") == "true"
                ]
            except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
                error = (getattr(exc, "stderr", None) or str(exc)).strip()
        counts = Counter(container.state.lower() for container in containers)
        return _Redactor(self._secrets()).mapping({
            "docker_reachable": reachable, "state": health["state"],
            "server_version": health["server_version"], "error": error,
            **{state: counts[state] for state in ("running", "exited", "dead")},
            "total": len(containers), "containers": [asdict(container) for container in containers],
        })

    def pool_gc(self, *, dry_run: bool = True, max_age: int = 1800) -> dict[str, Any]:
        if type(dry_run) is not bool or type(max_age) is not int or max_age < 0:
            raise ValueError("dry_run must be a boolean and max_age a nonnegative integer")
        if not dry_run:
            self._require_trusted_workspace()
        report = ZombieReaper(**self._pool_options()).reap(max_age_seconds=max_age, dry_run=dry_run)
        return _Redactor(self._secrets()).mapping(report.to_dict())

    def shutdown(self) -> None:
        with self._changed:
            self._closing = True
            for job in self._active_jobs.values():
                job.stop.set()
                job.status = "cancelling"
                self._history.upsert_job(self._workspace_key, job.snapshot())
            workers = tuple(self._workers.values())
            self._changed.notify_all()
        self.cancel_terminal()
        for worker in workers:
            if worker is not current_thread():
                worker.join()
        with self._changed:
            self._changed.wait_for(lambda: not self._rolling_back)
            self._credentials.clear()
            self._history.close()
