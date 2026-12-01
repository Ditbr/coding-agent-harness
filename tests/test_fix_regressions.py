"""Regressions for Docker transport, batch resume, and opt-in agent features."""

import argparse
import importlib.util
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from stat import S_IMODE
from types import SimpleNamespace
from unittest.mock import Mock

try:
    import pytest
except ModuleNotFoundError as exc:
    from unittest import SkipTest

    raise SkipTest("Fix regressions require pytest") from exc

from harness.agent.controller import AgentController
from harness.config import ContextConfig, HarnessConfig
from harness.context.manager import COMPACTION_SECTIONS, ContextManager
from harness.eval.artifacts import atomic_write
from harness.eval.models import Prediction
from harness.eval.runner import infrastructure_failures
from harness.events.schema import EventType, Observation, TokenUsage, ToolCallRequest
from harness.events.stream import EventStream
from harness.llm.client import LLMResponse, MockLLMClient
from harness.repomap.mapper import RepoMapper
from harness.runtime.base import CommandResult
from harness.runtime.docker import DockerSandboxRuntime
from harness.runtime.docker_env import docker_environment
from harness.runtime.local import LocalWorkspaceRuntime
from harness.tools.aci import build_default_tool_registry
from harness.tools.verification import VerificationGate


def load_script(name):
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py",
    )
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


def test_audited_timeouts_do_not_block_day3_acceptance(monkeypatch, tmp_path):
    script = load_script("report_week3_day3")
    monkeypatch.chdir(tmp_path)
    plan = tmp_path / "docs/week3-plan.md"
    plan.parent.mkdir()
    original = (
        "- [ ] **实验 A · 纯 Harness 增益拆因\n"
        "- [ ] **实验 B · 零前缀破坏全缓存验证\n"
        "Day 3 评测正在后台运行。 [后台日志](../runs/week3/day3/run.log)\n"
    )
    plan.write_text(original, encoding="utf-8")
    noisy = {"instance_id": "audited", "resolved": False, "status": "timeout"}
    clean = {"instance_id": "clean", "resolved": False, "status": "missing_prediction"}
    failures = infrastructure_failures([noisy, clean], {"audited"})
    assert failures["noise_infra_failures"] == [{"instance_id": "audited", "status": "timeout"}]
    assert failures["clean_infra_failures"] == [{"instance_id": "clean", "status": "missing_prediction"}]
    noisy_category, _ = script.classify(noisy, {}, {}, {}, {}, {}, [], noise_ids={"audited"})
    clean_category, _ = script.classify(clean, {}, {}, {}, {}, {}, [], noise_ids={"audited"})
    assert noisy_category == "噪声题超时"
    assert clean_category == "评测中断"
    script.update_week_plan({"variant": {"audited": {"category": noisy_category}, "clean": {"category": clean_category}}})
    assert plan.read_text(encoding="utf-8") == original
    script.update_week_plan({"variant": {"audited": {"category": noisy_category}}})
    assert plan.read_text(encoding="utf-8").count("- [x]") == 2


def test_default_context_replays_entire_prefix_and_allows_legacy_masking(monkeypatch):
    monkeypatch.delenv("HARNESS_KEEP_RECENT_OBSERVATIONS", raising=False)
    config = HarnessConfig.from_env().context
    assert config.keep_recent_observations == 0
    assert config.compaction_trigger_tokens == 65_000 and not config.auto_compact
    ctx = ContextManager(config=config)
    ctx.add_user_message("Fix it")
    for index in range(18):
        ctx.add_observation(Observation("view_file", "ok", "line " * 900, call_id=str(index)))
    original = ctx.build_messages()
    ctx.add_observation(Observation("view_file", "ok", "more", call_id="more"))
    assert ctx.build_messages()[:-1] == original
    assert all("Observation masked" not in msg["content"] for msg in original)
    monkeypatch.setenv("HARNESS_KEEP_RECENT_OBSERVATIONS", "16")
    assert HarnessConfig.from_env().context.keep_recent_observations == 16


def test_audit_recovers_django_empty_subtest_failures_from_log(tmp_path):
    script = load_script("audit_swebench_controls")
    case = "test_invalid (forms_tests.ValidatorTests)"
    missing = "test_missing (forms_tests.ValidatorTests)"
    logfile = tmp_path / "test_output.txt"
    logfile.write_text(f"FAIL: {case} [EmailValidator] (value='a')\n", encoding="utf-8")
    result = {
        "instance_id": "django__django-13212",
        "observed_f2p_failures": [],
        "fail_to_pass": {"failure": [case, missing]},
    }
    assert script.observed_empty_failures(result, logfile) == [case]


