"""Offline tests for Day 6 scheduling and reporting."""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import shlex
import subprocess
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def day6(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    module = importlib.import_module("scripts.run_week4_day6")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    offline = Mock(wraps=subprocess)
    offline.run.side_effect = AssertionError("Unexpected external command")
    offline.Popen.side_effect = AssertionError("Unexpected external command")
    for name in ("PIPE", "STDOUT", "DEVNULL", "SubprocessError"):
        setattr(offline, name, getattr(subprocess, name))
    monkeypatch.setattr(module, "subprocess", offline)
    return module


def put_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def put_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


@pytest.fixture
def benchmark(day6, tmp_path):
    ids = (*day6.HARD5_IDS, *(f"example__project-{i}" for i in range(45)))
    ds = tmp_path / "dataset.jsonl"
    old = tmp_path / "prior.jsonl"
    checksum = tmp_path / "frozen.sha256"
    out = tmp_path / "day 6"
    v03, v04 = tmp_path / "v03", tmp_path / "v04"
    put_jsonl(ds, ({"instance_id": iid} for iid in ids))
    put_jsonl(old, ({"instance_id": iid} for iid in (*ids[:26], *(f"other__repo-{i}" for i in range(4)))))
    checksum.write_text(f"{hashlib.sha256(ds.read_bytes()).hexdigest()}  {ds.name}\n")
    argv = [
        "--dataset", str(ds), "--sha256-file", str(checksum), "--output-root", str(out),
        "--old-dataset", str(old), "--deepseek-v03", str(v03), "--deepseek-v04", str(v04),
    ]
    return SimpleNamespace(ids=ids, ds=ds, old=old, checksum=checksum, out=out,
                           v03=v03, v04=v04, argv=argv)


def write_agent(run, ids, *, statuses=None):
    statuses = statuses or {}
    put_json(run / "agent/inputs.json", {"fingerprint": "generation"})
    put_jsonl(run / "agent/results.jsonl", (
        {
            "instance_id": iid, "status": statuses.get(iid, "finished"), "steps": 4 + index % 2,
            "patch_chars": 0 if index == 0 else 12,
            "total_prompt_tokens": 1000, "total_cached_tokens": 800,
            "total_completion_tokens": 50, "total_cost_usd": 99,
        }
        for index, iid in enumerate(ids)
    ))
    put_jsonl(run / "agent/predictions.jsonl", ({"instance_id": iid} for iid in ids))


def write_score(run, ids, passed=(), *, statuses=None):
    statuses = statuses or {}
    put_json(run / "score/inputs.json", {"fingerprint": "scoring"})
    put_json(run / "score/summary.json", {"total": len(ids), "instances": [
        {
            "instance_id": iid,
            "resolved": iid in passed,
            "status": statuses.get(iid, "resolved" if iid in passed else "unresolved"),
        }
        for iid in ids
    ]})


def test_hard5_copies_original_lines_and_only_accesses_ids(day6, monkeypatch, tmp_path):
    class IdOnly:
        def __init__(self, iid):
            self.iid = iid

        def __getitem__(self, key):
            assert key == "instance_id"
            return self.iid

    loads = lambda line: IdOnly(json.loads(line)["instance_id"])
    monkeypatch.setattr(day6, "json", SimpleNamespace(loads=loads))
    true_ids = (
        "django__django-13212", "matplotlib__matplotlib-26466", "sympy__sympy-14248",
        "pytest-dev__pytest-7324", "sphinx-doc__sphinx-9229",
    )
    assert day6.HARD5_IDS == true_ids
    assert day6.FIX022_IDS == true_ids[:3]
    rows = {
        iid: f'  {{ "instance_id" : "{iid}", "fixture_note": "中" }}\r\n'
        for iid in true_ids
    }
    expected = "".join(rows[iid] for iid in reversed(true_ids)).removesuffix("\r\n")
    other = '{"instance_id":"other__project-1"}\n'
    path = tmp_path / "dataset.jsonl"
    path.write_bytes((other + expected).encode())
    assert day6.dataset_ids(path) == {*true_ids, "other__project-1"}
    assert day6.hard5_content(path).encode() == expected.encode()

    # Five matching lines are insufficient if an ID repeats and another is absent.
    path.write_bytes("".join([*list(rows.values())[:4], rows[true_ids[0]]]).encode())
    with pytest.raises(ValueError, match="exactly one row"):
        day6.hard5_content(path)


def test_sha256_mismatch_stops_before_output_and_external_commands(day6, benchmark, capsys):
    benchmark.ds.write_bytes(benchmark.ds.read_bytes() + b"\n")
    assert day6.main(["--stage", "glm50", *benchmark.argv]) == 1
    assert "SHA-256 mismatch" in capsys.readouterr().err
    assert not benchmark.out.exists()
    day6.subprocess.run.assert_not_called()
    day6.subprocess.Popen.assert_not_called()

    benchmark.checksum.write_text("invalid digest")
    assert day6.main(["--stage", "glm50", *benchmark.argv]) == 1
    assert "Invalid SHA-256" in capsys.readouterr().err


def test_model_environment_overrides_dotenv_and_process_prices(day6, tmp_path, monkeypatch):
    for key in ("INPUT", "CACHED_INPUT", "OUTPUT"):
        monkeypatch.setenv(f"LLM_{key}_COST_PER_1M_USD", "999")
    monkeypatch.setenv("DOCKER_CONTEXT", "wrong-context")
    monkeypatch.setenv("KEPT_VARIABLE", "ambient")
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        '# settings\nexport LLM_API_KEY="synthetic value #1"\nLLM_MODEL=other\n'
        'LLM_OUTPUT_COST_PER_1M_USD=123\nDOCKER_CONTEXT=other\n'
        'LLM_INPUT_COST_PER_1M_CNY=5\nBASE_URL=https://example.invalid # comment\n',
    )
    glm = day6.GROUPS[2]
    base = day6.load_environment(dotenv)
    env = {**base, **day6.model_environment(glm)}
    assert not any(f"LLM_{key}_COST_PER_1M_USD" in env for key in ("INPUT", "CACHED_INPUT", "OUTPUT"))
    assert env["LLM_API_KEY"] == "synthetic value #1"
    assert env["BASE_URL"] == "https://example.invalid"
    assert env["KEPT_VARIABLE"] == "ambient"
    assert {key: env[key] for key in day6.model_environment(glm)} == {
        "DOCKER_CONTEXT": "win-docker", "PYTHONUNBUFFERED": "1",
        "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
        "LLM_MODEL": "glm-5.3-flash", "LLM_TEMPERATURE": "0", "LLM_MAX_TOKENS": "16384",
        "LLM_TIMEOUT_SECONDS": "240", "HARNESS_KEEP_RECENT_OBSERVATIONS": "0",
        "HARNESS_MASK_THRESHOLD_CHARS": "600", "LLM_INPUT_COST_PER_1M_CNY": "2",
        "LLM_CACHED_INPUT_COST_PER_1M_CNY": "0.2", "LLM_OUTPUT_COST_PER_1M_CNY": "2",
    }
    assert day6.load_environment(tmp_path / "missing")["DOCKER_CONTEXT"] == "win-docker"


