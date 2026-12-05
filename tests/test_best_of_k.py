"""Exercise the staged Best-of-K entry point with a controlled verifier."""

import json
import runpy
import shlex
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from harness.eval.artifacts import write_json
from harness.eval.runner import read_jsonl
from harness.runtime.base import CommandResult


@pytest.mark.parametrize("options", [
    [],
    ["--memory-budget", "8g", "--cpu-budget", "3.5", "--max-per-repo", "0", "--gc-orphans", "--tunnel-recover"],
    ["--max-per-repo", "2"],
])
def test_batch_runtime_options_are_forwarded_only_when_supplied(monkeypatch, tmp_path, options):
    dataset = tmp_path / "tasks.jsonl"
    dataset.write_text(json.dumps({"instance_id": "a", "problem_statement": "Task"}) + "\n")
    reproducers = tmp_path / "reproducers.json"
    write_json(reproducers, {})
    root = tmp_path / "run"
    commands = []

    def stage(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 130)

    monkeypatch.setattr(subprocess, "run", stage)
    monkeypatch.setattr(sys, "argv", [
        "run_best_of_k.py", "--dataset", str(dataset), "--reproducers", str(reproducers),
        "--output-dir", str(root), *options,
    ])
    assert runpy.run_path("scripts/run_best_of_k.py")["main"]() == 130
    assert commands == [[
        sys.executable, str(Path("scripts/run_agent_batch.py").resolve()),
        "--dataset", str(dataset), "--output-dir", str(root / "fullprefix-1"),
        "--workers", "4", "--max-steps", "40", "--thinking", "enabled",
        "--pipefail", "--with-loop-recovery", *options,
    ]]