def test_docker_proxy_and_pipefail(monkeypatch, tmp_path):
    monkeypatch.setenv("SANDBOX_DOCKER_EXEC", "cli")
    merger = docker_environment({"NO_PROXY": "one.test,localhost", "no_proxy": "two.test"})
    assert merger["NO_PROXY"] == merger["no_proxy"] == "127.0.0.1,localhost,::1,one.test,two.test"
    assert LocalWorkspaceRuntime(tmp_path).run_command("false | true").exit_code != 0
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:1234")
    runner = Mock(side_effect=[
        SimpleNamespace(returncode=0, stdout="id", stderr=""),
        SimpleNamespace(returncode=0, stdout="", stderr=""),
        SimpleNamespace(returncode=1, stdout="", stderr=""),
        SimpleNamespace(returncode=0, stdout="", stderr=""),
    ])
    monkeypatch.setattr("harness.runtime.docker.subprocess.run", runner)
    with DockerSandboxRuntime() as runtime:
        assert runtime.run_command("false | true").exit_code != 0
    assert all(
        "127.0.0.1" in call.kwargs["env"]["NO_PROXY"]
        and call.kwargs["env"]["HTTP_PROXY"] == os.environ["HTTP_PROXY"]
        for call in runner.call_args_list
    )
    assert "bash -o pipefail" in " ".join(runner.call_args_list[2].args[0])


@pytest.mark.parametrize("export_timeout", [False, True])
def test_docker_host_exec_timeout_preserves_patch(monkeypatch, export_timeout):
    monkeypatch.setenv("SANDBOX_DOCKER_EXEC", "cli")
    patch = "diff --git a/file.py b/file.py\n--- a/file.py\n+++ b/file.py\n@@ -1 +1 @@\n-old\n+new\n"
    actions = [
        subprocess.CompletedProcess([], 0, stdout="container", stderr=""),
        subprocess.CompletedProcess([], 0, stdout="", stderr=""),
        subprocess.TimeoutExpired("docker exec", 11, output=b"partial\n", stderr=b"cli stalled\n"),
    ]
    if export_timeout:
        actions.append(subprocess.TimeoutExpired("docker exec", 40, output=b"partial diff"))
    actions.extend([
        subprocess.CompletedProcess([], 0, stdout=patch, stderr=""),
        subprocess.CompletedProcess([], 0, stdout="", stderr=""),
    ])
    runner = Mock(side_effect=actions)
    monkeypatch.setattr("harness.runtime.docker.subprocess.run", runner)

    with DockerSandboxRuntime() as runtime:
        result = runtime.run_command("git status; git diff", timeout=1)
        assert result.timed_out and result.exit_code == 124
        assert result.stdout == "partial\n"
        assert "cli stalled" in result.stderr
        assert runtime.git_diff() == patch
        calls = [call.args[0] for call in runner.call_args_list]
        assert all(args[1] == "exec" and args[4] == "container" for args in calls[1:])
        assert sum("git diff --cached" in args[-1] for args in calls) == 1 + export_timeout

    assert runner.call_args.args[0] == ["docker", "rm", "-f", "container"]