def test_dry_run_prints_full_plan_without_writes_or_credentials(day6, benchmark, monkeypatch, capsys):
    monkeypatch.setenv("LLM_API_KEY", "synthetic-secret-value")
    monkeypatch.setattr(day6, "output_lock", Mock(side_effect=AssertionError("Locked")))
    assert day6.main(["--stage", "all", "--dry-run", *benchmark.argv]) == 0
    output = capsys.readouterr().out
    assert "synthetic-secret-value" not in output
    assert "LLM_API_KEY" not in output
    assert output.count("LLM_TIMEOUT_SECONDS=300") == 3
    assert output.count("LLM_TIMEOUT_SECONDS=240") == 1
    lines = output.splitlines()
    assert shlex.split(lines[0]) == day6.DOCKER_CHECK
    commands = [shlex.split(line) for line in lines if line.startswith("  .venv/")]
    assert len(commands) == 8
    group_names = (
        "hard5-qwen3.8-reasoner", "hard5-smart-reasoning",
        "v03-glm-5.3-flash-50", "v03-qwen3.8-reasoner-50",
    )
    for index, (name, generate, score) in enumerate(zip(
        group_names, commands[::2], commands[1::2], strict=True,
    )):
        run = benchmark.out / name
        hard = index < 2
        ds = benchmark.out / "hard5.jsonl" if hard else benchmark.ds
        assert generate == [
            ".venv/bin/python", "scripts/run_agent_batch.py", "--dataset", str(ds),
            "--workers", "3" if hard else "4", "--max-steps", "40", "--max-cost", "0.50",
            "--thinking", "enabled", "--pipefail", "--with-loop-recovery", "--with-repomap-tool",
            "--with-compaction", "--compaction-tokens", "65000", "--output-dir", str(run / "agent"),
        ]
        assert score == [
            ".venv/bin/python", "scripts/run_swebench_eval.py", "--dataset", str(ds),
            "--mode", "predictions", "--predictions", str(run / "agent/predictions.jsonl"),
            "--workers", "3" if hard else "6", "--timeout", "600", "--docker-timeout", "30",
            "--network", "none", "--output-dir", str(run / "score"),
        ]
    assert "report.json" in output and "report.md" in output
    assert day6.main(["--stage", "report", "--dry-run", *benchmark.argv]) == 0
    assert "docker" not in capsys.readouterr().out
    assert not benchmark.out.exists()
    day6.subprocess.run.assert_not_called()
    day6.subprocess.Popen.assert_not_called()


