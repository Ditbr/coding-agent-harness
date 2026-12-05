"""Exercise batch and evaluation lifecycle and resume without Docker or model calls."""

import asyncio
import importlib.util
import json
import signal
import sys
import threading
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from harness.eval.runner import read_jsonl
from harness.llm.client import LLMResponse, MockLLMClient
from harness.runtime.health import GracefulStopController, ReapReport
from harness.runtime.pool import SyncSandboxPool


def load_script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


batch = load_script("run_agent_batch")
evaluation = load_script("run_swebench_eval")


def write_tasks(path, *ids):
    path.write_text("".join(json.dumps({
        "instance_id": iid, "repo": "example/project", "base_commit": "a" * 40,
        "image": "offline:latest", "problem_statement": f"Task {iid}",
    }) + "\n" for iid in ids), encoding="utf-8")


@pytest.fixture
def batch_cli(monkeypatch, tmp_path):
    dataset = tmp_path / "tasks.jsonl"
    write_tasks(dataset, "first", "second", "third")
    output = tmp_path / "batch"
    monkeypatch.setenv("LLM_API_KEY", "offline-test")
    monkeypatch.setenv("SANDBOX_MEMORY_LIMIT", "2g")
    monkeypatch.setenv("SANDBOX_CPU_CORES", "2")

    def invoke(*args, workers=1):
        monkeypatch.setattr(sys, "argv", [
            "batch", "--dataset", str(dataset), "--output-dir", str(output), "--workers", str(workers), *args,
        ])
        return batch.main()

    return output, invoke


def install_stop_controller(monkeypatch, script):
    controllers = []

    def create(**options):
        controller = GracefulStopController(**options)
        controllers.append(controller)
        return controller

    monkeypatch.setattr(script, "GracefulStopController", create)
    return controllers


def mock_runtime(monkeypatch):
    runtime = Mock()
    runtime.git_diff.return_value = ""
    factory = Mock(side_effect=lambda **options: SimpleNamespace(
        container_name=options["instance_id"], start=runtime.start, stop=runtime.stop,
        git_diff=runtime.git_diff,
    ))
    monkeypatch.setattr(batch, "DockerSandboxRuntime", factory)
    monkeypatch.setattr(batch, "OpenAICompatibleClient", lambda _: MockLLMClient([
        LLMResponse(content="finished") for _ in range(3)
    ]))
    return factory, runtime


def test_batch_pool_metrics_and_runtime_options_do_not_change_resume_fingerprint(
    batch_cli, monkeypatch, capsys,
):
    output, invoke = batch_cli
    factory, runtime = mock_runtime(monkeypatch)
    reap = Mock(return_value=ReapReport())
    monkeypatch.setattr(batch, "ZombieReaper", lambda: SimpleNamespace(reap=reap))
    pool = Mock(side_effect=SyncSandboxPool)
    monkeypatch.setattr(batch, "SyncSandboxPool", pool)
    monitor = Mock()
    monkeypatch.setattr(batch, "TunnelHealthMonitor", lambda: monitor)

    assert invoke("--memory-budget", "4g", "--cpu-budget", "2.0") == 0
    fingerprint = (output / "inputs.json").read_bytes()
    first_config = pool.call_args.args[0]
    assert (first_config.max_containers, first_config.memory_budget_mb, first_config.cpu_budget) == (1, 4096, 2)
    assert first_config.max_per_repo == 2
    assert [entry.kwargs["instance_id"] for entry in factory.call_args_list] == ["first", "second", "third"]
    assert all(entry.kwargs["repo"] == "example/project" for entry in factory.call_args_list)
    assert all(entry.kwargs["image"] == "offline:latest" and entry.kwargs["platform"] == "linux/amd64"
               for entry in factory.call_args_list)
    assert all(entry.kwargs["base_commit"] == "a" * 40 for entry in factory.call_args_list)
    assert runtime.start.call_count == runtime.stop.call_count == 3
    assert (
        "PoolMetrics: peak_active=1, peak_memory_mb=2048, acquired_total=3, released_total=3, "
        "release_errors=0, avg_wait_ms="
    ) in capsys.readouterr().out
    reap.assert_not_called()

    assert invoke(
        "--resume", "--memory-budget", "8192m", "--cpu-budget", "4", "--max-per-repo", "0",
        "--gc-orphans", "--tunnel-recover", workers=2,
    ) == 0
    resumed_config = pool.call_args.args[0]
    assert (resumed_config.max_containers, resumed_config.memory_budget_mb, resumed_config.cpu_budget) == (2, 8192, 4)
    assert resumed_config.max_per_repo == 0
    assert (output / "inputs.json").read_bytes() == fingerprint
    assert factory.call_count == 3
    assert reap.call_args_list == [call(), call()]
    assert monitor.mock_calls == [call.start_background(), call.stop_background()]


