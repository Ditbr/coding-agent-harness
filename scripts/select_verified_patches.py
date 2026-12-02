"""Select patches that pass both clean-worktree regression and issue reproduction checks."""

from __future__ import annotations

import argparse
import os
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path

from harness.config import HarnessConfig
from harness.eval.artifacts import input_fingerprint, write_json
from harness.eval.models import AgentTask, Prediction
from harness.eval.repair import repair_regression_candidate, select_repair_seed
from harness.eval.runner import (
    interleave_by_repo,
    load_agent_tasks_jsonl,
    read_jsonl,
    write_predictions_jsonl,
)
from harness.eval.selector import (
    VerificationCache,
    check_baseline_reproducers,
    load_reproducers,
    rank_candidates,
    review_tied_candidates,
    source_candidate,
)
from harness.llm.client import OpenAICompatibleClient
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
    parser.add_argument("--verification-cache", type=Path, help="Reuse sandbox evidence across selection stages")
    parser.add_argument(
        "--llm-reviewer", action="store_true",
        help="Use a zero-leakage LLM diff reviewer to break same-tier ties",
    )
    parser.add_argument(
        "--reviewer-thinking", choices=("", "disabled", "enabled"), default="enabled",
        help="Thinking mode for --llm-reviewer (default: enabled)",
    )
    parser.add_argument(
        "--repair-regressions", action="store_true",
        help="Run bounded verifier-guided repair on a repro-passing candidate with regressions when no Tier 1/2 exists",
    )
    parser.add_argument("--repair-max-steps", type=int, default=24)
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
    cfg = HarnessConfig.from_env()
    sandbox = cfg.sandbox
    sandbox.pipefail = True
    sandbox.network_disabled = True
    sandbox.max_output_chars = max(sandbox.max_output_chars, 200_000)
    cache_scope = [2, args.timeout, asdict(sandbox), os.getenv("DOCKER_CONTEXT"), os.getenv("DOCKER_HOST")]
    if args.verification_cache is not None:
        args.verification_cache.mkdir(parents=True, exist_ok=True)

    reviewer_client = None
    if args.llm_reviewer or args.repair_regressions:
        if not cfg.llm.api_key:
            parser.error("--llm-reviewer / --repair-regressions require LLM_API_KEY in the environment")
        reviewer_llm = replace(
            cfg.llm, temperature=0.0, thinking=args.reviewer_thinking,
            max_tokens=max(cfg.llm.max_tokens, 16384 if args.reviewer_thinking == "enabled" else 4096),
        )
        reviewer_client = OpenAICompatibleClient(reviewer_llm)

    def select(task: AgentTask) -> tuple[Prediction, dict]:
        def runtime() -> DockerSandboxRuntime:
            return DockerSandboxRuntime(
                image=task.docker_image, config=sandbox, platform="linux/amd64", base_commit=task.base_commit,
            )

        checks = reproducers.get(task.instance_id, {})
        cache_path = None
        cache = VerificationCache()
        if args.verification_cache is not None:
            scope = [cache_scope, task.instance_id, task.repo, task.base_commit, task.docker_image, checks]
            cache_path = args.verification_cache / f"{input_fingerprint(scope)}.json"
            cache = VerificationCache.load(cache_path)
        if cache.reproductions is None:
            cache.reproductions = check_baseline_reproducers(runtime, checks, args.timeout)
        entries = []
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
            verdict = cache.verify(runtime, task.repo, patch, args.timeout, checks)
            verdicts.append({**evidence, **asdict(verdict), "tier": verdict.tier})
            entries.append((verdict, number, patch))
        if cache_path is not None:
            cache.save(cache_path)

        repair_meta: dict | None = None
        if args.repair_regressions and reviewer_client is not None:
            seed = select_repair_seed(entries)
            if seed is not None:
                seed_verdict, seed_num, seed_patch = seed
                outcome = repair_regression_candidate(
                    runtime, reviewer_client, task, seed_verdict, seed_num, seed_patch,
                    base_config=cfg, max_steps=args.repair_max_steps, timeout=args.timeout,
                    reproducers=checks, baseline_reproductions=cache.reproductions,
                    regression_baseline=cache.baseline,
                )
                repair_num = len(pools) + 1
                repair_meta = {
                    "candidate": repair_num,
                    "seed_candidate": outcome.seed_candidate,
                    "accepted": outcome.accepted,
                    "status": outcome.status,
                    "steps": outcome.steps,
                    "cost_usd": round(outcome.cost_usd, 6),
                }
                if outcome.verdict is not None:
                    repair_meta["verdict"] = {**asdict(outcome.verdict), "tier": outcome.verdict.tier}
                if outcome.accepted and outcome.verdict is not None:
                    verdicts.append({"candidate": repair_num, **asdict(outcome.verdict), "tier": outcome.verdict.tier})
                    entries.append((outcome.verdict, repair_num, outcome.patch))

        review_meta: dict = {}
        reviewer = (
            (lambda tied: review_tied_candidates(
                reviewer_client, repo=task.repo, problem_statement=task.problem_statement, candidates=tied,
            ))
            if (args.llm_reviewer and reviewer_client is not None) else None
        )
        number, patch = rank_candidates(entries, reviewer=reviewer, review_out=review_meta)
        decision = {
            "instance_id": task.instance_id, "selected": number, "candidates": verdicts,
            "baseline_reproductions": cache.reproductions,
        }
        if repair_meta is not None:
            decision["repair"] = repair_meta
        if review_meta:
            decision["review"] = review_meta
        return Prediction(task.instance_id, "verified-selector", patch), decision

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