def test_overridden_workers_and_resume_plan(day6, benchmark, capsys):
    run = benchmark.out / day6.GROUPS[0].name
    write_agent(run, day6.HARD5_IDS)
    put_json(run / "score/inputs.json", {"fingerprint": "partial"})
    assert day6.main([
        "--stage", "hard5", "--dry-run", "--resume", "--gen-workers", "2", "--score-workers", "1",
        *benchmark.argv,
    ]) == 0
    first, second = capsys.readouterr().out.split("hard5-smart-reasoning", 1)
    assert "generation already complete" in first
    assert "--workers 1" in first
    assert first.strip().endswith("--resume")
    commands = [shlex.split(line) for line in second.splitlines() if line.startswith("  .venv/")]
    assert [cmd[cmd.index("--workers") + 1] for cmd in commands] == ["2", "1"]
    assert [cmd[-1] == "--resume" for cmd in commands] == [True, False]
    assert not (benchmark.out / ".day6.lock").exists()


def test_dry_run_redacts_all_keys_from_rendered_paths(day6, benchmark, monkeypatch, capsys):
    primary = "TEST-DRY-RUN-PRIMARY"
    second = "TEST-DRY'RUN-SECOND"
    third = "TEST-DRY-RUN-THIRD"
    (day6.ROOT / ".env").write_text(f"LLM_API_KEY={primary}\n")
    monkeypatch.setenv("LLM_API_KEYS", f"{second};{third}")
    output = benchmark.out / f"{primary}-{second}-{third}"
    assert day6.main(["--stage", "all", "--dry-run", *benchmark.argv, "--output-root", str(output)]) == 0
    captured = capsys.readouterr()
    assert all(key not in captured.out + captured.err for key in (primary, second, third))
    assert "TEST-DRY" not in captured.out
    assert "[redacted]-[redacted]-[redacted]" in captured.out
    assert not output.exists()
    day6.subprocess.run.assert_not_called()
    day6.subprocess.Popen.assert_not_called()


class FakeProcess:
    def __init__(self, output, code):
        self.stdout = io.StringIO(output)
        self.code = code

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.stdout.close()

    def wait(self):
        return self.code


def mock_children(day6, *, outcomes=None, checkpoint=True):
    failures = {} if outcomes is None else {key: iter(codes) for key, codes in outcomes.items()}
    calls = []
    day6.subprocess.run.side_effect = lambda command, **_: calls.append(("docker", command, False))

    def launch(command, *, env, **_):
        assert calls[0][0] == "docker"
        output = Path(command[command.index("--output-dir") + 1])
        ds = Path(command[command.index("--dataset") + 1])
        ids = tuple(json.loads(line)["instance_id"] for line in ds.read_text().splitlines())
        name = output.name
        resume = "--resume" in command
        calls.append((name, output, resume))
        if name == "score" and resume:
            assert (output / "inputs.json").is_file()
        if not resume:
            assert not output.exists()
        code = next(failures.get(name, iter(())), 0)
        if code == 0:
            if name == "agent":
                write_agent(output.parent, ids)
            else:
                write_score(output.parent, ids)
        elif checkpoint:
            put_json(output / "inputs.json", {"fingerprint": "checkpoint"})
        return FakeProcess(
            f"example diagnostic {env.get('LLM_API_KEY', '')} {env.get('LLM_API_KEYS', '')}\n", code,
        )

    day6.subprocess.Popen.side_effect = launch
    return calls