def test_evaluation_retries_requests_errors_and_writes_all_rows(monkeypatch, tmp_path):
    docker = pytest.importorskip("docker")
    pytest.importorskip("swebench")
    from requests.exceptions import ConnectionError

    script = load_script("run_swebench_eval")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:12345")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setattr(script.time, "sleep", lambda _: None)
    client = Mock()
    client.images.get.side_effect = [ConnectionError("connection reset"), None]
    monkeypatch.setattr(docker, "from_env", Mock(return_value=client))
    monkeypatch.setattr(
        "swebench.harness.utils.make_test_spec",
        lambda row: SimpleNamespace(instance_id=row["instance_id"], image="image"),
    )
    def grade(spec, *args, **kwargs):
        return spec.instance_id, {spec.instance_id: {
            "resolved": True, "tests_status": {"FAIL_TO_PASS": {}, "PASS_TO_PASS": {}},
        }}
    monkeypatch.setattr("swebench.harness.run_evaluation.run_instance", grade)
    args = argparse.Namespace(
        mode="predictions", network="default", retries=1, docker_timeout=5, timeout=5,
        workers=1, resume=False,
    )
    rows = [{"instance_id": "task"}, {"instance_id": "empty"}]
    predictions = {
        iid: {"model_name_or_path": "model", "model_patch": patch}
        for iid, patch in (("task", "patch"), ("empty", ""))
    }
    report = script.evaluate(args, rows, predictions)
    assert report["resolved"] == 1
    assert [r["status"] for r in report["instances"]] == ["resolved", "empty_patch"]
    assert report["instances"][0]["attempts"] == 2
    assert (tmp_path / "instances/task.json").is_file()
    args.resume = True
    docker.from_env.reset_mock()
    assert script.evaluate(args, rows, predictions)["resolved"] == 1
    docker.from_env.assert_not_called()

    docker.from_env.side_effect = ConnectionError("connection refused")
    predictions["failed"] = predictions["task"]
    report = script.evaluate(args, [*rows, {"instance_id": "failed"}], predictions)
    assert report["total"] == 3 and report["resolved"] == 1
    assert report["instances"][-1]["status"] == "evaluation_error"
    assert report["instances"][-1]["attempts"] == 2
    assert (tmp_path / "instances/failed.json").is_file()


def test_evaluation_injects_pip_no_build_isolation_env(monkeypatch, tmp_path):
    docker = pytest.importorskip("docker")
    pytest.importorskip("swebench")

    script = load_script("run_swebench_eval")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:12345")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)

    captured_kwargs = []
    client = Mock()
    client.containers.create.side_effect = lambda *a, **kw: captured_kwargs.append(kw)
    monkeypatch.setattr(docker, "from_env", Mock(return_value=client))
    monkeypatch.setattr(
        "swebench.harness.utils.make_test_spec",
        lambda row: SimpleNamespace(instance_id=row["instance_id"], image="image"),
    )

    def grade(spec, prediction, docker_client, *args, **kwargs):
        docker_client.containers.create("image")
        docker_client.containers.create("image", environment={"FOO": "bar"})
        docker_client.containers.create("image", environment=["PIP_NO_BUILD_ISOLATION=0", "FOO=bar"])
        return spec.instance_id, {spec.instance_id: {
            "resolved": True, "tests_status": {"FAIL_TO_PASS": {}, "PASS_TO_PASS": {}},
        }}

    monkeypatch.setattr("swebench.harness.run_evaluation.run_instance", grade)
    args = argparse.Namespace(
        mode="predictions", network="default", retries=0, docker_timeout=5, timeout=5,
        workers=1, resume=False, pip_no_build_isolation=True,
    )
    rows = [{"instance_id": "mpl_task"}]
    predictions = {"mpl_task": {"model_name_or_path": "model", "model_patch": "patch"}}
    report = script.evaluate(args, rows, predictions)
    assert report["resolved"] == 1
    assert captured_kwargs[0]["environment"]["PIP_NO_BUILD_ISOLATION"] == "1"
    assert captured_kwargs[0]["environment"]["PIP_DISABLE_PIP_VERSION_CHECK"] == "1"
    assert captured_kwargs[1]["environment"] == {
        "PIP_NO_BUILD_ISOLATION": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "FOO": "bar",
    }
    assert captured_kwargs[2]["environment"] == [
        "PIP_NO_BUILD_ISOLATION=0",
        "FOO=bar",
        "PIP_DISABLE_PIP_VERSION_CHECK=1",
    ]


