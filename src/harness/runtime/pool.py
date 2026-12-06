"""Resource-aware leasing for Docker sandboxes."""

from __future__ import annotations

import asyncio
import math
import os
import re
import threading
import time
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator
from concurrent.futures import Future
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import NotRequired, Protocol, TypedDict, TypeVar, Unpack

from harness.config import SandboxConfig
from harness.runtime.docker import DockerSandboxRuntime

_Snapshot = TypeVar("_Snapshot")


class SandboxLeaseOptions(TypedDict):
    image: str
    instance_id: NotRequired[str]
    repo: NotRequired[str]
    config: NotRequired[SandboxConfig | None]
    workdir: NotRequired[str]
    platform: NotRequired[str | None]
    base_commit: NotRequired[str | None]
    host_mount: NotRequired[str | None]
    workspace_src: NotRequired[str | None]


class _WorkspaceOptions(TypedDict, total=False):
    workspace_src: str


def parse_memory_mb(spec: str | int | None) -> int:
    """Parse whole MiB or GiB, with an unspecified size represented by zero."""
    if spec is None:
        return 0
    if type(spec) is int and spec >= 0:
        return spec
    if isinstance(spec, str):
        match = re.fullmatch(r"([0-9]+)([mg]?)", spec.strip(), re.IGNORECASE)
        if match:
            amount, unit = match.groups()
            return int(amount) * (1024 if unit.lower() == "g" else 1)
    raise ValueError(f"Invalid memory size: {spec!r}")


@dataclass
class SandboxPoolConfig:
    max_containers: int = 4
    memory_budget_mb: int | None = None
    cpu_budget: float | None = None
    max_per_repo: int = 2
    repo_limits: dict[str, int] = field(default_factory=dict)
    pool_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])


@dataclass(frozen=True)
class SandboxLease:
    lease_id: str
    container_name: str
    instance_id: str
    repo: str
    memory_mb: int
    cpu_cores: float
    acquired_at: float


@dataclass
class PoolMetrics:
    active: int
    queued: int
    acquired_total: int
    released_total: int
    release_errors: int
    avg_wait_ms: float
    peak_active: int
    peak_memory_mb: int
    active_memory_mb: int
    active_cpus: float
    active_by_repo: dict[str, int]


class _HealthMonitor(Protocol):
    @property
    def state(self) -> str: ...

    async def wait_until_healthy(self) -> bool: ...


@dataclass(eq=False)
class _Waiter:
    repo: str
    memory_mb: int
    cpus: Decimal


@dataclass
class _Active:
    lease: SandboxLease
    request: _Waiter
    runtime: DockerSandboxRuntime
    startup: asyncio.Task[None]
    cleanup: asyncio.Task[bool] | None = None


