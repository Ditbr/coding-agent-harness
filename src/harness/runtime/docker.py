"""Docker container sandbox runtime with network, memory, CPU, and PID isolation."""

from __future__ import annotations

import json
import shlex
import subprocess
import tarfile
import time
import uuid
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from tempfile import TemporaryFile
from typing import BinaryIO, cast

from harness.config import SandboxConfig
from harness.runtime.base import CommandResult, SandboxRuntime, SearchResult, truncate_head_tail
from harness.runtime.docker_env import docker_environment
from harness.runtime.docker_exec import DockerExecClient, exec_output, open_exec_client

TRANSIENT_DOCKER_ERRORS = (
    "cannot connect to the docker daemon",
    "connection reset",
    "connection refused",
    "connection aborted",
    "remote end closed",
    "read timed out",
    "connect timeout",
    "broken pipe",
    "eof",
    "tls handshake timeout",
    "error during connect",
)

WORKSPACE_BOUNDARY_ERRORS = ("Expected a repository-relative path", "Path escapes the repository")

# This prelude also runs in images with Python 3.9.
WORKSPACE_PATH_SCRIPT = """
import sys
from collections import deque
from pathlib import Path

root = Path.cwd().resolve()

def workspace_path(relative):
    path = (root / relative).resolve()
    path.relative_to(root)

    # Check the route as well as the destination, including chained symlink targets.
    current = root
    pending = deque(relative.parts)
    while pending:
        component = pending.popleft()
        if component == "..":
            current = current.parent
            current.relative_to(root)
        else:
            entry = current / component
            if entry.is_symlink():
                target = entry.readlink()
                if target.is_absolute():
                    target = target.relative_to(root)
                    current = root
                pending.extendleft(reversed(target.parts))
            else:
                current = entry
    return path

relative = Path(sys.argv[1])
if relative.is_absolute():
    raise SystemExit("Expected a repository-relative path")
if sys.argv[2] == "list" and ".." in relative.parts:
    raise SystemExit("Path escapes the repository")
try:
    path = workspace_path(relative)
except ValueError:
    raise SystemExit("Path escapes the repository")
except (OSError, RuntimeError):
    raise SystemExit("Could not resolve workspace path")
"""