def test_generation_and_scoring_retry_once_with_redacted_logs(day6, benchmark, monkeypatch):
    primary = "TEST-CREDENTIAL-REDACT-ME"
    second = f"{primary}-SECOND"
    third = "TEST-ADDITIONAL-CREDENTIAL"
    monkeypatch.setenv("LLM_API_KEY", primary)
    monkeypatch.setenv("LLM_API_KEYS", f"{second};{primary}, {third}")
    output = benchmark.out / f"{primary}-{second}-{third}"
    calls = mock_children(day6, outcomes={"agent": [4, 0], "score": [3, 0]})
    assert day6.main(["--stage", "glm50", *benchmark.argv, "--output-root", str(output)]) == 0
    root = output / day6.GROUPS[2].name
    assert calls == [
        ("docker", day6.DOCKER_CHECK, False),
        ("agent", root / "agent", False), ("agent", root / "agent", True),
        ("score", root / "score", False), ("score", root / "score", True),
    ]
    assert day6.subprocess.run.call_args.kwargs["check"] is True
    assert day6.subprocess.Popen.call_args.kwargs["env"]["LLM_TIMEOUT_SECONDS"] == "240"
    for name in ("generation.log", "scoring.log"):
        log = (root / name).read_text()
        assert log.count("[redacted]") == 8
        assert all(key not in log for key in (primary, second, third))
        assert "-SECOND" not in log
    run_log = (root / "run.log").read_text()
    assert run_log.count("retry with --resume") == 2
    assert "[redacted]-[redacted]-[redacted]" in run_log
    assert all(key not in run_log for key in (primary, second, third))
    meta = json.loads((root / "meta.json").read_text())
    assert meta["status"] == "completed"
    assert meta["model"] == "glm-5.3-flash"
    assert meta["wall_clock_seconds"] >= 0
    assert meta["steps"] == {"generation": "completed", "scoring": "completed"}


@pytest.mark.parametrize(("checkpoint", "calls_expected"), [(False, 1), (True, 2)])
def test_failed_generation_stops_after_allowed_attempts(
    day6, benchmark, checkpoint, calls_expected, capsys,
):
    calls = mock_children(day6, outcomes={"agent": [2, 7]}, checkpoint=checkpoint)
    assert day6.main(["--stage", "qwen50", *benchmark.argv]) == 1
    assert Counter(kind for kind, _, _ in calls) == {"docker": 1, "agent": calls_expected}
    root = benchmark.out / day6.GROUPS[3].name
    meta = json.loads((root / "meta.json").read_text())
    assert meta["status"] == "failed"
    assert meta["steps"] == {"generation": "failed", "scoring": "pending"}
    assert f"generation exited with status {7 if checkpoint else 2}" in capsys.readouterr().err


def test_completed_skip_partial_resume_and_force_archive(day6, benchmark):
    group = day6.GROUPS[2]
    root = benchmark.out / group.name
    write_agent(root, benchmark.ids, statuses={benchmark.ids[2]: "budget_exceeded"})
    write_score(root, benchmark.ids, benchmark.ids[:1])
    put_json(root / "meta.json", {"wall_clock_seconds": 12})
    assert day6.main(["--stage", "glm50", *benchmark.argv]) == 0
    day6.subprocess.run.assert_not_called()
    day6.subprocess.Popen.assert_not_called()
    meta = json.loads((root / "meta.json").read_text())
    assert meta["steps"] == {"generation": "skipped", "scoring": "skipped"}
    assert meta["wall_clock_seconds"] == 12

    write_score(root, benchmark.ids, statuses={benchmark.ids[0]: "evaluation_error"})
    calls = mock_children(day6)
    assert day6.main(["--stage", "glm50", *benchmark.argv]) == 0
    assert calls[1:] == [("score", root / "score", True)]

    calls.clear()
    assert day6.main(["--stage", "glm50", "--force", "--resume", *benchmark.argv]) == 0
    assert calls[1:] == [("agent", root / "agent", False), ("score", root / "score", False)]
    [archive] = root.glob("previous-*")
    assert (archive / "agent/inputs.json").is_file()
    assert (archive / "score/summary.json").is_file()


def test_incomplete_generation_invalidates_previous_scores(day6, benchmark):
    root = benchmark.out / day6.GROUPS[3].name
    write_agent(root, benchmark.ids, statuses={benchmark.ids[0]: "error"})
    write_score(root, benchmark.ids)
    calls = mock_children(day6)
    assert day6.main(["--stage", "qwen50", *benchmark.argv]) == 0
    assert calls[1:] == [("agent", root / "agent", True), ("score", root / "score", False)]
    [archive] = root.glob("previous-*")
    assert (archive / "score/summary.json").is_file()
    assert not (archive / "agent").exists()