def test_batch_staggers_repositories_and_resumes_errors_without_duplicates(monkeypatch, tmp_path, capsys):
    script = load_script("run_agent_batch")
    dataset = tmp_path / "dataset.jsonl"
    dataset.write_text("".join(json.dumps({
        "instance_id": iid, "base_commit": "a" * 40, "image": "image", "problem_statement": iid, "repo": repo,
    }) + "\n" for iid, repo in (("first", "a/a"), ("second", "a/a"), ("third", "b/b"))))
    output = tmp_path / "run"
    argv = ["batch", "--dataset", str(dataset), "--output-dir", str(output),
            "--max-steps", "45", "--max-cost", "0.7", "--workers", "2"]
    monkeypatch.setenv("LLM_API_KEY", "test")
    monkeypatch.setenv("LLM_USD_TO_CNY", "8")
    submitted = []

    class RecordingExecutor(ThreadPoolExecutor):
        def submit(self, func, item):
            submitted.append(item.instance_id)
            return super().submit(func, item)

    monkeypatch.setattr(script, "ThreadPoolExecutor", RecordingExecutor)
    executed = []

    def run(instance, llm, cfg, output, *flags):
        assert cfg.max_steps == 45 and cfg.max_cost_usd == 0.7 and not cfg.sandbox.pipefail
        iid = instance.instance_id
        status = "error" if iid == "second" and iid not in executed else "finished"
        executed.append(iid)
        return Prediction(iid, cfg.llm.model, "diff"), {
            "instance_id": iid, "status": status, "steps": 1, "total_cost_usd": 0.125, "patch_chars": 4,
        }
    monkeypatch.setattr(script, "run_instance", run)
    monkeypatch.setattr("sys.argv", argv)
    assert script.main() == 1
    assert submitted == ["first", "third", "second"]
    assert capsys.readouterr().out.count("¥1.000000") == 3
    submitted.clear()
    monkeypatch.setattr("sys.argv", argv + ["--resume"])
    assert script.main() == 0
    assert submitted == ["second"]
    assert executed.count("first") == 1 and executed.count("second") == 2
    for name in ("results", "predictions"):
        rows = script.read_jsonl(output / f"{name}.jsonl")
        assert [r["instance_id"] for r in rows] == ["first", "second", "third"]


def test_atomic_write_sets_new_file_mode_and_preserves_existing_mode(tmp_path):
    path = tmp_path / "artifact.json"
    atomic_write(path, "new")
    assert S_IMODE(path.stat().st_mode) == 0o644
    path.chmod(0o600)
    atomic_write(path, "updated")
    assert S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text() == "updated"


def test_verification_evidence_is_invalidated_by_new_edits():
    runtime = Mock()
    runtime.file_exists.return_value = True
    runtime.git_diff.return_value = ""
    runtime.run_command.return_value = CommandResult("FAILED test_number.py", "", 1, 10)
    gate = VerificationGate(runtime, "")
    assert "no patch" in gate.finish_issue()
    assert gate.run_test("tests/test_number.py").exit_code == 1
    runtime.git_diff.return_value = "--- a/number.py\n+++ b/number.py\n-old\n+new\n"
    runtime.run_command.return_value = CommandResult("1 passed", "", 0, 10)
    assert "current source patch" in gate.finish_issue()
    gate.run_test("tests/test_number.py")
    assert not gate.finish_issue()
    runtime.git_diff.return_value += "+second change\n"
    assert "current source patch" in gate.finish_issue()


@pytest.mark.parametrize(("repo", "command", "output"), [
    ("", "pytest -q tests/test_number.py::test_fix 2>&1 | tail -5", "1 passed"),
    (
        "django/django",
        "cd tests && python runtests.py model_fields --parallel 1 2>&1 | tail -5",
        "Ran 4 tests in 0.01s\n\nOK",
    ),
    ("", "python -m unittest discover -s tests", "Ran 1 test in 0.01s\nOK"),
    (
        "sympy/sympy",
        "python -c \"import sympy; sympy.test('sympy/functions')\"", "tests finished: 1 passed",
    ),
])
def test_guardrail_accepts_run_command_without_baseline_reproduction(repo, command, output):
    runtime = Mock(file_exists=Mock(return_value=True))
    runtime.git_diff.return_value = "--- a/number.py\n+++ b/number.py\n-old\n+new\n"
    runtime.run_command.return_value = CommandResult(output, "", 0, 12)
    tools = build_default_tool_registry(runtime, enable_verification=True, repo=repo)

    obs = tools.execute("run_command", {"command": command})
    assert obs.metadata["test_result"] == "passed"
    assert obs.metadata["baseline_reproduction"] is False
    assert tools.execute("finish", {"summary": "Corrected the result"}).metadata["finished"]


def test_run_command_records_reproduction_and_requires_fresh_evidence_after_edit():
    runtime = Mock(file_exists=Mock(return_value=True))
    runtime.git_diff.return_value = ""
    runtime.run_command.return_value = CommandResult("FAILED tests/test_number.py::test_fix", "", 1, 12)
    tools = build_default_tool_registry(runtime, enable_verification=True)
    command = {"command": "pytest tests/test_number.py"}
    baseline = tools.execute("run_command", command)
    assert baseline.metadata["baseline_reproduction"]
    assert baseline.metadata["test_result"] == "failed"

    runtime.git_diff.return_value = "--- a/number.py\n+++ b/number.py\n-old\n+new\n"
    runtime.run_command.return_value = CommandResult("1 passed", "", 0, 12)
    tools.execute("run_command", command)
    runtime.read_file.return_value = "number = 1\n"
    assert tools.execute("edit_file", {"path": "number.py", "old_str": "1", "new_str": "2"}).status == "ok"
    assert "current source patch" in tools.execute("finish", {"summary": ""}).content


