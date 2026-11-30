"""Exercise the staged Best-of-K entry point with a controlled verifier."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

from harness.eval.artifacts import write_json
from harness.eval.runner import read_jsonl


def test_early_exit_locks_only_double_gate_candidates(monkeypatch, tmp_path):
    dataset = tmp_path / "tasks.jsonl"
    dataset.write_text("".join(
        json.dumps({"instance_id": iid, "problem_statement": iid}) + "\n" for iid in ("a", "b")
    ))
    reproductions = tmp_path / "reproductions.json"
    write_json(reproductions, {})
    root = tmp_path / "run"
    samples = []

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
            tier = 1 if len(samples) == 3 else 2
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
        "--output-dir", str(root), "--early-exit",
    ])
    assert main() == 0
    assert samples == [["a", "b"], ["b"], ["b"]]
    selected = json.loads((root / "selection/decisions.json").read_text())
    assert [row["early_exit"] for row in selected] == [True, False]
    assert [row["sampling_stage"] for row in selected] == ["fullprefix-1", "preflight"]
    metrics = json.loads((root / "selection/sampling.json").read_text())
    assert (metrics["sampled"], metrics["fixed_k_samples"]) == (4, 6)