@pytest.mark.parametrize("wait_for_sandbox", [False, True])
def test_batch_first_signal_checkpoints_running_task_and_skips_remaining(
    batch_cli, monkeypatch, capsys, wait_for_sandbox,
):
    output, invoke = batch_cli
    controllers = install_stop_controller(monkeypatch, batch)
    factory, runtime = mock_runtime(monkeypatch)
    started = threading.Event()
    waiting = threading.Event()
    close = Mock()
    reap = Mock(return_value=ReapReport(scanned=1, removed=["stale"]))
    monitor = Mock()
    lifecycle = Mock()
    lifecycle.attach_mock(reap, "reap")
    lifecycle.attach_mock(monitor, "monitor")
    lifecycle.attach_mock(close, "close")
    monkeypatch.setattr(batch, "ZombieReaper", lambda: SimpleNamespace(reap=reap))
    monkeypatch.setattr(batch, "TunnelHealthMonitor", lambda: monitor)

    class ObservedPool(SyncSandboxPool):
        def acquire(self, **options):
            if options["instance_id"] == "second":
                assert started.wait(5), "first worker did not start its sandbox"
                waiting.set()
            return super().acquire(**options)

        def close(self):
            close()
            super().close()

    monkeypatch.setattr(batch, "SyncSandboxPool", ObservedPool)

    def request_stop():
        started.set()
        if wait_for_sandbox:
            assert waiting.wait(5), "second worker did not reach pool acquisition"
        controllers[0].handle_signal(signal.SIGINT, None)

    runtime.start.side_effect = request_stop
    original_handler = signal.getsignal(signal.SIGINT)
    assert invoke(
        "--max-per-repo", "1", "--gc-orphans", "--tunnel-recover",
        workers=2 if wait_for_sandbox else 1,
    ) == 130
    assert signal.getsignal(signal.SIGINT) == original_handler
    assert factory.call_count == 1
    assert sorted(file.name for file in (output / "instances").iterdir()) == ["first.json"]
    for filename in ("results.jsonl", "predictions.jsonl"):
        assert [row["instance_id"] for row in read_jsonl(output / filename)] == ["first"]
    assert lifecycle.mock_calls == [
        call.reap(), call.monitor.start_background(), call.close(), call.monitor.stop_background(), call.reap(),
    ]
    printed = capsys.readouterr().out
    assert "Use --resume" in printed
    assert "PoolMetrics:" in printed
    assert printed.count("removed=1") == 2

    runtime.start.side_effect = None
    assert invoke("--resume", "--memory-budget", "4g", "--max-per-repo", "0") == 0
    assert [entry.kwargs["instance_id"] for entry in factory.call_args_list] == ["first", "second", "third"]
    assert [row["instance_id"] for row in read_jsonl(output / "results.jsonl")] == ["first", "second", "third"]


def test_batch_first_signal_unblocks_pool_waiting_for_tunnel_recovery(batch_cli, monkeypatch):
    output, invoke = batch_cli
    controllers = install_stop_controller(monkeypatch, batch)
    factory, _ = mock_runtime(monkeypatch)
    monitor = Mock(state="DEGRADED")
    waiting_cancelled = threading.Event()

    async def wait_until_healthy():
        controllers[0].handle_signal(signal.SIGTERM, None)
        try:
            await asyncio.sleep(2)
        except asyncio.CancelledError:
            waiting_cancelled.set()
            raise
        monitor.state = "HEALTHY"
        return True

    monitor.wait_until_healthy = wait_until_healthy
    monkeypatch.setattr(batch, "TunnelHealthMonitor", lambda: monitor)
    assert invoke("--tunnel-recover") == 130
    assert waiting_cancelled.is_set()
    assert not list((output / "instances").iterdir())
    factory.assert_not_called()
    assert monitor.mock_calls == [call.start_background(), call.stop_background()]