class SandboxPool:
    """Lease sandboxes on a single event loop, with FIFO among requests that fit."""

    def __init__(
        self,
        config: SandboxPoolConfig,
        runtime_factory: Callable[..., DockerSandboxRuntime] | None = None,
        health_monitor: _HealthMonitor | None = None,
    ) -> None:
        if config.max_containers < 1:
            raise ValueError("max_containers must be positive")
        if config.memory_budget_mb is not None and config.memory_budget_mb < 0:
            raise ValueError("memory_budget_mb must be nonnegative")
        if config.cpu_budget is not None and (
            not math.isfinite(config.cpu_budget) or config.cpu_budget < 0
        ):
            raise ValueError("cpu_budget must be finite and nonnegative")
        self.config = replace(config, repo_limits=config.repo_limits.copy())
        self._cpu_budget = (
            Decimal(str(config.cpu_budget)) if config.cpu_budget is not None else None
        )
        self._runtime_factory = runtime_factory or DockerSandboxRuntime
        self._health_monitor = health_monitor
        self._condition = asyncio.Condition()
        self._waiters: list[_Waiter] = []
        self._active: dict[str, _Active] = {}
        self._by_repo: Counter[str] = Counter()
        self._memory = 0
        self._cpus = Decimal(0)
        self._acquired = 0
        self._released = 0
        self._release_errors = 0
        self._wait_ms = 0.0
        self._peak_active = 0
        self._peak_memory = 0
        self._closed = False
        self._closed_signal: asyncio.Future[None] | None = None
        self._closing: asyncio.Future[list[bool]] | None = None

    def _fits(self, waiter: _Waiter) -> bool:
        repo_limit = self.config.repo_limits.get(waiter.repo, self.config.max_per_repo)
        memory_budget = self.config.memory_budget_mb
        return (
            len(self._active) < self.config.max_containers
            and (not waiter.repo or repo_limit <= 0 or self._by_repo[waiter.repo] < repo_limit)
            and (memory_budget is None or self._memory + waiter.memory_mb <= memory_budget)
            and (self._cpu_budget is None or self._cpus + waiter.cpus <= self._cpu_budget)
        )

    def _next_waiter(self) -> _Waiter | None:
        return next((waiter for waiter in self._waiters if self._fits(waiter)), None)

    async def _admit(
        self,
        waiter: _Waiter,
        instance_id: str,
        make_runtime: Callable[[], DockerSandboxRuntime],
    ) -> _Active:
        queued_at = time.monotonic()
        self._waiters.append(waiter)
        try:
            while True:
                async with self._condition:
                    await self._condition.wait_for(
                        lambda: self._closed or self._next_waiter() is waiter
                    )
                    if self._closed:
                        raise RuntimeError("Sandbox pool is closed")
                    monitor = self._health_monitor
                    if monitor is None or monitor.state != "DEGRADED":
                        runtime = make_runtime()
                        if runtime.container_name in self._active:
                            raise RuntimeError(f"Sandbox name is already leased: {runtime.container_name}")
                        lease = SandboxLease(
                            uuid.uuid4().hex, runtime.container_name, instance_id, waiter.repo,
                            waiter.memory_mb, float(waiter.cpus), time.time(),
                        )
                        startup = asyncio.create_task(asyncio.to_thread(runtime.start))
                        active = _Active(lease, waiter, runtime, startup)
                        self._active[lease.container_name] = active
                        self._memory += waiter.memory_mb
                        self._cpus += waiter.cpus
                        if waiter.repo:
                            self._by_repo[waiter.repo] += 1
                        self._acquired += 1
                        self._wait_ms += (time.monotonic() - queued_at) * 1000
                        self._peak_active = max(self._peak_active, len(self._active))
                        self._peak_memory = max(self._peak_memory, self._memory)
                        return active
                # Wait outside the condition so releases can proceed during an outage.
                health = asyncio.create_task(monitor.wait_until_healthy())
                try:
                    await asyncio.wait(
                        (health, self._close_signal()), return_when=asyncio.FIRST_COMPLETED,
                    )
                    if health.done():
                        await health
                finally:
                    if not health.done():
                        health.cancel()
                        await asyncio.gather(health, return_exceptions=True)
        finally:
            async with self._condition:
                self._waiters.remove(waiter)
                self._condition.notify_all()

    def _close_signal(self) -> asyncio.Future[None]:
        # Lazily bind the shutdown signal, so construction can happen outside the loop.
        if self._closed_signal is None:
            self._closed_signal = asyncio.get_running_loop().create_future()
        return self._closed_signal

    @asynccontextmanager
    async def acquire(
        self,
        *,
        image: str,
        instance_id: str = "",
        repo: str = "",
        config: SandboxConfig | None = None,
        workdir: str = "/testbed",
        platform: str | None = None,
        base_commit: str | None = None,
        host_mount: str | None = None,
        workspace_src: str | None = None,
    ) -> AsyncIterator[DockerSandboxRuntime]:
        if config is None:
            defaults = SandboxConfig(backend="docker")
            config = replace(
                defaults,
                memory_limit=os.getenv("SANDBOX_MEMORY_LIMIT", defaults.memory_limit),
                cpu_cores=float(os.getenv("SANDBOX_CPU_CORES", str(defaults.cpu_cores))),
            )
        memory = parse_memory_mb(config.memory_limit)
        cpus = config.cpu_cores
        if memory <= 0 or not math.isfinite(cpus) or cpus <= 0:
            raise ValueError("Sandbox memory and CPU limits must be positive and finite")
        if self.config.memory_budget_mb is not None and memory > self.config.memory_budget_mb:
            raise ValueError("Sandbox memory limit exceeds the pool memory budget")
        waiter = _Waiter(repo, memory, Decimal(str(cpus)))
        if self._cpu_budget is not None and waiter.cpus > self._cpu_budget:
            raise ValueError("Sandbox CPU limit exceeds the pool CPU budget")
        # Docker interprets a bare number as bytes, while the pool accepts it as MiB.
        docker_memory = str(config.memory_limit).strip().lower()
        if docker_memory.isdigit():
            docker_memory = f"{memory}m"
        config = replace(config, memory_limit=docker_memory)
        workspace_options: _WorkspaceOptions = (
            {"workspace_src": workspace_src} if workspace_src is not None else {}
        )

        def make_runtime() -> DockerSandboxRuntime:
            return self._runtime_factory(
                image=image, workdir=workdir, config=config, platform=platform,
                base_commit=base_commit, host_mount=host_mount, pool_id=self.config.pool_id,
                instance_id=instance_id, repo=repo, **workspace_options,
            )

        active = await self._admit(waiter, instance_id, make_runtime)
        try:
            await asyncio.shield(active.startup)
            if active.cleanup is not None:
                raise RuntimeError("Sandbox pool is closed")
            yield active.runtime
        finally:
            await asyncio.shield(self._schedule_release(active))

    def _schedule_release(self, active: _Active) -> asyncio.Task[bool]:
        if active.cleanup is None:
            active.cleanup = asyncio.create_task(self._release(active))
        return active.cleanup

    async def _release(self, active: _Active) -> bool:
        stopped = False
        try:
            # A cancelled borrower may leave Docker startup running in its worker thread.
            await asyncio.gather(active.startup, return_exceptions=True)
            await asyncio.to_thread(active.runtime.stop)
            stopped = True
        except Exception:  # noqa: BLE001 - any runtime cleanup failure must return capacity
            self._release_errors += 1
        finally:
            async with self._condition:
                repo = active.lease.repo
                del self._active[active.lease.container_name]
                self._memory -= active.request.memory_mb
                self._cpus -= active.request.cpus
                if repo:
                    self._by_repo[repo] -= 1
                    if self._by_repo[repo] == 0:
                        del self._by_repo[repo]
                self._released += 1
                self._condition.notify_all()
        return stopped

    def active_leases(self) -> list[SandboxLease]:
        return [active.lease for active in self._active.values()]

    def metrics(self) -> PoolMetrics:
        return PoolMetrics(
            active=len(self._active),
            queued=len(self._waiters),
            acquired_total=self._acquired,
            released_total=self._released,
            release_errors=self._release_errors,
            avg_wait_ms=self._wait_ms / self._acquired if self._acquired else 0.0,
            peak_active=self._peak_active,
            peak_memory_mb=self._peak_memory,
            active_memory_mb=self._memory,
            active_cpus=float(self._cpus),
            active_by_repo=dict(self._by_repo),
        )

    async def close_all(self) -> int:
        """Close admissions and return the number of active sandboxes successfully stopped."""
        async with self._condition:
            if self._closing is None:
                self._closed = True
                self._close_signal().set_result(None)
                self._condition.notify_all()
                self._closing = asyncio.gather(
                    *(self._schedule_release(active) for active in self._active.values())
                )
            closing = self._closing
        return sum(await asyncio.shield(closing))


