"""Offline tests for sandbox labels, scheduling and lifecycle."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from harness.config import SandboxConfig
from harness.runtime.docker import DockerSandboxRuntime
from harness.runtime.pool import SandboxPool, SandboxPoolConfig, SyncSandboxPool, parse_memory_mb


@pytest.mark.parametrize(
    ("spec", "expected"),
    [("4g", 4096), ("4G", 4096), ("2048m", 2048), ("512M", 512), (512, 512),
     (" 512 ", 512), (0, 0), (None, 0)],
)
def test_parse_memory_mb(spec, expected):
    assert parse_memory_mb(spec) == expected


@pytest.mark.parametrize("spec", ["", "abc", "1.5g", "2k", "-1g", -1, 1.2, True])
def test_parse_memory_mb_rejects_invalid_sizes(spec):
    with pytest.raises(ValueError, match="Invalid memory size"):
        parse_memory_mb(spec)


def test_managed_labels_are_passed_before_the_image(monkeypatch):
    monkeypatch.setattr("harness.runtime.docker.time.time", lambda: 1700000000.5)
    extras = {"example.extra": "a value", "coding-harness.managed": "true"}
    runtime = DockerSandboxRuntime(
        "image:latest", pool_id="pool", instance_id="example-1", repo="owner/repo",
        extra_labels=extras,
    )
    extras["coding-harness.managed"] = "false"
    args = runtime.build_run_args()
    labels = dict(
        args[index + 1].split("=", 1) for index, arg in enumerate(args[:-2]) if arg == "--label"
    )
    assert labels == runtime.labels == {
        "coding-harness.managed": "true",
        "coding-harness.created_at": "1700000000",
        "coding-harness.pool": "pool",
        "coding-harness.instance": "example-1",
        "coding-harness.repo": "owner/repo",
        "example.extra": "a value",
    }
    runtime.labels.clear()
    assert runtime.labels == labels
    assert args[-2:] == ["image:latest", "infinity"]
    plain = DockerSandboxRuntime("image:latest")
    assert set(plain.labels) == {"coding-harness.managed", "coding-harness.created_at"}
    with pytest.raises(ValueError, match="managed"):
        DockerSandboxRuntime(extra_labels={"coding-harness.managed": "false"})


def fake_runtime_factory(**kwargs):
    return SimpleNamespace(
        container_name=kwargs["instance_id"],
        options=kwargs,
        start=Mock(),
        stop=Mock(),
    )


async def wait_for(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0)


@pytest.mark.parametrize(
    ("limits", "sandbox", "expected_peak"),
    [
        ({"max_containers": 1}, SandboxConfig(), 1),
        ({"memory_budget_mb": 800}, SandboxConfig(memory_limit="512m"), 1),
        ({"cpu_budget": 0.3}, SandboxConfig(cpu_cores=0.1), 3),
    ],
    ids=["slots", "memory", "fractional-cpu"],
)
def test_quotas_block_and_wake_waiters(limits, sandbox, expected_peak):
    async def exercise():
        pool = SandboxPool(SandboxPoolConfig(**limits), fake_runtime_factory)
        releases = [asyncio.Event() for _ in range(expected_peak + 1)]
        entered = [asyncio.Event() for _ in releases]

        async def hold(index):
            async with pool.acquire(
                image="test", instance_id=str(index), config=sandbox,
            ):
                entered[index].set()
                await releases[index].wait()

        async with asyncio.TaskGroup() as group:
            for index in range(expected_peak):
                group.create_task(hold(index))
                await asyncio.wait_for(entered[index].wait(), 3)
            group.create_task(hold(expected_peak))
            await wait_for(lambda: pool.metrics().queued == 1)
            assert not entered[-1].is_set()
            assert pool.metrics().active == expected_peak
            releases[0].set()
            await asyncio.wait_for(entered[-1].wait(), 3)
            for release in releases:
                release.set()

        metrics = pool.metrics()
        assert metrics.peak_active == expected_peak
        assert metrics.peak_memory_mb == expected_peak * parse_memory_mb(sandbox.memory_limit)
        assert metrics.acquired_total == metrics.released_total == len(releases)
        assert metrics.active == metrics.queued == metrics.release_errors == 0
        assert metrics.active_memory_mb == metrics.active_cpus == 0
        assert metrics.active_by_repo == {}

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "limits", [{"max_per_repo": 1}, {"repo_limits": {"owner/alpha": 1}}],
)
def test_blocked_repository_does_not_hold_up_another_repository(limits):
    async def exercise():
        pool = SandboxPool(SandboxPoolConfig(max_containers=2, **limits), fake_runtime_factory)
        async with pool.acquire(image="test", instance_id="a1", repo="owner/alpha"):
            second = pool.acquire(image="test", instance_id="a2", repo="owner/alpha")
            waiting = asyncio.create_task(second.__aenter__())
            await wait_for(lambda: pool.metrics().queued == 1)
            async with asyncio.timeout(3):
                async with pool.acquire(image="test", instance_id="b1", repo="owner/beta"):
                    assert not waiting.done()
                    assert pool.metrics().active_by_repo == {"owner/alpha": 1, "owner/beta": 1}
                    assert {lease.container_name for lease in pool.active_leases()} == {"a1", "b1"}
        await asyncio.wait_for(waiting, 3)
        await second.__aexit__(None, None, None)
        assert pool.metrics().acquired_total == 3

    asyncio.run(exercise())


def test_pool_reserves_environment_defaults_and_passes_runtime_options(monkeypatch):
    monkeypatch.setenv("SANDBOX_MEMORY_LIMIT", "512")
    monkeypatch.setenv("SANDBOX_CPU_CORES", "0.5")

    async def exercise():
        pool = SandboxPool(
            SandboxPoolConfig(memory_budget_mb=512, cpu_budget=0.5, pool_id="pool"),
            fake_runtime_factory,
        )
        async with pool.acquire(
            image="test", instance_id="a1", repo="owner/alpha", workdir="/work",
            platform="linux/amd64", base_commit="abc", host_mount="/fixture",
        ) as runtime:
            lease, = pool.active_leases()
            assert (lease.memory_mb, lease.cpu_cores, lease.repo) == (512, 0.5, "owner/alpha")
            assert runtime.options == {
                "image": "test", "instance_id": "a1", "repo": "owner/alpha",
                "workdir": "/work", "platform": "linux/amd64", "base_commit": "abc",
                "host_mount": "/fixture", "pool_id": "pool",
                "config": SandboxConfig(backend="docker", memory_limit="512m", cpu_cores=0.5),
            }
        for config, error in [
            (SandboxConfig(memory_limit="513m", cpu_cores=0.5), "memory budget"),
            (SandboxConfig(memory_limit="512m", cpu_cores=0.6), "CPU budget"),
        ]:
            with pytest.raises(ValueError, match=error):
                async with pool.acquire(image="test", config=config):
                    pytest.fail("An impossible request must be rejected")
        assert pool.metrics().queued == 0

    asyncio.run(exercise())


def test_pool_passes_workspace_src_to_runtime():
    async def exercise():
        pool = SandboxPool(SandboxPoolConfig(), fake_runtime_factory)
        async with pool.acquire(image="test", workspace_src="/client/checkout") as runtime:
            assert runtime.options["workspace_src"] == "/client/checkout"
            assert runtime.options["host_mount"] is None

    asyncio.run(exercise())


def test_start_body_and_cleanup_failures_release_capacity():
    async def exercise():
        startup = fake_runtime_factory(instance_id="startup")
        startup.start.side_effect = RuntimeError("start failed")
        cleanup = fake_runtime_factory(instance_id="cleanup")
        cleanup.stop.side_effect = OSError("stop failed")
        replacement = fake_runtime_factory(instance_id="replacement")
        factory = Mock(side_effect=[startup, cleanup, replacement])
        pool = SandboxPool(SandboxPoolConfig(max_containers=1), factory)

        with pytest.raises(RuntimeError, match="start failed"):
            async with pool.acquire(image="test"):
                pytest.fail("The failing runtime must not be returned")
        startup.stop.assert_called_once()
        assert pool.metrics().active == pool.metrics().release_errors == 0

        with pytest.raises(LookupError, match="body failed"):
            async with pool.acquire(image="test"):
                raise LookupError("body failed")
        cleanup.stop.assert_called_once()
        assert pool.metrics().active == 0
        assert pool.metrics().release_errors == 1

        async with pool.acquire(image="test") as runtime:
            assert runtime is replacement
        assert pool.metrics().released_total == 3

    asyncio.run(exercise())


def test_cancellation_during_startup_keeps_capacity_until_docker_is_stopped():
    async def exercise():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        allow_start = threading.Event()
        runtime = fake_runtime_factory(instance_id="startup")

        def start():
            loop.call_soon_threadsafe(started.set)
            assert allow_start.wait(3)

        runtime.start.side_effect = start
        pool = SandboxPool(SandboxPoolConfig(max_containers=1), Mock(return_value=runtime))

        async def borrow(instance_id):
            async with pool.acquire(image="test", instance_id=instance_id):
                pytest.fail("Cancelled borrowers must not enter their lease")

        starting = asyncio.create_task(borrow("startup"))
        try:
            await asyncio.wait_for(started.wait(), 3)
            starting.cancel()
            queued = asyncio.create_task(borrow("queued"))
            await wait_for(lambda: pool.metrics().queued == 1)
            queued.cancel()
            with pytest.raises(asyncio.CancelledError):
                await queued
            assert pool.metrics().active == 1
            runtime.stop.assert_not_called()
        finally:
            allow_start.set()
        with pytest.raises(asyncio.CancelledError):
            await starting
        runtime.stop.assert_called_once()
        assert pool.metrics().active == pool.metrics().queued == 0

    asyncio.run(exercise())


def test_health_gate_and_emergency_close():
    async def exercise():
        ready = asyncio.Event()
        monitor = SimpleNamespace(state="DEGRADED", wait_until_healthy=ready.wait)
        factory = Mock(side_effect=fake_runtime_factory)
        pool = SandboxPool(SandboxPoolConfig(), factory, monitor)

        pending = pool.acquire(image="test", instance_id="recover")
        recovering = asyncio.create_task(pending.__aenter__())
        await wait_for(lambda: pool.metrics().queued == 1)
        factory.assert_not_called()
        monitor.state = "HEALTHY"
        ready.set()
        runtime = await asyncio.wait_for(recovering, 3)
        runtime.start.assert_called_once()

        monitor.state = "DEGRADED"
        ready.clear()
        waiting = asyncio.create_task(pool.acquire(image="test", instance_id="waiting").__aenter__())
        await wait_for(lambda: pool.metrics().queued == 1)
        assert await asyncio.wait_for(pool.close_all(), 3) == 1
        with pytest.raises(RuntimeError, match="closed"):
            await asyncio.wait_for(waiting, 3)
        await pending.__aexit__(None, None, None)
        runtime.stop.assert_called_once()
        assert pool.metrics().active == pool.metrics().queued == 0

    asyncio.run(exercise())


def test_sync_pool_coordinates_concurrent_threads_and_closes():
    pool = SyncSandboxPool(SandboxPoolConfig(max_containers=2), fake_runtime_factory)
    first_pair = threading.Barrier(2)

    def work(index):
        with pool.acquire(image="test", instance_id=str(index), repo="owner/repo") as runtime:
            if index < 2:
                first_pair.wait(timeout=3)
            return runtime.container_name

    try:
        with ThreadPoolExecutor(max_workers=6) as workers:
            assert list(workers.map(work, range(12))) == [str(index) for index in range(12)]
        assert pool.metrics().peak_active == 2
        assert pool.metrics().acquired_total == pool.metrics().released_total == 12
    finally:
        pool.close()
    pool.close()
    assert pool.active_leases() == []
    with pytest.raises(RuntimeError, match="closed"), pool.acquire(image="test"):
        pytest.fail("A closed bridge must not accept work")


def test_sync_close_stops_active_leases_once():
    runtime = fake_runtime_factory(instance_id="running")
    pool = SyncSandboxPool(SandboxPoolConfig(), Mock(return_value=runtime))

    def inspect_during_stop():
        assert pool.metrics().active == 1

    runtime.stop.side_effect = inspect_during_stop
    with pool.acquire(image="test"):
        pool.close()
        assert pool.metrics().active == pool.metrics().release_errors == 0
    pool.close()
    runtime.stop.assert_called_once()


def test_sync_acquire_releases_lease_if_interrupted_after_entry(monkeypatch):
    runtime = fake_runtime_factory(instance_id="interrupted")
    pool = SyncSandboxPool(SandboxPoolConfig(max_containers=1), Mock(return_value=runtime))
    submit = asyncio.run_coroutine_threadsafe
    interrupt = True

    def interrupt_after_entry(coroutine, loop):
        nonlocal interrupt
        starting = submit(coroutine, loop)
        if not interrupt:
            return starting
        interrupt = False
        result = starting.result

        def interrupted_result():
            result(timeout=3)
            raise KeyboardInterrupt

        starting.result = interrupted_result
        return starting

    try:
        with monkeypatch.context() as patch:
            patch.setattr(asyncio, "run_coroutine_threadsafe", interrupt_after_entry)
            with pytest.raises(KeyboardInterrupt), pool.acquire(image="test"):
                pytest.fail("The interrupted acquisition must not yield a lease")

        runtime.start.assert_called_once_with()
        runtime.stop.assert_called_once_with()
        assert pool.active_leases() == []
        assert pool.metrics().acquired_total == pool.metrics().released_total == 1
    finally:
        pool.close()
