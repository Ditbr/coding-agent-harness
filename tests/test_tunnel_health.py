"""Offline tests for managed container GC, tunnel health, and staged shutdown."""

import asyncio
import json
import signal
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from harness.runtime.docker_env import docker_environment
from harness.runtime.health import GracefulStopController, TunnelHealthMonitor, ZombieReaper
from harness.runtime.pool import SandboxPool, SandboxPoolConfig


def _result(stdout="", *, code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def _row(name, state, labels="coding-harness.managed=true", **fields):
    return json.dumps({
        "ID": f"id-{name}", "Names": name, "State": state, "Status": state,
        "Labels": labels, **fields,
    })


def _listing(*rows):
    return _result("\n".join(rows))


def _commands(runner):
    return [call.args[0] for call in runner.call_args_list]


def test_reap_only_removes_managed_terminal_or_expired_containers(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "existing.example")
    runner = Mock(side_effect=[
        _listing(
            _row("exited", "EXITED"),
            _row("dead", "dead"),
            _row("created", "created"),
            _row("expired", "running", "coding-harness.managed=true,coding-harness.created_at=200"),
            _row("fresh", "running", "coding-harness.managed=true,coding-harness.created_at=201"),
            _row("active", "exited"),
            _row("untagged", "exited", ""),
            _row("false", "dead", "coding-harness.managed=false,coding-harness.created_at=100"),
            _row("unknown-age", "running"),
        ),
        *[_result()] * 4,
    ])

    report = ZombieReaper(runner).reap(now=2000, active_names={"active"})
    assert report.to_dict() == {
        "scanned": 9,
        "matched": ["exited", "dead", "created", "expired"],
        "removed": ["exited", "dead", "created", "expired"],
        "skipped_active": ["active"],
        "errors": [],
        "dry_run": False,
    }
    assert _commands(runner) == [
        ["docker", "ps", "-a", "--filter", "label=coding-harness.managed=true", "--format", "{{json .}}"],
        *[["docker", "rm", "-f", f"id-{name}"] for name in report.removed],
    ]
    for call in runner.call_args_list:
        assert call.kwargs["timeout"] == 15
        assert call.kwargs["env"] == docker_environment()


def test_dry_run_and_created_at_fallback():
    docker_date = "1970-01-01 00:05:00 +0000 DaemonTime"
    runner = Mock(return_value=_listing(
        _row("older", "running", CreatedAt=docker_date),
        _row(
            "newer", "running",
            "coding-harness.managed=true,coding-harness.created_at=500,extra=a=b",
            CreatedAt=docker_date,
        ),
        _row(
            "unknown", "running",
            "coding-harness.managed=true,coding-harness.created_at=nan",
            CreatedAt="unavailable",
        ),
    ))

    reaper = ZombieReaper(runner)
    containers = reaper.list_managed_containers()
    assert [container.created_at for container in containers] == [300.0, 500.0, None]
    assert containers[1].labels["extra"] == "a=b"
    runner.reset_mock()

    report = reaper.reap(now=2200, dry_run=True)
    assert report.dry_run
    assert report.matched == ["older"]
    assert report.removed == report.errors == []
    runner.assert_called_once()


def test_reap_reports_failures_and_continues_removing_other_candidates():
    runner = Mock(side_effect=[
        _listing(_row("first", "dead"), _row("second", "exited"), _row("third", "dead")),
        _result(code=1, stderr="daemon rejected removal"),
        subprocess.TimeoutExpired("docker rm", 15),
        _result(),
    ])
    report = ZombieReaper(runner).reap()
    assert report.matched == ["first", "second", "third"]
    assert report.removed == ["third"]
    assert report.errors[0] == "first: daemon rejected removal"
    assert report.errors[1].startswith("second: ")

    runner = Mock(side_effect=FileNotFoundError("Docker unavailable"))
    assert ZombieReaper(runner).reap().errors == ["docker ps: Docker unavailable"]
    runner.assert_called_once()


def test_monitor_threshold_cooldown_and_environment_command(monkeypatch):
    monkeypatch.setenv("HARNESS_TUNNEL_RECOVER_CMD", 'restart-tunnel --name "remote docker"')
    now = 0.0
    offline = _result(code=1, stderr="offline")
    runner = Mock(side_effect=[
        offline, offline, _result(), offline, offline, _result(code=1, stderr="recovery failed"),
        _result("27.0.3\n"),
    ])
    monitor = TunnelHealthMonitor(runner=runner, clock=lambda: now)
    assert monitor.state == "HEALTHY"
    assert not monitor.probe_once()
    assert monitor.state == "HEALTHY"
    assert not monitor.probe_once()
    assert monitor.state == "DEGRADED"
    now = 59.0
    assert not monitor.probe_once()
    recover_cmd = ["restart-tunnel", "--name", "remote docker"]
    assert _commands(runner).count(recover_cmd) == 1
    assert monitor.snapshot()["last_error"] == "offline"
    now = 60.0
    assert not monitor.probe_once()
    assert monitor.snapshot()["last_recover_error"] == "recovery failed"
    assert monitor.probe_once()
    assert monitor.snapshot() == {
        "state": "HEALTHY",
        "consecutive_failures": 0,
        "server_version": "27.0.3",
        "last_error": None,
        "recover_attempts": 2,
        "last_probe_at": 60.0,
        "last_recover_at": 60.0,
        "last_recover_error": "recovery failed",
    }
    assert _commands(runner).count(recover_cmd) == 2
    assert _commands(runner)[0] == ["docker", "info", "--format", "{{.ServerVersion}}"]
    for call in runner.call_args_list:
        assert call.kwargs["timeout"] == 15
        assert call.kwargs["env"] == docker_environment()


def test_monitor_wakes_async_waiters_on_multiple_loops_and_a_thread():
    runner = Mock(side_effect=[_result(code=1), _result("27.0.3")])
    monitor = TunnelHealthMonitor(failure_threshold=1, recover_cmd=[], runner=runner)
    assert not monitor.probe_once()

    async def async_wait(ready):
        assert not await monitor.wait_until_healthy(timeout=0.001)
        asyncio.get_running_loop().call_soon(ready.set)
        return await monitor.wait_until_healthy(timeout=3)

    def sync_wait(ready):
        assert not monitor.wait_until_healthy_sync(timeout=0.001)
        ready.set()
        return monitor.wait_until_healthy_sync(timeout=3)

    readiness = [threading.Event() for _ in range(3)]
    with ThreadPoolExecutor(max_workers=3) as workers:
        waiting = [
            workers.submit(asyncio.run, async_wait(readiness[0])),
            workers.submit(asyncio.run, async_wait(readiness[1])),
            workers.submit(sync_wait, readiness[2]),
        ]
        assert all(ready.wait(3) for ready in readiness)
        assert all(not future.done() for future in waiting)
        assert monitor.probe_once()
        assert all(future.result(timeout=3) for future in waiting)


def test_monitor_gates_sandbox_pool_until_docker_recovers():
    async def exercise():
        runner = Mock(side_effect=[subprocess.TimeoutExpired("docker info", 15), _result("27.0.3")])
        monitor = TunnelHealthMonitor(failure_threshold=1, recover_cmd=[], runner=runner)
        assert not monitor.probe_once()
        runtime = SimpleNamespace(container_name="test", start=Mock(), stop=Mock())
        factory = Mock(return_value=runtime)
        pool = SandboxPool(SandboxPoolConfig(), factory, monitor)

        async def borrow():
            async with pool.acquire(image="test") as leased:
                assert leased is runtime

        async with asyncio.timeout(3):
            async with asyncio.TaskGroup() as group:
                borrowing = group.create_task(borrow())
                while pool.metrics().queued != 1:
                    await asyncio.sleep(0)
                factory.assert_not_called()
                assert not borrowing.done()
                assert await asyncio.to_thread(monitor.probe_once)

        runtime.start.assert_called_once_with()
        runtime.stop.assert_called_once_with()
        assert pool.metrics().active == 0

    asyncio.run(exercise())


def test_monitor_background_start_and_stop_are_idempotent():
    probed = threading.Event()

    def run(*args, **kwargs):
        assert threading.current_thread().daemon
        probed.set()
        return _result("27.0.3")

    runner = Mock(side_effect=run)
    monitor = TunnelHealthMonitor(runner=runner, recover_cmd=[])
    for expected_calls in (1, 2):
        probed.clear()
        try:
            monitor.start_background()
            monitor.start_background()
            assert probed.wait(3)
        finally:
            monitor.stop_background()
        monitor.stop_background()
        assert runner.call_count == expected_calls


def test_monitor_background_backs_off_and_resets_after_recovery():
    runner = Mock(side_effect=[*[_result(code=1)] * 5, _result("27.0.3")])
    monitor = TunnelHealthMonitor(runner=runner, recover_cmd=[])
    delays = []

    def record_delay(delay):
        delays.append(delay)
        if len(delays) == 6:
            monitor.stop_background()

    monitor._stop.wait = record_delay
    monitor._run_background()
    assert delays == [30.0, 5.0, 10.0, 20.0, 20.0, 30.0]


def test_stop_controller_runs_all_emergency_cleanups_on_second_signal():
    first = Mock()
    broken_cleanup = Mock(side_effect=RuntimeError("cleanup failed"))
    cleanup = Mock()
    controller = GracefulStopController(on_first_signal=first)
    controller.register_emergency_cleanup(broken_cleanup)
    controller.register_emergency_cleanup(cleanup)

    controller.handle_signal(signal.SIGTERM, None)
    assert controller.stopping
    assert not controller.force_stopping
    first.assert_called_once_with()
    cleanup.assert_not_called()
    broken_cleanup.assert_not_called()

    with pytest.raises(KeyboardInterrupt) as exc_info:
        controller.handle_signal(signal.SIGINT, None)
    assert controller.force_stopping
    assert str(exc_info.value.__cause__) == "cleanup failed"
    first.assert_called_once_with()
    broken_cleanup.assert_called_once_with()
    cleanup.assert_called_once_with()


def test_stop_controller_restores_handlers_and_gracefully_skips_worker_installation():
    controller = GracefulStopController()
    signals = (signal.SIGINT, signal.SIGTERM)
    previous = [signal.getsignal(signum) for signum in signals]
    with controller:
        controller.install()
        assert [signal.getsignal(signum) for signum in signals] == [controller.handle_signal] * 2
        with ThreadPoolExecutor(max_workers=1) as workers:
            workers.submit(controller.uninstall).result(timeout=3)
        assert [signal.getsignal(signum) for signum in signals] == [controller.handle_signal] * 2
    assert [signal.getsignal(signum) for signum in signals] == previous

    def enter_in_worker():
        with controller:
            assert [signal.getsignal(signum) for signum in signals] == previous

    with ThreadPoolExecutor(max_workers=1) as workers:
        workers.submit(enter_in_worker).result(timeout=3)
