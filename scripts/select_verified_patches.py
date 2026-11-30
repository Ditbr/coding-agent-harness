"""Select patches that pass both clean-worktree regression and issue reproduction checks."""

from __future__ import annotations

import argparse
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from harness.config import HarnessConfig
from harness.eval.artifacts import write_json
from harness.eval.models import AgentTask, Prediction
from harness.eval.runner import (
    interleave_by_repo,
    load_agent_tasks_jsonl,
    read_jsonl,
    write_predictions_jsonl,
)
from harness.eval.selector import (
    check_baseline_reproducers,
    load_reproducers,
    rank_candidates,
    source_candidate,
    verify_candidate,
)
from harness.runtime.docker import DockerSandboxRuntime


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--candidates", type=Path, nargs="+", required=True)
    parser.add_argument(
        "--reproducers", type=Path, required=True,
        help="JSON mapping each instance ID to named Python programs with a check() -> bool function",
    )
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args()
    if len(args.candidates) > 3 or min(args.workers, args.timeout) < 1:
        parser.error("Supply one to three candidate files and positive workers/timeout")
    tasks = load_agent_tasks_jsonl(args.dataset)
    ids = {task.instance_id for task in tasks}
    if not ids or len(ids) != len(tasks) or any(
        not task.docker_image or not re.fullmatch(r"[0-9a-f]{40}", task.base_commit) for task in tasks
    ):
        parser.error("The dataset must have unique tasks with Docker images and base commits")
    try:
        reproducers = load_reproducers(args.reproducers, ids, allow_missing=True)
    except (OSError, TypeError, ValueError) as exc:
        parser.error(f"Could not load reproducers: {exc}")

    pools = []
    for path in args.candidates:
        rows = read_jsonl(path)
        entries = {row["instance_id"]: row for row in rows}
        if len(entries) != len(rows) or not ids <= entries.keys() or any(
            not isinstance(entries[iid].get("model_patch"), str) for iid in ids
        ):
            parser.error(f"{path} must cover the dataset with unique predictions")
        pools.append(entries)

    args.output_dir.mkdir(parents=True)
    sandbox = HarnessConfig.from_env().sandbox
    sandbox.pipefail = True
    sandbox.network_disabled = True
    sandbox.max_output_chars = max(sandbox.max_output_chars, 200_000)

    def select(task: AgentTask) -> tuple[Prediction, dict]:
        def runtime() -> DockerSandboxRuntime:
            return DockerSandboxRuntime(
                image=task.docker_image, config=sandbox, platform="linux/amd64", base_commit=task.base_commit,
            )

        checks = reproducers.get(task.instance_id, {})
        baseline_reproductions = check_baseline_reproducers(runtime, checks, args.timeout)
        entries = []
        regression_baselines = {}
        verdicts = []
        seen = set()
        for number, pool in enumerate(pools, start=1):
            patch, removed = source_candidate(pool[task.instance_id]["model_patch"])
            evidence = {"candidate": number}
            if removed:
                evidence["removed_non_source_paths"] = removed
            if patch in seen:
                verdicts.append({**evidence, "status": "duplicate"})
                continue
            seen.add(patch)
            verdict = verify_candidate(
                runtime, task.repo, patch, args.timeout,
                reproducers=checks, baseline_reproductions=baseline_reproductions,
                regression_baselines=regression_baselines,
            )
            verdicts.append({**evidence, **asdict(verdict), "tier": verdict.tier})
            entries.append((verdict, number, patch))

        number, patch = rank_candidates(entries)
        return Prediction(task.instance_id, "verified-selector", patch), {
            "instance_id": task.instance_id, "selected": number, "candidates": verdicts,
            "baseline_reproductions": baseline_reproductions,
        }

    scheduled = interleave_by_repo(
        list(enumerate(tasks)),
        repo_key=lambda pair: pair[1].repo or pair[1].instance_id.split("__", 1)[0],
    )
    ordered: list[tuple[Prediction, dict] | None] = [None] * len(tasks)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for (idx, _), pair in zip(scheduled, pool.map(lambda item: select(item[1]), scheduled), strict=True):
            ordered[idx] = pair
    pairs = [item for item in ordered if item is not None]
    write_predictions_jsonl([prediction for prediction, _ in pairs], args.output_dir / "predictions.jsonl")
    write_json(args.output_dir / "decisions.json", [verdict for _, verdict in pairs])


if __name__ == "__main__":
    main()