class DockerSandboxRuntime(SandboxRuntime):
    """Hardened Docker runtime executing stateless commands via `docker exec`.

    Security guardrails enforced by default:
    - `--network=none` (offline reproducibility & SSRF prevention)
    - `--memory` & `--memory-swap` caps (OOM protection)
    - `--cpus` & `--pids-limit` caps (fork-bomb & CPU saturation protection)
    - `--cap-drop=ALL` (least privilege)
    """

    def __init__(
        self,
        image: str | None = None,
        workdir: str = "/testbed",
        config: SandboxConfig | None = None,
        host_mount: str | None = None,
        platform: str | None = None,
        base_commit: str | None = None,
        *,
        workspace_src: str | None = None,
        startup_retries: int = 3,
        startup_backoff_seconds: float = 5.0,
        probe_before_start: bool = False,
        pool_id: str | None = None,
        instance_id: str | None = None,
        repo: str | None = None,
        extra_labels: dict[str, str] | None = None,
    ) -> None:
        if host_mount is not None and workspace_src is not None:
            raise ValueError("Specify at most one of host_mount and workspace_src")
        self.config = config or SandboxConfig(backend="docker")
        self.image = image or self.config.docker_image
        self.workdir = workdir
        self.host_mount = host_mount
        self.workspace_src = workspace_src
        self.platform = platform
        self.base_commit = base_commit
        self.startup_retries = max(0, startup_retries)
        self.startup_backoff_seconds = max(0.0, startup_backoff_seconds)
        self.probe_before_start = probe_before_start
        self._labels = dict(extra_labels or {})
        if self._labels.get("coding-harness.managed", "true") != "true":
            raise ValueError("coding-harness.managed must be 'true'")
        self._labels["coding-harness.managed"] = "true"
        self._labels["coding-harness.created_at"] = str(int(time.time()))
        for name, value in (("pool", pool_id), ("instance", instance_id), ("repo", repo)):
            if value:
                self._labels[f"coding-harness.{name}"] = value
        self.container_name = f"coding-harness-{uuid.uuid4().hex[:10]}"
        self._container_id: str | None = None
        self._exec_client: DockerExecClient | None = None
        self._patch_base = "HEAD"
        self._checkpoints: dict[str, str] = {}

    @property
    def labels(self) -> dict[str, str]:
        """Return the managed metadata and caller-supplied Docker labels."""
        return self._labels.copy()

    def build_run_args(self) -> list[str]:
        """Construct hardened `docker run` arguments (exposed for testability)."""
        args = [
            "docker", "run", "-d", "--rm", "--init",
            "--name", self.container_name,
            "--workdir", self.workdir,
            "--memory", self.config.memory_limit,
            "--memory-swap", self.config.memory_limit,
            "--cpus", str(self.config.cpu_cores),
            "--pids-limit", str(self.config.pids_limit),
            "--cap-drop=ALL",
            "--security-opt", "no-new-privileges",
            "--env", "LANG=C.UTF-8",
            "--env", "LC_ALL=C.UTF-8",
            "--env", "PYTHONIOENCODING=utf-8",
            "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--entrypoint", "/bin/sleep",
        ]
        if self.platform:
            args.extend(["--platform", self.platform])
        if self.config.network_disabled:
            args.extend(["--network", "none"])
        if self.host_mount:
            args.extend(["-v", f"{self.host_mount}:{self.workdir}"])
        self._labels["coding-harness.created_at"] = str(int(time.time()))
        for key, value in self._labels.items():
            args.extend(["--label", f"{key}={value}"])
        args.extend([self.image, "infinity"])
        return args

    @staticmethod
    def _is_transient_error(message: str) -> bool:
        lower = message.lower()
        return any(marker in lower for marker in TRANSIENT_DOCKER_ERRORS)

    def _ensure_docker_ready(self) -> None:
        """Probe Docker daemon/tunnel health with exponential backoff before container startup."""
        last_error = ""
        for attempt in range(self.startup_retries + 1):
            try:
                probe = subprocess.run(
                    ["docker", "info", "--format", "{{.ServerVersion}}"],
                    capture_output=True, text=True, check=False,
                    env=docker_environment(), timeout=15,
                )
                if probe.returncode == 0 and probe.stdout.strip():
                    return
                last_error = (probe.stderr or probe.stdout or "docker info failed").strip()
            except subprocess.TimeoutExpired:
                last_error = "docker info health probe timed out"
            if attempt >= self.startup_retries:
                break
            delay = self.startup_backoff_seconds * (2 ** attempt)
            if delay > 0:
                time.sleep(delay)
        raise RuntimeError(f"Docker daemon/tunnel health check failed after retries: {last_error}")

    def start(self) -> None:
        if self.probe_before_start:
            self._ensure_docker_ready()
        proc: subprocess.CompletedProcess[str] | None = None
        last_error = ""
        for attempt in range(self.startup_retries + 1):
            try:
                proc = subprocess.run(
                    self.build_run_args(), capture_output=True, text=True, check=False,
                    env=docker_environment(), timeout=self.config.cmd_timeout_seconds + 10,
                )
            except subprocess.TimeoutExpired as exc:
                self._remove(self.container_name)
                last_error = f"Docker sandbox startup timed out: {self.container_name}"
                if attempt >= self.startup_retries:
                    raise RuntimeError(last_error) from exc
                delay = self.startup_backoff_seconds * (2 ** attempt)
                if delay > 0:
                    time.sleep(delay)
                self._ensure_docker_ready()
                continue
            if proc.returncode == 0:
                break
            last_error = proc.stderr.strip()
            if not self._is_transient_error(last_error) or attempt >= self.startup_retries:
                raise RuntimeError(f"Failed to start Docker sandbox: {last_error}")
            self._remove(self.container_name)
            delay = self.startup_backoff_seconds * (2 ** attempt)
            if delay > 0:
                time.sleep(delay)
            self._ensure_docker_ready()

        assert proc is not None
        self._container_id = proc.stdout.strip()
        try:
            self._exec_client = open_exec_client()
            if self.workspace_src:
                self._copy_workspace(self.workspace_src)
            self._checked_command(
                "if command -v git >/dev/null; then "
                f"git config --global --add safe.directory {shlex.quote(self.workdir)}; fi"
            )
            if self.base_commit:
                metadata = self._checked_command(
                    "git log -1 --format='%H%n%P%n%s'",
                ).splitlines()
                if len(metadata) != 3:
                    raise RuntimeError("Docker sandbox returned incomplete base commit metadata")
                actual, parents, subject = metadata
                if actual != self.base_commit and (parents, subject) != (self.base_commit, "SWE-bench"):
                    raise RuntimeError(f"Image HEAD {actual} differs from expected {self.base_commit}")
                # Published images may commit benchmark test-file removal on top of base_commit.
                self._patch_base = actual
        except BaseException:
            self.stop()
            raise

    def _copy_workspace(self, source: str) -> None:
        workdir = PurePosixPath(self.workdir)
        if not workdir.is_absolute() or not workdir.name or ".." in workdir.parts:
            raise ValueError("workspace_src requires an absolute, non-root workdir without '..'")
        target = shlex.quote(str(workdir))
        self._checked_command(f"rm -rf {target} && mkdir -p {target}")
        self._copy_to_container(f"{source}/.")

        # Some daemons retain the client UID/GID. Normalize the archive when the
        # sandbox user cannot own the copied tree with all capabilities dropped.
        owner_check = 'find . ! -uid "$(id -u)" -print -quit'
        if self._checked_command(owner_check):
            uid, gid = map(int, self._checked_command("id -u && id -g").split())

            def set_owner(entry: tarfile.TarInfo) -> tarfile.TarInfo:
                entry.uid, entry.gid = uid, gid
                entry.uname = entry.gname = ""
                return entry

            with TemporaryFile() as archive:
                with tarfile.open(fileobj=archive, mode="w") as tar:
                    tar.add(source, arcname=".", filter=set_owner)
                archive.seek(0)
                self._copy_to_container("-", stdin=archive)
            if self._checked_command(owner_check):
                raise RuntimeError("Docker workspace copy did not assign ownership to the sandbox user")

    def _copy_to_container(self, source: str, *, stdin: BinaryIO | None = None) -> None:
        try:
            copied = subprocess.run(
                ["docker", "cp", source, f"{self._require_started()}:{self.workdir}"],
                stdin=stdin, capture_output=True, text=True, check=False,
                env=docker_environment(), timeout=self.config.cmd_timeout_seconds + 10,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Docker workspace copy timed out") from exc
        except OSError as exc:
            raise RuntimeError(f"Failed to copy Docker workspace: {exc}") from exc
        if copied.returncode:
            raise RuntimeError(f"Failed to copy Docker workspace: {copied.stderr.strip()}")

    def stop(self) -> None:
        if self._exec_client is not None:
            self._exec_client.close()
            self._exec_client = None
        if not self._container_id:
            return
        self._remove(self._container_id)
        self._container_id = None

    @staticmethod
    def _remove(container: str) -> None:
        try:
            subprocess.run(
                ["docker", "rm", "-f", container], capture_output=True, text=True,
                check=False, env=docker_environment(), timeout=10,
            )
        except subprocess.TimeoutExpired:
            return

    def _require_started(self) -> str:
        if not self._container_id:
            raise RuntimeError("DockerSandboxRuntime is not started.")
        return self._container_id

    def run_command(self, command: str, timeout: int | None = None) -> CommandResult:
        return self._execute(command, timeout or self.config.cmd_timeout_seconds)

    def _execute(
        self, command: str, timeout: int, *, full_output: bool = False, stdin: str | None = None,
    ) -> CommandResult:
        cid = self._require_started()
        start_ts = time.monotonic()
        deadline = start_ts + timeout + 10
        timed_out = False
        shell_flags = "-o pipefail " if self.config.pipefail else ""
        wrapped = [
            "bash", "-c",
            (
                'export PATH="/opt/miniconda3/envs/testbed/bin:/opt/miniconda3/bin:$PATH"\n'
                f'exec timeout --verbose --signal=KILL "$1" bash {shell_flags}-c "$2"'
            ),
            "harness", str(timeout), command,
        ]
        try:
            exec_id = self._prepare_sdk_exec(cid, wrapped) if stdin is None else None
            if exec_id:
                stdout, stderr, exit_code = self._read_sdk_exec(exec_id, timeout, deadline)
            else:
                args = ["docker", "exec", "-w", self.workdir]
                if stdin is not None:
                    args.append("-i")
                proc = subprocess.run(
                    [*args, cid, *wrapped],
                    input=stdin, capture_output=True, encoding="utf-8", errors="replace",
                    timeout=max(0, deadline - time.monotonic()), check=False, env=docker_environment(),
                )
                stdout, stderr, exit_code = proc.stdout, proc.stderr, proc.returncode
            # GNU timeout kills the process group inside the container.
            timed_out = exit_code == 137 and "timeout: sending signal KILL to command" in stderr
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout or ""
            stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr or ""
            # The host CLI can lose its connection while the daemon and worktree remain healthy.
            stderr += "\nDocker exec did not return after its in-container deadline. Sandbox retained."
        if timed_out:
            stderr = f"{stderr}\nCommand timed out after {timeout}s.".strip()
            exit_code = 124

        duration_ms = int((time.monotonic() - start_ts) * 1000)
        if full_output:
            return CommandResult(stdout, stderr, exit_code, duration_ms, timed_out)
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

    def _prepare_sdk_exec(self, cid: str, command: list[str]) -> str | None:
        if self._exec_client is None:
            return None
        from docker.errors import DockerException
        from requests.exceptions import RequestException

        try:
            return self._exec_client.exec_create(cid, command, workdir=self.workdir)["Id"]
        except (DockerException, RequestException, OSError):
            # Creating an exec does not start it, so the CLI may issue the command safely.
            return None

    def _read_sdk_exec(self, exec_id: str, timeout: int, deadline: float) -> tuple[str, str, int]:
        from docker.errors import DockerException
        from requests.exceptions import RequestException, Timeout

        try:
            return exec_output(cast(DockerExecClient, self._exec_client), exec_id, timeout, deadline)
        except Timeout as exc:
            raise subprocess.TimeoutExpired("Docker SDK exec", timeout + 10) from exc
        except (DockerException, RequestException, OSError) as exc:
            # The daemon may already be running the command. Do not replay a possible write.
            raise RuntimeError(f"Docker SDK exec failed after dispatch: {exc}") from exc

    def _checked_command(
        self, command: str, stdin: str | None = None, *, retry_timeout: bool = False,
    ) -> str:
        res = self._execute(command, 30, full_output=True, stdin=stdin)
        if retry_timeout and res.timed_out:
            res = self._execute(command, 30, full_output=True, stdin=stdin)
        if res.exit_code != 0:
            raise RuntimeError(res.combined_output or f"Command failed with exit code {res.exit_code}")
        return res.stdout

    def read_file(self, rel_path: str) -> str:
        res = self._workspace_file(rel_path, read=True)
        self._raise_for_workspace_boundary(res)
        if res.exit_code != 0:
            raise FileNotFoundError(f"Failed to read {rel_path}: {res.stderr}")
        return res.stdout

    @staticmethod
    def _raise_for_workspace_boundary(result: CommandResult) -> None:
        if result.exit_code != 0 and result.stderr.strip() in WORKSPACE_BOUNDARY_ERRORS:
            raise PermissionError(result.stderr.strip())

    def _workspace_file(self, rel_path: str, *, read: bool) -> CommandResult:
        script = WORKSPACE_PATH_SCRIPT + """
if not path.is_file():
    raise SystemExit("Expected a regular file")
if sys.argv[2] == "read":
    sys.stdout.buffer.write(path.read_bytes())
"""
        args = ["python3", "-c", script, rel_path, "read" if read else "exists"]
        return self._execute(shlex.join(args), 30 if read else 10, full_output=read)

    def write_file(self, rel_path: str, content: str) -> None:
        script = WORKSPACE_PATH_SCRIPT + """
path.parent.mkdir(parents=True, exist_ok=True)
path.write_bytes(sys.stdin.buffer.read())
"""
        result = self._execute(
            shlex.join(["python3", "-c", script, rel_path, "write"]),
            30, full_output=True, stdin=content,
        )
        self._raise_for_workspace_boundary(result)
        if result.exit_code:
            raise RuntimeError(result.combined_output or f"Failed to write {rel_path}")

    def file_exists(self, rel_path: str) -> bool:
        return self._workspace_file(rel_path, read=False).exit_code == 0

    def list_files(self, rel_dir: str = ".") -> list[str]:
        script = WORKSPACE_PATH_SCRIPT + """
import json
import os

def visible_file(entry):
    try:
        target = workspace_path(entry.relative_to(root)) if entry.is_symlink() else entry
        return ".git" not in target.relative_to(root).parts and target.is_file()
    except (OSError, RuntimeError, ValueError):
        return False

def list_files():
    if ".git" in relative.parts or ".git" in path.relative_to(root).parts:
        return
    if path.is_file():
        yield relative.as_posix()
        return
    for directory, subdirs, names in os.walk(path):
        subdirs[:] = [name for name in subdirs if name != ".git"]
        for name in names:
            entry = Path(directory) / name
            if name != ".git" and visible_file(entry):
                yield (relative / entry.relative_to(path)).as_posix()

if not path.exists():
    raise SystemExit("Workspace path does not exist")
print(json.dumps(sorted(list_files())))
"""
        result = self._execute(
            shlex.join(["python3", "-c", script, rel_dir, "list"]), 30, full_output=True,
        )
        self._raise_for_workspace_boundary(result)
        if result.exit_code:
            raise RuntimeError(result.combined_output or f"Failed to list {rel_dir}")
        return cast(list[str], json.loads(result.stdout))

    def python_sources(self) -> Iterator[tuple[str, str]]:
        # Read tracked Python sources in one exec instead of a round trip per file.
        script = """
import json
import subprocess
from pathlib import Path

root = Path.cwd()
paths = subprocess.check_output(["git", "ls-files", "-z", "--", "*.py"]).split(b"\\0")
for raw_path in paths:
    if raw_path:
        name = raw_path.decode("utf-8", "replace")
        path = (root / name).resolve()
        try:
            path.relative_to(root)
            if path.is_file() and path.stat().st_size <= 1024 * 1024:
                print(json.dumps([name, path.read_text(encoding="utf-8")]))
        except (OSError, UnicodeError, ValueError):
            continue
"""
        result = self._execute(shlex.join(["python3", "-c", script]), 120, full_output=True)
        if result.exit_code:
            raise RuntimeError(f"Could not read Python sources: {result.stderr}")
        for line in result.stdout.splitlines():
            path, source = json.loads(line)
            yield path, source

    def search(self, query: str, path: str, file_glob: str, max_matches: int) -> SearchResult:
        script = Path(__file__).with_name("search.py").read_text(encoding="utf-8")
        command = shlex.join(["python3", "-c", script, query, path, file_glob, str(max_matches)])
        result = self._execute(command, 30, full_output=True)
        self._raise_for_workspace_boundary(result)
        if result.exit_code:
            raise RuntimeError(result.combined_output or f"Failed to search {path}")
        total, counts, excerpts = cast(SearchResult, json.loads(result.stdout))
        return total, counts, excerpts

    def git_diff(self) -> str:
        base = shlex.quote(self._patch_base)
        cache_excludes = shlex.join([
            ":(top,exclude,glob)**/__pycache__/**",
            ":(top,exclude,glob)**/*.pyc",
            ":(top,exclude,glob)**/*.pyo",
            ":(top,exclude,glob)**/.pytest_cache/**",
            ":(top,exclude,glob)**/.ruff_cache/**",
            ":(top,exclude,glob)**/.mypy_cache/**",
        ])
        return self._checked_command(
            'set -e; temp_dir=$(mktemp -d); trap \'rm -rf "$temp_dir"\' EXIT; '
            'export GIT_INDEX_FILE="$temp_dir/index"; '
            f"git read-tree {base}; git add -A -- :/ {cache_excludes}; "
            f"git diff --cached --binary --no-ext-diff {base} --",
            retry_timeout=True,
        )

    def apply_patch(self, patch: str) -> None:
        self._checked_command("git apply --whitespace=nowarn -", stdin=patch)

    def checkpoint(self, label: str) -> str:
        diff = self.git_diff() if self.base_commit else self._checked_command("git diff --binary")
        self._checkpoints[label] = diff
        return diff

    def rollback(self, label: str) -> None:
        if label not in self._checkpoints:
            raise KeyError(f"Unknown checkpoint: {label}")
        if self.base_commit:
            base = shlex.quote(self._patch_base)
            self._checked_command(f"git restore --source={base} --staged --worktree -- . && git clean -fd")
        else:
            self._checked_command("git checkout -- . && git clean -fd")
        patch = self._checkpoints[label]
        if patch.strip():
            self.apply_patch(patch)