@pytest.mark.parametrize(("command", "output", "code"), [
    ("echo 'pytest 1 passed'", "pytest 1 passed", 0),
    ("pytest tests/test_number.py || true", "1 passed", 0),
    ("pytest tests/test_number.py", "1 passed, 1 failed", 0),
    ("pytest tests/test_number.py", "1 passed", 1),
    ("pytest tests/test_number.py", "no tests ran", 0),
    ("python -m unittest discover -s tests", "Ran 1 test in 0.01s\nOK (skipped=1)", 0),
])
def test_guardrail_ignores_unverified_shell_output(command, output, code):
    runtime = Mock(file_exists=Mock(return_value=True))
    runtime.git_diff.return_value = "--- a/number.py\n+++ b/number.py\n-old\n+new\n"
    runtime.run_command.return_value = CommandResult(output, "", code, 12)
    tools = build_default_tool_registry(runtime, enable_verification=True)
    tools.execute("run_command", {"command": command})
    assert "relevant test" in tools.execute("finish", {"summary": ""}).content


def test_guardrail_prompts_for_targeted_cleanup_and_requires_source():
    runtime = Mock(file_exists=Mock(return_value=True))
    gate = VerificationGate(runtime, "")
    runtime.git_diff.return_value = "--- /dev/null\n+++ b/tests/test_new.py\n"
    assert "non-test production code" in gate.finish_issue()
    runtime.git_diff.return_value += (
        "diff --git a/tests/test_number.py b/tests/test_number.py\n"
        "--- a/tests/test_number.py\n+++ b/tests/test_number.py\n"
        "diff --git a/repro.py b/repro.py\n--- /dev/null\n+++ b/repro.py\n"
        "diff --git a/changelog/123.bugfix.rst b/changelog/123.bugfix.rst\n"
        "--- /dev/null\n+++ b/changelog/123.bugfix.rst\n"
    )
    issue = gate.finish_issue()
    assert "git restore --staged --worktree -- tests/test_number.py" in issue
    assert "rm -f -- changelog/123.bugfix.rst repro.py" in issue
    assert "test_new.py" not in issue
    runtime.run_command.assert_not_called()


def test_late_budget_notice_tracks_current_worktree_after_rollback():
    runtime = Mock(file_exists=Mock(return_value=True))
    runtime.read_file.return_value = "number = 1\n"
    runtime.git_diff.return_value = ""
    runtime.run_command.return_value = CommandResult("", "", 0, 5)
    tool_calls = [
        ToolCallRequest("edit", "edit_file", {"path": "number.py", "old_str": "1", "new_str": "2"}),
        ToolCallRequest("undo", "rollback", {"label": "baseline"}),
    ]
    stream = EventStream()
    controller = AgentController(
        MockLLMClient([LLMResponse(tool_calls=tool_calls)]),
        runtime,
        build_default_tool_registry(runtime, enable_verification=True),
        stream,
        config=HarnessConfig(max_steps=6),
    )
    controller.run("Fix number")
    observations = [event.payload for event in stream.events if event.event_type is EventType.OBSERVATION]
    assert "working tree has no patch" in observations[-1]["content"]
    assert "smallest fix" in observations[-1]["content"]


