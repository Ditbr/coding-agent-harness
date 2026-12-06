"""Docker sandbox cleanup, tunnel health, and staged shutdown."""

from __future__ import annotations

import asyncio
import json
import math
import os
import shlex
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from datetime import datetime
from types import FrameType
from typing import Any, Literal, Protocol, Self, cast

from harness.runtime.docker_env import docker_environment

MANAGED_LABEL = "coding-harness.managed=true"
_TERMINAL_STATES = {"exited", "dead", "created"}
_COMMAND_ERRORS = (OSError, subprocess.SubprocessError)
_HealthState = Literal["HEALTHY", "DEGRADED"]


class _DockerRunner(Protocol):
    def __call__(
        self, args: list[str], /, *, capture_output: Literal[True], text: Literal[True],
        timeout: int, env: dict[str, str],
    ) -> subprocess.CompletedProcess[str]: ...


def _run_command(runner: _DockerRunner, command: list[str]) -> str:
    result = runner(command, capture_output=True, text=True, timeout=15, env=docker_environment())
    if result.returncode:
        raise subprocess.CalledProcessError(
            result.returncode, command, output=result.stdout, stderr=result.stderr,
        )
    return result.stdout


def _error_message(error: Exception) -> str:
    if isinstance(error, subprocess.CalledProcessError) and error.stderr:
        return error.stderr.strip() or str(error)
    return str(error)


def _created_at(labels: dict[str, str], docker_created_at: str) -> float | None:
    try:
        timestamp = float(labels["coding-harness.created_at"])
        if math.isfinite(timestamp):
            return timestamp
    except (KeyError, ValueError):
        pass

    # Docker may append a daemon-local abbreviation after the numeric timezone offset.
    for value in (docker_created_at, docker_created_at.rsplit(" ", 1)[0]):
        try:
            created = datetime.fromisoformat(value)
        except ValueError:
            continue
        if created.tzinfo is not None:
            return created.timestamp()
    return None


@dataclass(frozen=True)
class ManagedContainer:
    id: str
    name: str
    state: str
    status: str
    labels: dict[str, str]
    created_at: float | None


@dataclass
class ReapReport:
    scanned: int = 0
    matched: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    skipped_active: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ZombieReaper:
    """Reap only containers carrying the harness's management label."""

    def __init__(self, runner: _DockerRunner | None = None) -> None:
        self._runner = cast(_DockerRunner, subprocess.run) if runner is None else runner

    def list_managed_containers(self) -> list[ManagedContainer]:
        output = _run_command(
            self._runner, ["docker", "ps", "-a", "--filter", f"label={MANAGED_LABEL}",
                           "--format", "{{json .}}"],
        )
        containers = []
        for line in output.splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            labels = {}
            for item in (row.get("Labels") or "").split(","):
                key, _, value = item.partition("=")
                if key.strip():
                    labels[key.strip()] = value
            containers.append(ManagedContainer(
                id=row["ID"], name=row["Names"], state=row["State"], status=row.get("Status", ""),
                labels=labels, created_at=_created_at(labels, row.get("CreatedAt") or ""),
            ))
        return containers

    def reap(
        self,
        *,
        max_age_seconds: int = 1800,
        dry_run: bool = False,
        active_names: set[str] | None = None,
        now: float | None = None,
    ) -> ReapReport:
        if max_age_seconds < 0:
            raise ValueError("max_age_seconds must be nonnegative")
        now = time.time() if now is None else now
        active_names = active_names or set()
        report = ReapReport(dry_run=dry_run)
        try:
            containers = self.list_managed_containers()
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
            report.errors.append(f"docker ps: {_error_message(error)}")
            return report
        report.scanned = len(containers)

        for container in containers:
            if container.labels.get("coding-harness.managed") != "true":
                continue
            if container.name in active_names:
                report.skipped_active.append(container.name)
                continue
            expired = (
                container.created_at is not None and now - container.created_at >= max_age_seconds
            )
            if container.state.lower() not in _TERMINAL_STATES and not expired:
                continue
            report.matched.append(container.name)
            if dry_run:
                continue
            if not container.id or container.id.startswith("-"):
                report.errors.append(f"{container.name}: invalid Docker container ID")
                continue
            try:
                _run_command(self._runner, ["docker", "rm", "-f", container.id])
            except _COMMAND_ERRORS as error:
                report.errors.append(f"{container.name}: {_error_message(error)}")
            else:
                report.removed.append(container.name)
        return report