def test_dataset_is_verified_again_before_scoring(day6, benchmark, capsys):
    calls = mock_children(day6)
    launch = day6.subprocess.Popen.side_effect

    def change_dataset(command, **kwargs):
        process = launch(command, **kwargs)
        with benchmark.ds.open("ab") as dataset:
            dataset.write(b"\n")
        return process

    day6.subprocess.Popen.side_effect = change_dataset
    assert day6.main(["--stage", "glm50", *benchmark.argv]) == 1
    assert [kind for kind, _, _ in calls] == ["docker", "agent"]
    assert "SHA-256 mismatch" in capsys.readouterr().err


def test_successful_exit_without_artifacts_cannot_mark_group_complete(day6, benchmark, capsys):
    day6.subprocess.run.side_effect = None
    day6.subprocess.run.return_value = None
    day6.subprocess.Popen.side_effect = lambda *_, **__: FakeProcess("", 0)
    assert day6.main(["--stage", "glm50", *benchmark.argv]) == 1
    day6.subprocess.Popen.assert_called_once()
    root = benchmark.out / day6.GROUPS[2].name
    assert json.loads((root / "meta.json").read_text())["status"] == "failed"
    assert "incomplete artifacts" in capsys.readouterr().err


def test_lock_and_failed_docker_prevent_group_launch(day6, benchmark, capsys):
    with day6.output_lock(benchmark.out):
        assert day6.main(["--stage", "glm50", *benchmark.argv]) == 1
    assert "already running" in capsys.readouterr().err
    day6.subprocess.run.assert_not_called()

    day6.subprocess.run.side_effect = subprocess.CalledProcessError(1, day6.DOCKER_CHECK)
    assert day6.main(["--stage", "hard5", *benchmark.argv]) == 1
    assert "win-docker" in capsys.readouterr().err
    assert sorted(path.name for path in benchmark.out.iterdir()) == [".day6.lock"]
    day6.subprocess.Popen.assert_not_called()


def test_all_executes_four_groups_and_publishes_report(day6, benchmark):
    calls = mock_children(day6)
    assert day6.main(["--stage", "all", *benchmark.argv]) == 0
    assert calls[0][0] == "docker"
    assert [(kind, path.parent.name, resume) for kind, path, resume in calls[1:]] == [
        (kind, group.name, False) for group in day6.GROUPS for kind in ("agent", "score")
    ]
    assert (benchmark.out / "hard5.jsonl").read_bytes() == b"".join(
        benchmark.ds.read_bytes().splitlines(keepends=True)[:5]
    )
    report = json.loads((benchmark.out / "report.json").read_text())
    assert report["groups"][day6.BASELINE]["status"] == "pending"
    assert all(report["groups"][group.name]["status"] == "completed" for group in day6.GROUPS)
    assert (benchmark.out / "report.md").is_file()