@pytest.mark.parametrize("valid_summary", [True, False])
def test_context_compacts_completed_tool_turns_and_preserves_prefix(valid_summary):
    runtime = Mock()
    runtime.git_diff.return_value = "+++ b/code.py\n"
    runtime.run_command.return_value = CommandResult("x" * 1600, "", 0, 10)
    cfg = HarnessConfig(context=ContextConfig(auto_compact=True, compaction_trigger_tokens=150))
    summary = {key: "code.py:42 tracks the affected symbol" for key in COMPACTION_SECTIONS}
    if not valid_summary:
        summary.pop("working_tree_diff")
    llm = MockLLMClient(
        [
            LLMResponse(tool_calls=[ToolCallRequest(str(index), "run_command", {"command": f"check {index}"})])
            for index in range(7)
        ] + [
            LLMResponse(content=json.dumps(summary), usage=TokenUsage(prompt_tokens=100, completion_tokens=25)),
            LLMResponse(content="finished"),
        ],
    )
    controller = AgentController(llm, runtime, build_default_tool_registry(runtime), config=cfg)
    result = controller.run("fix problem")
    assert result.status == "finished" and result.steps == 8
    assert result.total_prompt_tokens == 100 and result.total_completion_tokens == 25
    summary_call, resumed = llm.calls[-2:]
    assert summary_call["tools"] is None and "+++ b/code.py" in summary_call["messages"][1]["content"]
    assert resumed["messages"][:2] == llm.calls[0]["messages"]
    offsets = [i for i, m in enumerate(resumed["messages"]) if m["role"] == "assistant"]
    suffix = resumed["messages"][offsets[-6]:]
    assert suffix[:-2] == llm.calls[6]["messages"][-10:]
    assert suffix[-1]["tool_call_id"] == "6"
    events = [e for e in controller.event_stream.events if e.event_type == EventType.COMPACTION]
    if valid_summary:
        assert len(events) == 1 and len(offsets) == 6
        assert "code.py:42" in resumed["messages"][2]["content"]
        assert events[0].payload["estimated_tokens_before"] > events[0].payload["estimated_tokens_after"]
        assert all(f"## {heading}" in events[0].payload["summary"] for heading in COMPACTION_SECTIONS.values())
    else:
        assert not events and len(offsets) == 7
        assert resumed["messages"][offsets[0] + 1]["tool_call_id"] == "0"
        assert any(e.payload.get("phase") == "compaction" for e in controller.event_stream.events)


def test_batch_does_not_expose_grading_inputs_to_verification(monkeypatch, tmp_path):
    script = load_script("run_agent_batch")
    dataset = tmp_path / "dataset.jsonl"
    dataset.write_text(json.dumps({
        "instance_id": "task", "base_commit": "a" * 40, "image": "image",
        "repo": "example/demo", "problem_statement": "Fix the result",
        "test_patch": "+++ b/tests/secret_test.py\n", "patch": "secret_solution",
        "FAIL_TO_PASS": "secret_failure", "PASS_TO_PASS": "secret_regression",
    }) + "\n", encoding="utf-8")
    runtime = Mock()
    runtime.git_diff.return_value = ""
    # Use the real controller and tool registry while replacing just the Docker context.
    monkeypatch.setattr(script, "DockerSandboxRuntime", lambda **kw: nullcontext(runtime))
    llm = MockLLMClient([LLMResponse(content="finished")])
    monkeypatch.setattr(script, "OpenAICompatibleClient", lambda config: llm)
    monkeypatch.setenv("LLM_API_KEY", "test")
    output = tmp_path / "run"
    monkeypatch.setattr("sys.argv", [
        "batch", "--dataset", str(dataset), "--output-dir", str(output), "--with-verification",
        "--max-steps", "2",
    ])
    assert script.main() == 0
    truth = (output / "trajectories" / "task.jsonl").read_text(encoding="utf-8")
    assert "secret_" not in json.dumps(llm.calls) + truth
    runtime.file_exists.assert_not_called()
    assert any(tool["function"]["name"] == "run_test" for tool in llm.calls[0]["tools"])


def test_verified_source_survives_cleanup_of_existing_test_and_temporary_files():
    source = "diff --git a/number.py b/number.py\n--- a/number.py\n+++ b/number.py\n@@ -1 +1 @@\n-1\n+2\n"
    test = (
        "diff --git a/tests/test_any.py b/tests/test_any.py\n"
        "--- a/tests/test_any.py\n+++ b/tests/test_any.py\n@@ -1 +1 @@\n-old\n+new\n"
    )
    temporary = "diff --git a/repro.py b/repro.py\nnew file mode 100644\n--- /dev/null\n+++ b/repro.py\n"
    runtime = Mock()
    runtime.git_diff.return_value = source + test + temporary
    runtime.run_command.return_value = CommandResult("1 passed", "", 0, 12)
    tools = build_default_tool_registry(runtime, enable_verification=True)
    assert tools.execute("run_command", {"command": "pytest tests/test_any.py"}).metadata["test_result"] == "passed"
    rejected = tools.execute("finish", {"summary": ""})
    assert "tests/test_any.py" in rejected.content and "repro.py" in rejected.content
    runtime.git_diff.return_value = source
    assert tools.execute("finish", {"summary": ""}).metadata["finished"]
    assert runtime.run_command.call_count == 1
    runtime.git_diff.return_value = source.replace("+2", "+3")
    assert "current source patch" in tools.execute("finish", {"summary": ""}).content


