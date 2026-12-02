"""Exercise the staged Best-of-K entry point with a controlled verifier."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from harness.eval.artifacts import write_json
from harness.eval.runner import read_jsonl


@pytest.mark.parametrize("archived", [False, True])
def test_early_exit_locks_only_double_gate_candidates(monkeypatch, tmp_path, archived):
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
            selections.append(ids)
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
    ])
    assert main() == 0
    assert selections == [["a", "b"], ["b"], ["b"]]
    assert samples == ([] if archived else selections)
    selected = json.loads((root / "selection/decisions.json").read_text())
    assert [row["early_exit"] for row in selected] == [True, False]
    assert [row["sampling_stage"] for row in selected] == ["fullprefix-1", "preflight"]
    metrics = json.loads((root / "selection/sampling.json").read_text())
    assert (metrics["sampled"], metrics["fixed_k_samples"]) == (4, 6)