def test_report_metrics_oracle_deltas_and_matrices(day6, benchmark, capsys):
    baseline, control, hard_qwen, hard_smart, glm, qwen = (
        day6.BASELINE, day6.CONTROL, *(group.name for group in day6.GROUPS),
    )
    ids = benchmark.ids
    examples = (
        (benchmark.v03, ids, {ids[0], ids[7], ids[26]}, {ids[1]: "loop_detected"}),
        (benchmark.v04, ids, {ids[3], ids[12]}, {}),
        (benchmark.out / hard_qwen, ids[:5], {ids[1], ids[4]}, {ids[0]: "max_steps"}),
        (benchmark.out / hard_smart, ids[:5], {ids[0], ids[2]}, {}),
        (benchmark.out / glm, ids, {ids[1], ids[7]}, {}),
        (benchmark.out / qwen, ids, {ids[2], ids[26]}, {}),
    )
    for run, scope, passed, statuses in examples:
        write_agent(run, scope, statuses=statuses)
        write_score(run, scope, passed)
    (benchmark.v03 / "run.log").write_text(
        "[2026-12-01 11:00:00 CST] GENERATING V0.3\n"
        "[2026-12-01 11:02:00 CST] COMPLETED V0.3\n"
    )
    put_json(benchmark.out / hard_qwen / "meta.json", {"wall_clock_seconds": 99})
    assert day6.main(["--stage", "report", *benchmark.argv]) == 0
    result = json.loads((benchmark.out / "report.json").read_text())
    markdown = (benchmark.out / "report.md").read_text()
    groups = result["groups"]
    assert result["dataset_split"] == {"old": 26, "new": 24}
    assert list(groups) == [baseline, control, hard_qwen, hard_smart, glm, qwen]
    assert groups[baseline]["overall"] == {
        "total": 50, "graded": 50, "resolved": 3, "pass_at_1": 3 / 50,
    }
    assert groups[baseline]["old"]["pass_at_1"] == 2 / 26
    assert groups[baseline]["new"]["pass_at_1"] == 1 / 24
    assert groups[baseline]["repositories"]["example__project"]["pass_at_1"] == 2 / 45
    assert groups[baseline]["repositories"]["django__django"]["pass_at_1"] == 1
    assert groups[baseline]["wall_clock_seconds"] == 120
    assert groups[baseline]["agent_status_counts"] == {
        "finished": 49, "max_steps": 0, "loop_detected": 1, "budget_exceeded": 0, "error": 0,
    }
    summary = groups[hard_qwen]
    assert summary["tokens"] == {
        "prompt": 5000, "cached_input": 4000, "uncached_input": 1000,
        "completion": 250, "total": 5250,
    }
    assert summary["cache_hit_rate"] == 0.8
    assert summary["cost_cny"] == pytest.approx(0.0033)
    assert summary["cost_per_pass_cny"] == pytest.approx(0.00165)
    assert summary["average_steps"] == 4.4
    assert summary["empty_patches"] == 1
    assert summary["wall_clock_seconds"] == 99
    assert summary["vs_deepseek_v03"] == {"compared": 5, "+": sorted([ids[1], ids[4]]), "-": [ids[0]]}
    assert groups[glm]["vs_deepseek_v03"] == {"compared": 50, "+": [ids[1]], "-": sorted([ids[0], ids[26]])}
    oracle = result["v03_oracle"]
    assert oracle["status"] == "completed"
    assert oracle["members"] == [baseline, glm, qwen]
    assert oracle["passed_ids"] == sorted(ids[:3] + (ids[7], ids[26]))
    assert oracle["pass_at_1"] == 0.1
    assert list(result["fix022_matrix"]) == list(ids[:3])
    assert list(result["hard5_matrix"]) == list(ids[:5])
    assert result["fix022_matrix"][ids[0]][hard_qwen] == {
        "status": "fail", "agent_status": "max_steps", "score_status": "unresolved",
    }
    assert result["hard5_matrix"][ids[4]][hard_qwen]["status"] == "pass"
    for phrase in ("26 old and 24 new", "FIX-022", "Hard5", "5/50 (10.0%)", "example__project"):
        assert phrase in markdown
    assert "V0.3 Oracle completed: 5/50" in capsys.readouterr().out


@pytest.mark.parametrize("bad_status", ["evaluation_error", "timeout", "missing_prediction"])
def test_pending_report_uses_only_comparable_scores(day6, benchmark, bad_status):
    ids = benchmark.ids
    glm = day6.GROUPS[2].name
    hard_qwen = day6.GROUPS[0].name
    write_agent(benchmark.v03, ids)
    write_score(benchmark.v03, ids, {ids[0], ids[3]})
    write_agent(benchmark.out / glm, ids, statuses={ids[0]: "error"})
    write_score(benchmark.out / glm, ids, {ids[1]}, statuses={ids[0]: bad_status})
    write_agent(benchmark.out / hard_qwen, ids[:4])
    write_score(benchmark.out / hard_qwen, ids[:4])

    assert day6.main(["--stage", "report", *benchmark.argv]) == 0
    result = json.loads((benchmark.out / "report.json").read_text())
    groups = result["groups"]
    assert groups[day6.CONTROL]["status"] == "pending"
    assert groups[glm]["status"] == groups[hard_qwen]["status"] == "pending"
    assert groups[glm]["overall"] == {"total": 50, "graded": 49, "resolved": 1, "pass_at_1": None}
    assert groups[glm]["agent_status_counts"]["error"] == 1
    assert groups[glm]["cost_per_pass_cny"] is None
    assert groups[glm]["vs_deepseek_v03"] == {"compared": 49, "+": [ids[1]], "-": [ids[3]]}
    assert groups[day6.CONTROL]["cache_hit_rate"] is None
    assert result["hard5_matrix"][ids[0]][glm]["status"] == "pending"
    assert result["hard5_matrix"][ids[4]][hard_qwen]["status"] == "pending"
    assert result["v03_oracle"]["status"] == "pending"
    assert result["v03_oracle"]["pass_at_1"] is None
    assert result["v03_oracle"]["passed_ids"] == sorted([ids[0], ids[1], ids[3]])
    day6.subprocess.run.assert_not_called()
    day6.subprocess.Popen.assert_not_called()