class SyncSandboxPool:
    """Use a SandboxPool from synchronous worker threads."""

    def __init__(
        self,
        config: SandboxPoolConfig,
        runtime_factory: Callable[..., DockerSandboxRuntime] | None = None,
        health_monitor: _HealthMonitor | None = None,
    ) -> None:
        self._pool = SandboxPool(config, runtime_factory, health_monitor)
        self._loop = asyncio.new_event_loop()
        self._lock = threading.Lock()
        self._closing: Future[int] | None = None
        self._stopping_loop = False
        self._thread = threading.Thread(target=self._run_loop, name="sandbox-pool", daemon=True)
        self._thread.start()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                self._loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            self._loop.run_until_complete(self._loop.shutdown_default_executor())
            self._loop.close()

    @contextmanager
    def acquire(self, **kwargs: Unpack[SandboxLeaseOptions]) -> Iterator[DockerSandboxRuntime]:
        manager = self._pool.acquire(**kwargs)
        with self._lock:
            if self._closing is not None:
                raise RuntimeError("Sandbox pool is closed")
            starting = asyncio.run_coroutine_threadsafe(manager.__aenter__(), self._loop)
        try:
            runtime = starting.result()
        except BaseException:
            if (
                not starting.cancel()
                and starting.done()
                and not starting.cancelled()
                and starting.exception() is None
            ):
                # Entry completed before the interrupted caller could take ownership.
                with self._lock:
                    releasing = (
                        asyncio.run_coroutine_threadsafe(manager.__aexit__(None, None, None), self._loop)
                        if self._closing is None else None
                    )
                if releasing is not None:
                    with suppress(Exception):
                        releasing.result()
            raise
        try:
            yield runtime
        finally:
            with self._lock:
                # Once closing starts, the pool stops the lease and the loop finalizes the generator.
                releasing = (
                    asyncio.run_coroutine_threadsafe(manager.__aexit__(None, None, None), self._loop)
                    if self._closing is None else None
                )
            if releasing is not None:
                releasing.result()

    def metrics(self) -> PoolMetrics:
        return self._snapshot(self._pool.metrics)

    def active_leases(self) -> list[SandboxLease]:
        return self._snapshot(self._pool.active_leases)

    def _snapshot(self, read: Callable[[], _Snapshot]) -> _Snapshot:
        result: Future[_Snapshot] = Future()
        with self._lock:
            stopping_loop = self._stopping_loop
            if not stopping_loop:
                self._loop.call_soon_threadsafe(lambda: result.set_result(read()))
        if not stopping_loop:
            return result.result()
        self._thread.join()
        return read()

    async def _shutdown(self) -> int:
        try:
            return await self._pool.close_all()
        finally:
            with self._lock:
                self._stopping_loop = True
                self._loop.call_soon(self._loop.stop)

    def close(self) -> None:
        with self._lock:
            if self._closing is None:
                self._closing = asyncio.run_coroutine_threadsafe(self._shutdown(), self._loop)
            closing = self._closing
        closing.result()
        self._thread.join()