def test_ranked_map_follows_symbol_references(tmp_path):
    pytest.importorskip("tree_sitter")
    pytest.importorskip("tree_sitter_python")
    pytest.importorskip("networkx")
    pytest.importorskip("scipy")
    (tmp_path / "unrelated.py").write_text("def ignored(): pass\n")
    (tmp_path / "handler.py").write_text("def requested_flow():\n    return important_helper()\n")
    (tmp_path / "logic.py").write_text("def important_helper(): pass\n")
    result = RepoMapper(LocalWorkspaceRuntime(tmp_path)).build_ranked_map(query="requested_flow", max_tokens=32)
    assert "logic.py:" in result and "unrelated.py:" in result
    assert result.index("logic.py:") < result.index("unrelated.py:")
    assert "important_helper" in result
    assert len(result) <= 128

    runtime = LocalWorkspaceRuntime(tmp_path)
    assert not build_default_tool_registry(runtime).has("get_repo_map")
    tools = build_default_tool_registry(runtime, repo_map_query="requested_flow", repo_map_max_tokens=32)
    llm = MockLLMClient([
        LLMResponse(tool_calls=[
            ToolCallRequest("map", "get_repo_map", {"focus_files": ["./logic.py"], "query": "helper", "max_tokens": 999}),
        ]),
        LLMResponse(content="done"),
    ])
    assert AgentController(llm, runtime, tools).run("Trace requested_flow").status == "finished"
    assert [msg["role"] for msg in llm.calls[0]["messages"]] == ["system", "user"]
    assert "get_repo_map on demand" in llm.calls[0]["messages"][0]["content"]
    assert llm.calls[0]["messages"][1]["content"] == "Trace requested_flow"
    observation = llm.calls[1]["messages"][-1]["content"]
    assert observation.startswith("logic.py:") and len(observation) <= 128


def test_optional_loop_recovery_allows_a_different_action():
    runtime = Mock()
    runtime.run_command.return_value = CommandResult("ok", "", 0, 1)
    runtime.git_diff.return_value = ""
    llm = MockLLMClient([
        LLMResponse(tool_calls=[ToolCallRequest(str(i), "run_command", {"command": command})])
        for i, command in enumerate(["same", "same", "same", "different"])
    ] + [LLMResponse(content="done")])
    controller = AgentController(
        llm, runtime, build_default_tool_registry(runtime),
        config=HarnessConfig(recover_tool_loops=True),
    )
    assert controller.run("fix it").status == "finished"
    assert runtime.run_command.call_count == 3
    assert any("This call was skipped" in e.payload.get("content", "")
               for e in controller.event_stream.events if e.event_type == EventType.ERROR)


def test_compaction_cooldown_prevents_consecutive_thrashing():
    runtime = Mock()
    runtime.git_diff.return_value = "+++ b/code.py\n"
    # Large observations so even the 6 retained turns stay above the trigger threshold.
    runtime.run_command.return_value = CommandResult("y" * 2400, "", 0, 10)
    cfg = HarnessConfig(
        max_steps=14,
        context=ContextConfig(auto_compact=True, compaction_trigger_tokens=150),
    )
    summary = {key: "code.py:10 tracks key symbol" for key in COMPACTION_SECTIONS}
    responses = [
        LLMResponse(tool_calls=[ToolCallRequest(str(i), "run_command", {"command": f"step {i}"})])
        for i in range(7)
    ] + [
        # Step 8 triggers first compaction; Steps 8..12 must respect the 6-turn cooldown.
        LLMResponse(content=json.dumps(summary), usage=TokenUsage(prompt_tokens=80, completion_tokens=20)),
    ] + [
        LLMResponse(tool_calls=[ToolCallRequest(str(i), "run_command", {"command": f"step {i}"})])
        for i in range(7, 12)
    ] + [
        LLMResponse(content="done"),
    ]
    controller = AgentController(
        MockLLMClient(responses), runtime, build_default_tool_registry(runtime), config=cfg,
    )
    result = controller.run("fix problem")
    assert result.status == "finished"
    compactions = [e for e in controller.event_stream.events if e.event_type == EventType.COMPACTION]
    assert len(compactions) == 1