class TunnelHealthMonitor:
    """Share one Docker connection status across threads and event loops."""

    def __init__(
        self,
        probe_interval: float = 30.0,
        failure_threshold: int = 2,
        backoff_schedule: tuple[float, ...] = (5.0, 10.0, 20.0),
        recover_cmd: list[str] | str | None = None,
        recover_cooldown: float = 60.0,
        runner: _DockerRunner | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be positive")
        if recover_cmd is None:
            recover_cmd = os.getenv("HARNESS_TUNNEL_RECOVER_CMD")
        self._recover_cmd = shlex.split(recover_cmd) if isinstance(recover_cmd, str) else recover_cmd
        self._probe_interval = probe_interval
        self._failure_threshold = failure_threshold
        self._backoff_schedule = backoff_schedule
        self._recover_cooldown = recover_cooldown
        self._runner = cast(_DockerRunner, subprocess.run) if runner is None else runner
        self._clock = clock

        self._condition = threading.Condition()
        self._probe_lock = threading.Lock()
        self._state: _HealthState = "HEALTHY"
        self._consecutive_failures = 0
        self._server_version: str | None = None
        self._last_error: str | None = None
        self._last_probe_at: float | None = None
        self._last_recover_at: float | None = None
        self._last_recover_error: str | None = None
        self._recover_attempts = 0
        self._waiters: dict[asyncio.Event, asyncio.AbstractEventLoop] = {}

        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def state(self) -> _HealthState:
        with self._condition:
            return self._state

    def probe_once(self) -> bool:
        with self._probe_lock:
            try:
                version = _run_command(
                    self._runner, ["docker", "info", "--format", "{{.ServerVersion}}"],
                ).strip()
            except _COMMAND_ERRORS as error:
                self._record_failure(_error_message(error))
                return False

            with self._condition:
                self._last_probe_at = self._clock()
                self._server_version = version
                self._last_error = None
                self._consecutive_failures = 0
                self._state = "HEALTHY"
                self._condition.notify_all()
                for event, loop in self._waiters.items():
                    with suppress(RuntimeError):  # The waiting loop may have closed.
                        loop.call_soon_threadsafe(event.set)
                self._waiters.clear()
            return True

    def _record_failure(self, error: str) -> None:
        with self._condition:
            now = self._clock()
            self._last_probe_at = now
            self._last_error = error
            self._consecutive_failures += 1
            if self._consecutive_failures < self._failure_threshold:
                return
            self._state = "DEGRADED"
            if not self._recover_cmd or (
                self._last_recover_at is not None
                and now - self._last_recover_at < self._recover_cooldown
            ):
                return
            self._last_recover_at = now
            self._recover_attempts += 1

        recovery_error = None
        try:
            _run_command(self._runner, self._recover_cmd)
        except _COMMAND_ERRORS as exc:
            recovery_error = _error_message(exc)
        with self._condition:
            self._last_recover_error = recovery_error

    async def wait_until_healthy(self, timeout: float | None = None) -> bool:
        with self._condition:
            if self._state == "HEALTHY":
                return True
            if timeout is not None and timeout <= 0:
                return False
            event = asyncio.Event()
            self._waiters[event] = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(timeout):
                await event.wait()
            return True
        except TimeoutError:
            return False
        finally:
            with self._condition:
                self._waiters.pop(event, None)

    def wait_until_healthy_sync(self, timeout: float | None = None) -> bool:
        with self._condition:
            return self._condition.wait_for(lambda: self._state == "HEALTHY", timeout)

    def _run_background(self) -> None:
        while not self._stop.is_set():
            self.probe_once()
            with self._condition:
                delay = self._probe_interval
                if self._state == "DEGRADED" and self._backoff_schedule:
                    index = self._consecutive_failures - self._failure_threshold
                    delay = self._backoff_schedule[min(index, len(self._backoff_schedule) - 1)]
            self._stop.wait(delay)

    def start_background(self) -> None:
        with self._condition:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run_background, name="tunnel-health", daemon=True)
            self._thread.start()

    def stop_background(self) -> None:
        with self._condition:
            thread = self._thread
            self._stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def snapshot(self) -> dict[str, Any]:
        """Return a consistent status snapshot with timestamps on the monitor's clock."""
        with self._condition:
            return {
                "state": self._state,
                "consecutive_failures": self._consecutive_failures,
                "server_version": self._server_version,
                "last_error": self._last_error,
                "recover_attempts": self._recover_attempts,
                "last_probe_at": self._last_probe_at,
                "last_recover_at": self._last_recover_at,
                "last_recover_error": self._last_recover_error,
            }


class GracefulStopController:
    """Request a graceful stop on the first signal and force cleanup on the second."""

    def __init__(self, on_first_signal: Callable[[], None] | None = None) -> None:
        self.stopping = False
        self.force_stopping = False
        self._on_first_signal = on_first_signal
        self._emergency_cleanups: list[Callable[[], None]] = []
        self._previous_handlers: dict[signal.Signals, Any] = {}

    def register_emergency_cleanup(self, callback: Callable[[], None]) -> None:
        self._emergency_cleanups.append(callback)

    def handle_signal(self, signum: int, frame: FrameType | None) -> None:
        if not self.stopping:
            self.stopping = True
            if self._on_first_signal is not None:
                self._on_first_signal()
            return
        if self.force_stopping:
            return

        self.force_stopping = True
        failure = None
        for cleanup in self._emergency_cleanups:
            try:
                cleanup()
            except BaseException as error:  # noqa: BLE001 - every emergency callback must run
                if failure is None:
                    failure = error
        raise KeyboardInterrupt from failure

    def install(self) -> None:
        if threading.current_thread() is not threading.main_thread() or self._previous_handlers:
            return
        for signum in (signal.SIGINT, signal.SIGTERM):
            self._previous_handlers[signum] = signal.signal(signum, self.handle_signal)

    def uninstall(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        for signum, handler in self._previous_handlers.items():
            signal.signal(signum, handler)
        self._previous_handlers.clear()

    def __enter__(self) -> Self:
        self.install()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.uninstall()
