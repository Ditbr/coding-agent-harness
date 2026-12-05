"""Sample two full-prefix candidates and one Explorer candidate, then verify them."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.eval.artifacts import atomic_write, input_fingerprint, write_json
from harness.eval.runner import load_agent_tasks_jsonl, read_jsonl
from harness.eval.selector import load_reproducers

SCRIPTS = Path(__file__).resolve().parent
PROFILES = (
    ("fullprefix-1", "0.0", ()),
    ("fullprefix-2", "0.4", ()),
    ("preflight", "0.4", ("--explorer-mode", "preflight")),
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--reproducers", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4, help="Concurrent model-backed runs")
    parser.add_argument("--memory-budget", help="Total sandbox memory passed to each batch")
    parser.add_argument("--cpu-budget", help="Total sandbox CPU cores passed to each batch")
    parser.add_argument("--max-per-repo", type=int, help="Concurrent sandboxes per repository in each batch")
    parser.add_argument("--gc-orphans", action="store_true", help="Reap orphaned sandboxes around each batch")
    parser.add_argument("--tunnel-recover", action="store_true", help="Enable Docker tunnel recovery in each batch")
    parser.add_argument("--verify-workers", type=int, default=6, help="Concurrent verifier runs")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--early-exit", action="store_true", help="Skip later samples after both gates pass")
    parser.add_argument("--llm-reviewer", action="store_true", help="Break same-tier ties with an LLM diff reviewer")
    parser.add_argument(
        "--archived-pools", type=Path, nargs=3, metavar="RUN",
        help="Replay three completed run directories in profile order, including for early-exit accounting",
    )
    parser.add_argument("--preflight-first", action="store_true", help="Replay the archived preflight pool first")
    parser.add_argument(
        "--repair-regressions", action="store_true",
        help="Repair repro-passing regression candidates when no Tier 1/2 candidate exists",
    )
    args = parser.parse_args()
    if min(args.workers, args.verify_workers, args.timeout) < 1:
        parser.error("Workers and timeout must be positive")
    if args.preflight_first and not args.archived_pools:
        parser.error("--preflight-first requires --archived-pools")

    batch_options = []
    for flag, value in (
        ("--memory-budget", args.memory_budget), ("--cpu-budget", args.cpu_budget),
        ("--max-per-repo", args.max_per_repo),
    ):
        if value is not None:
            batch_options.extend((flag, str(value)))
    if args.gc_orphans:
        batch_options.append("--gc-orphans")
    if args.tunnel_recover:
        batch_options.append("--tunnel-recover")

    root = args.output_dir
    selection = root / "selection"
    if selection.exists():
        parser.error(f"Selection already exists at {selection}")

    try:
        tasks = load_agent_tasks_jsonl(args.dataset)
        ids = {task.instance_id for task in tasks}
        reproducers = load_reproducers(args.reproducers, ids, allow_missing=True)
    except (OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))

    if not tasks or len(tasks) != len(ids):
        parser.error("Dataset must contain unique instance IDs")

    archived = []
    for directory in args.archived_pools or ():
        predictions = read_jsonl(directory / "predictions.jsonl")
        outcomes = read_jsonl(directory / "results.jsonl")
        if any(len(rows) != len(ids) or {row["instance_id"] for row in rows} != ids
               for rows in (predictions, outcomes)) or any(row["status"] == "error" for row in outcomes):
            parser.error(f"{directory} must contain one completed prediction and result per task")
        archived.append((directory, predictions, outcomes))
    profile_order = PROFILES
    if args.preflight_first:
        order = (2, 1, 0)
        profile_order = tuple(PROFILES[i] for i in order)
        archived = [archived[i] for i in order]

    root.mkdir(parents=True, exist_ok=True)
    manifest = root / "best-of-k-inputs.json"
    fingerprint = input_fingerprint([
        [asdict(task) for task in tasks], reproducers, args.early_exit, args.timeout,
        *(["llm-reviewer"] if args.llm_reviewer else []),
        *(["repair-regressions"] if args.repair_regressions else []),
        *([[(str(path), predictions, outcomes) for path, predictions, outcomes in archived]] if archived else []),
    ])
    if manifest.is_file() and json.loads(manifest.read_text())["fingerprint"] != fingerprint:
        parser.error("Resume requires the same tasks, reproducers, timeout and early-exit mode")
    write_json(manifest, {"fingerprint": fingerprint})

    pending = tasks
    pools = []
    profiles = []
    selected = {}
    decisions = {}
    for index, (name, temperature, options) in enumerate(profile_order, start=1):
        if not pending:
            break
        output = root / name
        stage_selection = root / f"{name}-selection"
        stage_complete = args.resume and stage_selection.is_dir()
        dataset = args.dataset
        if args.early_exit:
            dataset = root / f"{name}-dataset.jsonl"
            atomic_write(dataset, "".join(json.dumps(asdict(task)) + "\n" for task in pending))
        env = {**os.environ, "HARNESS_KEEP_RECENT_OBSERVATIONS": "0", "LLM_TEMPERATURE": temperature}
        command = [
            sys.executable, str(SCRIPTS / "run_agent_batch.py"),
            "--dataset", str(dataset), "--output-dir", str(output),
            "--workers", str(args.workers), "--max-steps", "40", "--thinking", "enabled",
            "--pipefail", "--with-loop-recovery", *options, *batch_options,
        ]
        if args.resume and (output / "inputs.json").is_file():
            command.append("--resume")
        pool_path = output / "predictions.jsonl"
        if archived:
            source, _, outcomes = archived[index - 1]
            pool_path = source / "predictions.jsonl"
            pending_ids = {task.instance_id for task in pending}
            outcomes = [row for row in outcomes if row["instance_id"] in pending_ids]
        elif not stage_complete:
            result = subprocess.run(command, env=env, check=False)
            if result.returncode and not (
                args.early_exit and result.returncode == 1 and pool_path.is_file()
                and {row["instance_id"] for row in read_jsonl(pool_path)}
                == {task.instance_id for task in pending}
            ):
                return result.returncode
        pools.append(str(pool_path))
        if not archived:
            outcomes = read_jsonl(output / "results.jsonl")
        profiles.append({
            "name": name, "sampled": len(outcomes),
            "cost_usd": sum(row["total_cost_usd"] for row in outcomes),
            "agent_seconds": sum(row["seconds"] for row in outcomes),
            **({"source": str(source)} if archived else {}),
        })
        final_stage = index == len(profile_order)
        if not args.early_exit and not final_stage:
            continue

        if not stage_complete:
            with TemporaryDirectory(dir=root) as temp:
                staged = Path(temp) / "selection"
                result = subprocess.run([
                    sys.executable, str(SCRIPTS / "select_verified_patches.py"),
                    "--dataset", str(dataset), "--reproducers", str(args.reproducers),
                    "--workers", str(args.verify_workers), "--timeout", str(args.timeout),
                    "--output-dir", str(staged), "--candidates", *pools,
                    *(["--verification-cache", str(root / "verification-cache")] if args.early_exit else []),
                    *(["--llm-reviewer"] if args.llm_reviewer else []),
                    *(["--repair-regressions"] if args.repair_regressions else []),
                ], check=False)
                if result.returncode:
                    return result.returncode
                staged.rename(stage_selection)

        predictions = {row["instance_id"]: row for row in read_jsonl(stage_selection / "predictions.jsonl")}
        locked = set()
        for row in json.loads((stage_selection / "decisions.json").read_text()):
            iid = row["instance_id"]
            tier_one = any(
                candidate["candidate"] == row["selected"] and candidate.get("tier") == 1
                for candidate in row["candidates"]
            )
            if tier_one or final_stage:
                locked.add(iid)
                selected[iid] = predictions[iid]
                decisions[iid] = {**row, "sampling_stage": name, "early_exit": tier_one and not final_stage}
        pending = [task for task in pending if task.instance_id not in locked]

    with TemporaryDirectory(dir=root) as temp:
        staged = Path(temp)
        atomic_write(staged / "predictions.jsonl", "".join(
            json.dumps(selected[task.instance_id]) + "\n" for task in tasks
        ))
        write_json(staged / "decisions.json", [decisions[task.instance_id] for task in tasks])
        write_json(staged / "sampling.json", {
            "early_exit": args.early_exit, "profiles": profiles,
            **({"sampling_mode": "archived_replay"} if archived else {}),
            "sampled": sum(profile["sampled"] for profile in profiles),
            "fixed_k_samples": len(tasks) * len(PROFILES),
        })
        staged.rename(selection)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