def test_compaction_rejects_negligible_savings():
    from harness.context.manager import ContextManager

    ctx = ContextManager(config=ContextConfig(auto_compact=True, compaction_trigger_tokens=100))
    ctx.add_user_message("fix problem")
    for idx in range(7):
        ctx.add_assistant_response(LLMResponse(tool_calls=[ToolCallRequest(str(idx), "run_command", {"command": f"c{idx}"})]))
        ctx.add_observation(Observation("run_command", "ok", "z" * 400, call_id=str(idx)))
    bloated_summary = {key: "w" * 350 for key in COMPACTION_SECTIONS}
    with pytest.raises(ValueError, match="meaningfully shorten"):
        ctx.compact(json.dumps(bloated_summary))


def test_sdk_exec_reads_prefetched_frames_before_touching_raw_socket():
    import io
    import struct
    import time

    from harness.runtime.docker_exec import exec_output

    def frame(channel, data):
        return struct.pack(">BxxxI", channel, len(data)) + data

    buffered = io.BytesIO(frame(1, b"head") + frame(2, b"error"))
    stream = Mock()
    stream._response.raw._fp.fp = buffered
    stream._sock.recv.side_effect = AssertionError("raw socket lost prefetched bytes")
    client = Mock()
    client.exec_start.return_value = stream
    client.exec_inspect.return_value = {"ExitCode": 7}

    assert exec_output(client, "id", 1, time.monotonic() + 10) == ("head", "error", 7)
    stream.close.assert_called_once()
    stream._response.close.assert_called_once()


def test_interleave_by_repo_staggers_same_repo_tasks():
    from harness.eval.runner import interleave_by_repo

    rows = [
        {"instance_id": "django__django-1", "repo": "django/django"},
        {"instance_id": "django__django-2", "repo": "django/django"},
        {"instance_id": "matplotlib__matplotlib-1", "repo": "matplotlib/matplotlib"},
        {"instance_id": "matplotlib__matplotlib-2", "repo": "matplotlib/matplotlib"},
        {"instance_id": "matplotlib__matplotlib-3", "repo": "matplotlib/matplotlib"},
        {"instance_id": "psf__requests-1", "repo": "psf/requests"},
    ]
    scheduled = interleave_by_repo(rows, repo_key=lambda row: row["repo"])
    assert [row["instance_id"] for row in scheduled] == [
        "matplotlib__matplotlib-1",
        "django__django-1",
        "psf__requests-1",
        "matplotlib__matplotlib-2",
        "django__django-2",
        "matplotlib__matplotlib-3",
    ]


def test_evaluation_interleaves_execution_while_preserving_output_order(monkeypatch, tmp_path):
    docker = pytest.importorskip("docker")
    pytest.importorskip("swebench")

    script = load_script("run_swebench_eval")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:12345")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    client = Mock()
    monkeypatch.setattr(docker, "from_env", Mock(return_value=client))
    monkeypatch.setattr(
        "swebench.harness.utils.make_test_spec",
        lambda row: SimpleNamespace(instance_id=row["instance_id"], image="image"),
    )
    executed = []

    def grade(spec, *args, **kwargs):
        executed.append(spec.instance_id)
        return spec.instance_id, {spec.instance_id: {
            "resolved": True, "tests_status": {"FAIL_TO_PASS": {}, "PASS_TO_PASS": {}},
        }}

    monkeypatch.setattr("swebench.harness.run_evaluation.run_instance", grade)
    rows = [
        {"instance_id": "matplotlib__matplotlib-1", "repo": "matplotlib/matplotlib"},
        {"instance_id": "matplotlib__matplotlib-2", "repo": "matplotlib/matplotlib"},
        {"instance_id": "django__django-1", "repo": "django/django"},
        {"instance_id": "django__django-2", "repo": "django/django"},
    ]
    predictions = {row["instance_id"]: {"model_name_or_path": "model", "model_patch": "diff"} for row in rows}
    args = argparse.Namespace(
        mode="predictions", network="default", retries=0, docker_timeout=5, timeout=5,
        workers=1, resume=False, pip_no_build_isolation=True,
    )
    report = script.evaluate(args, rows, predictions)
    assert executed == [
        "matplotlib__matplotlib-1",
        "django__django-1",
        "matplotlib__matplotlib-2",
        "django__django-2",
    ]
    assert [inst["instance_id"] for inst in report["instances"]] == [row["instance_id"] for row in rows]