@pytest.mark.parametrize("archived, preflight_first", [(False, False), (True, False), (True, True)])
def test_early_exit_locks_only_double_gate_candidates(monkeypatch, tmp_path, archived, preflight_first):
    dataset = tmp_path / "tasks.jsonl"
    dataset.write_text("".join(
        json.dumps({"instance_id": iid, "problem_statement": iid}) + "\n" for iid in ("a", "b")
    ))
    reproductions = tmp_path / "reproductions.json"
    write_json(reproductions, {})
    root = tmp_path / "run"
    samples = []
    selections = []
    archive_args = []
    if archived:
        archive_args = ["--archived-pools"]
        for index in range(3):
            pool = tmp_path / f"archive-{index}"
            pool.mkdir()
            for filename, fields in (
                ("predictions.jsonl", {"model_patch": ""}),
                ("results.jsonl", {"status": "finished", "total_cost_usd": .1, "seconds": 1}),
            ):
                (pool / filename).write_text("".join(
                    json.dumps({"instance_id": iid, **fields}) + "\n" for iid in ("a", "b")
                ))
            archive_args.append(str(pool))
    expected_order = [2, 1, 0] if preflight_first else [0, 1, 2]

    def stage(command, **kwargs):
        def option(flag):
            return Path(command[command.index(flag) + 1])

        tasks = read_jsonl(option("--dataset"))
        ids = [task["instance_id"] for task in tasks]
        out = option("--output-dir")
        out.mkdir()
        if command[1].endswith("run_agent_batch.py"):
            samples.append(ids)
            rows = [{"instance_id": iid, "total_cost_usd": .1, "seconds": 1} for iid in ids]
            (out / "results.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
        else:
            assert option("--verification-cache") == root / "verification-cache"
            selections.append(ids)
            if archived:
                start = command.index("--candidates") + 1
                assert [Path(path).parent.name for path in command[start:start + len(selections)]] == [
                    f"archive-{index}" for index in expected_order[:len(selections)]
                ]
            tier = 1 if len(selections) == 3 else 2
            write_json(out / "decisions.json", [
                {"instance_id": iid, "selected": 1, "candidates": [
                    {"candidate": 1, "tier": 1 if iid == "a" else tier},
                ]} for iid in ids
            ])
        (out / "predictions.jsonl").write_text("".join(
            json.dumps({"instance_id": iid, "model_patch": iid}) + "\n" for iid in ids
        ))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", stage)
    main = runpy.run_path("scripts/run_best_of_k.py")["main"]
    monkeypatch.setattr(sys, "argv", [
        "run_best_of_k.py", "--dataset", str(dataset), "--reproducers", str(reproductions),
        "--output-dir", str(root), "--early-exit", *archive_args,
        *(["--preflight-first"] if preflight_first else []),
    ])
    assert main() == 0
    assert selections == [["a", "b"], ["b"], ["b"]]
    assert samples == ([] if archived else selections)
    selected = json.loads((root / "selection/decisions.json").read_text())
    assert [row["early_exit"] for row in selected] == [True, False]
    profile_names = ["fullprefix-1", "fullprefix-2", "preflight"]
    assert [row["sampling_stage"] for row in selected] == [profile_names[expected_order[i]] for i in (0, 2)]
    metrics = json.loads((root / "selection/sampling.json").read_text())
    assert [profile["name"] for profile in metrics["profiles"]] == [profile_names[i] for i in expected_order]
    assert (metrics["sampled"], metrics["fixed_k_samples"]) == (4, 6)


def test_selector_reuses_sandbox_evidence_across_three_stages(monkeypatch, tmp_path):
    ids = ("a", "b")
    dataset = tmp_path / "tasks.jsonl"
    dataset.write_text("".join(json.dumps({
        "instance_id": iid, "problem_statement": "Public issue", "repo": "example/repo",
        "base_commit": "a" * 40, "docker_image": iid,
    }) + "\n" for iid in ids))
    reproductions = tmp_path / "reproductions.json"
    write_json(reproductions, {iid: {"issue": "def check(): return False"} for iid in ids})
    patches = [
        "diff --git a/foo.py b/foo.py\n--- a/foo.py\n+++ b/foo.py\n@@ -1 +1 @@\n-old\n" + f"+{number}\n"
        for number in range(3)
    ]
    stages = []
    for number, patch in enumerate(patches):
        path = tmp_path / f"pool-{number}.jsonl"
        path.write_text("".join(json.dumps({"instance_id": iid, "model_patch": patch}) + "\n" for iid in ids))
        stages.append(str(path))

    calls = Counter()

    class Sandbox:
        def __init__(self, *, image, **kwargs):
            self.task = image
            self.patch = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def list_files(self, path):
            calls[self.task, "files", self.patch] += 1
            return ["foo.py", "tests/test_foo.py"]

        def apply_patch(self, patch):
            self.patch = patches.index(patch)

        def run_command(self, command, *, timeout):
            if shlex.split(command)[1] == "-c":
                calls[self.task, "repro", self.patch] += 1
                if self.patch in {1, 2}:
                    return CommandResult("HARNESS_REPRODUCER_PASS", "", 0, 1)
                return CommandResult("HARNESS_REPRODUCER_FAIL", "", 1, 1)
            calls[self.task, "test", self.patch] += 1
            return CommandResult("1 passed", "", 0, 1)

    cache = tmp_path / "cache"
    monkeypatch.setenv("LLM_API_KEY", "test-key")

    def run_selector(count, name, cache_args=(), timeout=300):
        main = runpy.run_path("scripts/select_verified_patches.py")["main"]
        monkeypatch.setitem(main.__globals__, "DockerSandboxRuntime", Sandbox)
        monkeypatch.setitem(main.__globals__, "review_tied_candidates", lambda *args, **kwargs: (3, "test tie"))
        output = tmp_path / f"{name}-{count}"
        monkeypatch.setattr(sys, "argv", [
            "selector", "--dataset", str(dataset), "--reproducers", str(reproductions),
            "--workers", "1", "--timeout", str(timeout), "--output-dir", str(output),
            "--candidates", *stages[:count], "--llm-reviewer", *cache_args,
        ])
        main()
        return read_jsonl(output / "predictions.jsonl"), json.loads((output / "decisions.json").read_text())

    cache_args = ("--verification-cache", str(cache))
    cached = [run_selector(count, "cached", cache_args) for count in (1, 2, 3)]
    assert calls == Counter({
        (iid, check, patch): 1
        for iid in ids
        for check, options in (("files", (None,)), ("test", (None, 0, 1, 2)), ("repro", (None, 0, 1, 2)))
        for patch in options
    })
    assert [row["selected"] for row in cached[-1][1]] == [3, 3]
    assert all(row["review"]["candidates"] == [2, 3] for row in cached[-1][1])
    assert cached == [run_selector(count, "uncached") for count in (1, 2, 3)]

    calls.clear()
    assert run_selector(1, "changed-timeout", cache_args, timeout=299) == cached[0]
    assert all(calls[iid, "repro", None] == 1 and calls[iid, "test", 0] == 1 for iid in ids)


def test_verification_cache_does_not_persist_transient_runtime_errors(monkeypatch, tmp_path):
    from harness.eval.selector import CandidateVerdict, VerificationCache

    cache_file = tmp_path / "cache.json"
    patch = "diff --git a/foo.py b/foo.py\n--- a/foo.py\n+++ b/foo.py\n@@ -1 +1 @@\n-a\n+b\n"
    outcomes = iter([
        CandidateVerdict("runtime_error", detail="connection reset by peer"),
        CandidateVerdict("verified", regression_status="clean", reproduction_status="passed"),
    ])
    calls = 0

    def fake_verify(*args, **kwargs):
        nonlocal calls
        calls += 1
        return next(outcomes)

    monkeypatch.setattr("harness.eval.selector.verify_candidate", fake_verify)

    cache = VerificationCache()
    first = cache.verify(lambda: None, "example/repo", patch, 300, {})
    assert first.status == "runtime_error"
    cache.save(cache_file)

    reloaded = VerificationCache.load(cache_file)
    assert reloaded.verdicts == {}
    second = reloaded.verify(lambda: None, "example/repo", patch, 300, {})
    assert second.status == "verified"
    reloaded.save(cache_file)

    final_cache = VerificationCache.load(cache_file)
    third = final_cache.verify(lambda: None, "example/repo", patch, 300, {})
    assert third == second
    assert calls == 2