@pytest.mark.parametrize("flag,value", [
    ("--memory-budget", "0g"), ("--memory-budget", "1.5g"), ("--memory-budget", "-2m"),
    ("--cpu-budget", "0"), ("--cpu-budget", "-1"), ("--cpu-budget", "nan"), ("--cpu-budget", "inf"),
])
def test_batch_rejects_invalid_budgets(batch_cli, capsys, flag, value):
    output, invoke = batch_cli
    with pytest.raises(SystemExit) as exc:
        invoke(f"{flag}={value}")
    assert exc.value.code == 2
    assert "error:" in capsys.readouterr().err
    assert not output.exists()


def test_run_instance_without_pool_uses_original_docker_context(monkeypatch, tmp_path):
    runtime = Mock()
    runtime.git_diff.return_value = ""
    direct = Mock(return_value=nullcontext(runtime))
    monkeypatch.setattr(batch, "DockerSandboxRuntime", direct)
    instance = batch.AgentTask("task", "example/project", "a" * 40, "Task", "offline:latest")
    cfg = batch.HarnessConfig()
    llm = MockLLMClient([LLMResponse(content="finished")])
    prediction, result = batch.run_instance(instance, llm, cfg, tmp_path)
    assert prediction.instance_id == "task"
    assert result["status"] == "finished"
    direct.assert_called_once_with(
        image=instance.docker_image, config=cfg.sandbox, platform="linux/amd64", base_commit=instance.base_commit,
    )


@pytest.mark.parametrize("has_summary", [False, True])
def test_eval_first_signal_skips_remaining_and_preserves_summary(monkeypatch, tmp_path, capsys, has_summary):
    docker = pytest.importorskip("docker")
    pytest.importorskip("swebench")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(evaluation, "docker_environment", lambda: {
        "DOCKER_HOST": "tcp://127.0.0.1:2375", "NO_PROXY": "localhost", "no_proxy": "localhost",
    })
    for key in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(key, "localhost")
    docker_client = Mock()
    monkeypatch.setattr(docker, "from_env", docker_client)
    controllers = install_stop_controller(monkeypatch, evaluation)
    reap = Mock(return_value=ReapReport())
    monkeypatch.setattr(evaluation, "ZombieReaper", lambda: SimpleNamespace(reap=reap))
    dataset = tmp_path / "tasks.jsonl"
    write_tasks(dataset, "first", "second", "third")
    predictions = tmp_path / "predictions.jsonl"
    predictions.touch()
    output = tmp_path / "eval"
    summary = output / "summary.json"
    argv = [
        "eval", "--dataset", str(dataset), "--mode", "predictions", "--predictions", str(predictions),
        "--output-dir", str(output), "--workers", "1", "--gc-orphans",
    ]
    if has_summary:
        output.mkdir()
        fingerprint = evaluation.input_fingerprint(["predictions", "default", read_jsonl(dataset), {}])
        (output / "inputs.json").write_text(json.dumps({"fingerprint": fingerprint}), encoding="utf-8")
        summary.write_text('{"previous_summary": true}', encoding="utf-8")
        argv.append("--resume")
    monkeypatch.setattr(sys, "argv", argv)

    def request_stop(row):
        controllers[0].handle_signal(signal.SIGTERM, None)
        return SimpleNamespace(instance_id=row["instance_id"])

    make_spec = Mock(side_effect=request_stop)
    monkeypatch.setattr("swebench.harness.utils.make_test_spec", make_spec)
    assert evaluation.main() == 130
    assert [entry.args[0]["instance_id"] for entry in make_spec.call_args_list] == ["first"]
    assert [file.name for file in (output / "instances").iterdir()] == ["first.json"]
    assert json.loads((output / "instances/first.json").read_text())["status"] == "missing_prediction"
    assert reap.call_args_list == [call(), call()]
    docker_client.assert_not_called()
    assert "Use --resume" in capsys.readouterr().out
    if has_summary:
        assert summary.read_text() == '{"previous_summary": true}'
    else:
        assert not summary.exists()
