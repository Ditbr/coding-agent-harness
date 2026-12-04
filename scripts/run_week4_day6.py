"""Run the Week 4 Day 6 model comparison and summarize the benchmark artifacts."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import mean

from harness.config import parse_api_keys, redact_api_keys
from harness.eval.artifacts import atomic_write, write_json
from harness.eval.runner import EVALUATION_INTERRUPTED, read_jsonl

ROOT = Path(__file__).resolve().parents[1]
FIX022_IDS = ("django__django-13212", "matplotlib__matplotlib-26466", "sympy__sympy-14248")
HARD5_IDS = (*FIX022_IDS, "pytest-dev__pytest-7324", "sphinx-doc__sphinx-9229")
DOCKER_CHECK = ["docker", "--context", "win-docker", "info", "--format", "{{.OSType}}/{{.Architecture}}"]
PRICES = {"input": 2, "cached_input": 0.2, "output": 2}
FIXED_ENV = {
    "DOCKER_CONTEXT": "win-docker",
    "PYTHONUNBUFFERED": "1",
    "NO_PROXY": "127.0.0.1,localhost",
    "no_proxy": "127.0.0.1,localhost",
    "LLM_TEMPERATURE": "0",
    "LLM_MAX_TOKENS": "16384",
    "HARNESS_KEEP_RECENT_OBSERVATIONS": "0",
    "HARNESS_MASK_THRESHOLD_CHARS": "600",
    **{f"LLM_{key.upper()}_COST_PER_1M_CNY": str(price) for key, price in PRICES.items()},
}
AGENT_STATUSES = ("finished", "max_steps", "loop_detected", "budget_exceeded", "error")
BASELINE = "deepseek-flash-v03"
CONTROL = "deepseek-flash-v04-preflight"


@dataclass(frozen=True)
class Group:
    stage: str
    name: str
    model: str
    timeout: int


GROUPS = (
    Group("hard5", "hard5-qwen3.8-reasoner", "qwen3.8-reasoner", 300),
    Group("hard5", "hard5-smart-reasoning", "smart/reasoning", 300),
    Group("glm50", "v03-glm-5.3-flash-50", "glm-5.3-flash", 240),
    Group("qwen50", "v03-qwen3.8-reasoner-50", "qwen3.8-reasoner", 300),
)
ORACLE_GROUPS = (BASELINE, GROUPS[2].name, GROUPS[3].name)


def expected_sha256(path: Path) -> str:
    fields = path.read_text(encoding="utf-8").split()
    if not fields or not re.fullmatch(r"[0-9a-fA-F]{64}", fields[0]):
        raise ValueError(f"Invalid SHA-256 file: {path}")
    return fields[0].lower()


def verify_dataset(path: Path, expected: str) -> None:
    with path.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"SHA-256 mismatch for {path}: expected {expected}, got {actual}")


def dataset_lines(path: Path):
    """Yield the ID and unchanged source line, with no access to other fields."""
    with path.open(encoding="utf-8", newline="") as source:
        for line in source:
            if line.strip():
                yield json.loads(line)["instance_id"], line


def dataset_ids(path: Path) -> set[str]:
    ids = [iid for iid, _ in dataset_lines(path)]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError(f"{path} must contain unique instance IDs")
    return set(ids)


def hard5_content(path: Path) -> str:
    selected = [(iid, line) for iid, line in dataset_lines(path) if iid in HARD5_IDS]
    if Counter(iid for iid, _ in selected) != Counter(HARD5_IDS):
        raise ValueError("Hard5 requires exactly one row for each of the five instance IDs")
    return "".join(line for _, line in selected)


def load_environment(path: Path) -> dict[str, str]:
    env = dict(os.environ)
    if path.is_file():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.removeprefix("export ").partition("=")
            key = key.strip()
            try:
                words = shlex.split(value, comments=True)
                if not separator or not re.fullmatch(r"[A-Za-z_]\w*", key) or len(words) > 1:
                    raise ValueError
            except ValueError:
                raise ValueError(f"Invalid .env assignment at {path}:{number}") from None
            env[key] = words[0] if words else ""
    for key in PRICES:
        env.pop(f"LLM_{key.upper()}_COST_PER_1M_USD", None)
    return {**env, **FIXED_ENV}


def model_environment(group: Group) -> dict[str, str]:
    return {**FIXED_ENV, "LLM_MODEL": group.model, "LLM_TIMEOUT_SECONDS": str(group.timeout)}


@dataclass(frozen=True)
class Step:
    name: str
    output: Path
    command: list[str]
    complete: bool
    resume: bool

    @property
    def manifest(self) -> Path:
        return self.output / "inputs.json"


def build_steps(args: argparse.Namespace, group: Group, ids: set[str]) -> tuple[Step, Step]:
    run = args.output_root / group.name
    agent, score = run / "agent", run / "score"
    hard5 = group.stage == "hard5"
    dataset = args.output_root / "hard5.jsonl" if hard5 else args.dataset
    workers = min(args.gen_workers, 3) if hard5 else args.gen_workers
    score_workers = min(args.score_workers, 3) if hard5 else args.score_workers
    predictions = agent / "predictions.jsonl"
    generate = [
        ".venv/bin/python", "scripts/run_agent_batch.py", "--dataset", str(dataset),
        "--workers", str(workers), "--max-steps", "40", "--max-cost", "0.50", "--thinking", "enabled",
        "--pipefail", "--with-loop-recovery", "--with-repomap-tool", "--with-compaction",
        "--compaction-tokens", "65000", "--output-dir", str(agent),
    ]
    grade = [
        ".venv/bin/python", "scripts/run_swebench_eval.py", "--dataset", str(dataset),
        "--mode", "predictions", "--predictions", str(predictions), "--workers", str(score_workers),
        "--timeout", "600", "--docker-timeout", "30", "--network", "none",
        "--output-dir", str(score),
    ]
    generated = not args.force and generation_complete(run, ids)
    graded = generated and scores_complete(score_rows(run), ids)
    agent_resume = not args.force and (args.resume or (agent / "inputs.json").is_file())
    # The scoring runner rejects --resume without a manifest and binds it to the predictions.
    score_resume = generated and (score / "inputs.json").is_file()
    return (
        Step("generation", agent, generate, generated, agent_resume),
        Step("scoring", score, grade, graded, score_resume),
    )


def indexed(rows: list[dict]) -> dict[str, dict]:
    result = {row["instance_id"]: row for row in rows}
    return result if len(rows) == len(result) else {}


def jsonl_if_present(path: Path) -> list[dict]:
    try:
        return read_jsonl(path, allow_trailing_partial=True)
    except FileNotFoundError:
        return []


def json_if_present(path: Path) -> dict:
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


def agent_rows(run: Path) -> dict[str, dict]:
    return indexed(jsonl_if_present(run / "agent" / "results.jsonl"))


def score_rows(run: Path) -> dict[str, dict]:
    return indexed(json_if_present(run / "score" / "summary.json").get("instances", []))


def agents_complete(rows: dict[str, dict], ids: set[str]) -> bool:
    return rows.keys() == ids and all(row.get("status") not in {None, "error"} for row in rows.values())


def generation_complete(run: Path, ids: set[str]) -> bool:
    if not agents_complete(agent_rows(run), ids):
        return False
    predictions = jsonl_if_present(run / "agent" / "predictions.jsonl")
    return indexed(predictions).keys() == ids


def scored(row: dict) -> bool:
    return (
        row.get("status") is not None and row["status"] not in EVALUATION_INTERRUPTED
        and isinstance(row.get("resolved"), bool)
    )


def scores_complete(rows: dict[str, dict], ids: set[str]) -> bool:
    return rows.keys() == ids and all(map(scored, rows.values()))


@contextmanager
def output_lock(output: Path):
    output.mkdir(parents=True, exist_ok=True)
    with (output / ".day6.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f"Day 6 is already running under {output}") from None
        yield


def archive_outputs(run: Path, *outputs: Path) -> None:
    existing = [path for path in outputs if path.exists()]
    if existing:
        archive = Path(tempfile.mkdtemp(prefix="previous-", dir=run))
        for path in existing:
            path.rename(archive / path.name)


def log_api_keys(env: dict[str, str]) -> tuple[str, ...]:
    primary = env.get("LLM_API_KEY", "").strip()
    keys = parse_api_keys(env.get("LLM_API_KEYS", ""))
    return tuple(dict.fromkeys((primary, *keys))) if primary else keys


def redacted_command(command: list[str], keys: tuple[str, ...]) -> str:
    return shlex.join(redact_api_keys(arg, keys) for arg in command)


def run_step(step: Step, run: Path, env: dict[str, str], log) -> None:
    keys = log_api_keys(env)
    with (run / f"{step.name}.log").open("a", encoding="utf-8") as output:
        for attempt in range(2):
            command = [*step.command, "--resume"] if step.resume or attempt else step.command
            log(f"{step.name}: {'retry with --resume' if attempt else redacted_command(command, keys)}")
            with subprocess.Popen(
                command, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace",
            ) as process:
                for line in process.stdout:
                    output.write(redact_api_keys(line, keys))
                    output.flush()
                exit_code = process.wait()
            if exit_code == 0:
                return
            if not step.manifest.is_file():
                break
    raise RuntimeError(f"{step.name} exited with status {exit_code}")


def execute_group(
    args: argparse.Namespace, group: Group, steps: tuple[Step, Step],
    base_env: dict[str, str], checksum: str, ids: set[str],
) -> None:
    run = args.output_root / group.name
    run.mkdir(parents=True, exist_ok=True)
    env = {**base_env, **model_environment(group)}
    keys = log_api_keys(env)
    previous = {} if args.force else json_if_present(run / "meta.json")
    previous_wall = previous.get("wall_clock_seconds")
    meta = {
        "model": group.model, "status": "running", "wall_clock_seconds": previous_wall,
        "steps": dict.fromkeys((step.name for step in steps), "pending"),
    }
    start = time.monotonic()
    with (run / "run.log").open("a", encoding="utf-8") as out:
        def log(message):
            stamp = datetime.now().astimezone().isoformat(timespec="seconds")
            print(f"[{stamp}] {redact_api_keys(message, keys)}", file=out, flush=True)

        try:
            write_json(run / "meta.json", meta)
            for step in steps:
                (run / f"{step.name}.log").touch()
            verify_dataset(args.dataset, checksum)
            generation, scoring = steps
            if not generation.complete:
                # Invalidate scores before generation can replace its predictions.
                stale = [scoring.output]
                if not generation.manifest.is_file() or not generation.resume:
                    stale.append(generation.output)
                archive_outputs(run, *stale)
            elif not scoring.complete and not scoring.resume:
                archive_outputs(run, scoring.output)

            for step in steps:
                if step.complete:
                    meta["steps"][step.name] = "skipped"
                    log(f"{step.name}: already complete")
                    continue
                if step.name == "scoring":
                    verify_dataset(args.dataset, checksum)
                meta["steps"][step.name] = "failed"
                run_step(step, run, env, log)
                complete = (
                    generation_complete(run, ids) if step.name == "generation"
                    else scores_complete(score_rows(run), ids)
                )
                if not complete:
                    raise RuntimeError(f"{step.name} exited successfully with incomplete artifacts")
                meta["steps"][step.name] = "completed"
            meta["status"] = "completed"
        except (OSError, ValueError, RuntimeError, KeyboardInterrupt) as exc:
            meta["status"] = "failed"
            log(f"failed: {exc}")
            raise
        finally:
            elapsed = time.monotonic() - start
            if previous_wall is not None and all(step.complete for step in steps):
                elapsed = 0.0
            meta["wall_clock_seconds"] = round((previous_wall or 0) + elapsed, 3)
            write_json(run / "meta.json", meta)
            log(meta["status"])


def print_plan(
    args: argparse.Namespace, plans: list[tuple[Group, tuple[Step, Step]]], keys: tuple[str, ...],
) -> None:
    if any(not step.complete for _, steps in plans for step in steps):
        print(redacted_command(DOCKER_CHECK, keys))
    for group, steps in plans:
        assignments = [f"{k}={v}" for k, v in model_environment(group).items()]
        print(f"{redact_api_keys(group.name, keys)}  {redacted_command(assignments, keys)}")
        for step in steps:
            if step.complete:
                print(redact_api_keys(f"  {step.name} already complete", keys))
            else:
                command = [*step.command, "--resume"] if step.resume else step.command
                print("  " + redacted_command(command, keys))
    if args.stage in {"report", "all"}:
        print(redact_api_keys(f"Write {args.output_root / 'report.json'} and {args.output_root / 'report.md'}", keys))


def wall_clock(run: Path) -> float | None:
    value = json_if_present(run / "meta.json").get("wall_clock_seconds")
    if value is not None:
        return value
    log = run / "run.log"
    if log.is_file():
        stamps = re.findall(
            r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \w+\] (?:GENERATING|COMPLETED)\b",
            log.read_text(encoding="utf-8"), re.MULTILINE,
        )
        if len(stamps) == 2:
            return (datetime.fromisoformat(stamps[1]) - datetime.fromisoformat(stamps[0])).total_seconds()
    return None


def pass_stats(ids: set[str], outcomes: dict[str, bool]) -> dict:
    resolved = sum(outcomes.get(iid, False) for iid in ids)
    graded = len(ids & outcomes.keys())
    return {
        "total": len(ids), "graded": graded, "resolved": resolved,
        "pass_at_1": resolved / len(ids) if ids and graded == len(ids) else None,
    }


def summarize_group(run: Path, model: str, ids: set[str], old_ids: set[str]) -> tuple[dict, dict]:
    agents, scores = agent_rows(run), score_rows(run)
    complete = agents_complete(agents, ids) and scores_complete(scores, ids)
    results = [agents[iid] for iid in sorted(ids & agents.keys())]
    outcomes = {iid: scores[iid]["resolved"] for iid in ids & scores.keys() if scored(scores[iid])}
    repos = defaultdict(set)
    for iid in ids:
        repos[iid.rsplit("-", 1)[0]].add(iid)
    statuses = Counter(row.get("status") for row in results)
    steps = [row["steps"] for row in results if "steps" in row]
    prompt = sum(row.get("total_prompt_tokens", 0) for row in results)
    cached = sum(row.get("total_cached_tokens", 0) for row in results)
    completion = sum(row.get("total_completion_tokens", 0) for row in results)
    uncached = max(0, prompt - cached)
    cost = (uncached * PRICES["input"] + cached * PRICES["cached_input"]
            + completion * PRICES["output"]) / 1_000_000
    overall = pass_stats(ids, outcomes)
    summary = {
        "model": model, "path": str(run), "status": "completed" if complete else "pending",
        "overall": overall,
        "old": pass_stats(ids & old_ids, outcomes),
        "new": pass_stats(ids - old_ids, outcomes),
        "repositories": {
            repo: pass_stats(repo_ids, outcomes) for repo, repo_ids in sorted(repos.items())
        },
        "agent_results": len(results),
        "empty_patches": sum(row.get("patch_chars") == 0 for row in results),
        "agent_status_counts": {status: statuses[status] for status in AGENT_STATUSES},
        "average_steps": mean(steps) if steps else None,
        "tokens": {
            "prompt": prompt, "cached_input": cached, "uncached_input": uncached,
            "completion": completion, "total": prompt + completion,
        },
        "cache_hit_rate": cached / prompt if prompt else None,
        "cost_cny": cost if results else None,
        "cost_per_pass_cny": cost / overall["resolved"] if complete and overall["resolved"] else None,
        "wall_clock_seconds": wall_clock(run),
    }
    matrix = {
        iid: {
            "status": (
                "not_applicable" if iid not in ids else
                "pending" if iid not in outcomes else
                "pass" if outcomes[iid] else "fail"
            ),
            "agent_status": agents.get(iid, {}).get("status") if iid in ids else None,
            "score_status": scores.get(iid, {}).get("status") if iid in ids else None,
        }
        for iid in HARD5_IDS
    }
    return summary, {"outcomes": outcomes, "matrix": matrix}


def build_report(args: argparse.Namespace, all_ids: set[str]) -> dict:
    old_ids = all_ids & dataset_ids(args.old_dataset)
    sources = [
        (BASELINE, args.deepseek_v03, "deepseek-flash", all_ids),
        (CONTROL, args.deepseek_v04, "deepseek-flash", all_ids),
        *((group.name, args.output_root / group.name, group.model,
           set(HARD5_IDS) if group.stage == "hard5" else all_ids) for group in GROUPS),
    ]
    groups, outcomes = {}, {}
    matrix = {iid: {} for iid in HARD5_IDS}
    for name, path, model, ids in sources:
        groups[name], details = summarize_group(path, model, ids, old_ids)
        outcomes[name] = details["outcomes"]
        for iid, row in matrix.items():
            row[name] = details["matrix"][iid]

    baseline = outcomes[BASELINE]
    for name, summary in groups.items():
        current = outcomes[name]
        comparable = baseline.keys() & current.keys()
        summary["vs_deepseek_v03"] = {
            "compared": len(comparable),
            "+": sorted(iid for iid in comparable if current[iid] and not baseline[iid]),
            "-": sorted(iid for iid in comparable if baseline[iid] and not current[iid]),
        }
    members = [name for name in ORACLE_GROUPS if groups[name]["status"] == "completed"]
    union = {iid for name in ORACLE_GROUPS for iid, ok in outcomes[name].items() if ok}
    oracle = {
        "status": "completed" if len(members) == len(ORACLE_GROUPS) else "pending",
        "members": list(ORACLE_GROUPS), "completed_members": members, "passed_ids": sorted(union),
        "total": len(all_ids), "resolved": len(union),
        "pass_at_1": len(union) / len(all_ids) if len(members) == len(ORACLE_GROUPS) else None,
    }
    return {
        "dataset_split": {"old": len(old_ids), "new": len(all_ids - old_ids)},
        "cny_per_million_tokens": PRICES,
        "groups": groups, "v03_oracle": oracle,
        "fix022_matrix": {iid: matrix[iid] for iid in FIX022_IDS}, "hard5_matrix": matrix,
    }


def format_pass(stats: dict) -> str:
    if stats["pass_at_1"] is not None:
        return f"{stats['resolved']}/{stats['total']} ({stats['pass_at_1']:.1%})"
    if not stats["total"]:
        return "—"
    return f"pending ({stats['resolved']} passed, {stats['graded']}/{stats['total']} graded)"


def number(value: float | None, spec: str = ".2f") -> str:
    return format(value, spec) if value is not None else "—"


def report_markdown(report: dict) -> str:
    split = report["dataset_split"]
    oracle = report["v03_oracle"]
    groups = report["groups"]
    lines = [
        "# Week 4 Day 6 model comparison", "",
        f"The dataset contains {split['old']} old and {split['new']} new tasks.",
        "Each million tokens costs ¥2 for input, ¥0.2 for cached input, and ¥2 for output.", "",
        (
            "| Group | Status | Overall | Old | New | Empty | Agent statuses | Avg steps | "
            "Cache hit | Prompt / cached / completion | CNY | CNY/pass | Wall seconds |"
        ),
        "|---|---|---|---|---|---:|---|---:|---:|---|---:|---:|---:|",
    ]
    for name, group in groups.items():
        tokens = group["tokens"]
        counts = ", ".join(f"{status}={n}" for status, n in group["agent_status_counts"].items())
        cells = [
            name, group["status"], *(format_pass(group[key]) for key in ("overall", "old", "new")),
            str(group["empty_patches"]), counts, number(group["average_steps"]),
            number(group["cache_hit_rate"], ".1%"),
            f"{tokens['prompt']:,} / {tokens['cached_input']:,} / {tokens['completion']:,}",
            number(group["cost_cny"], ".4f"), number(group["cost_per_pass_cny"], ".4f"),
            number(group["wall_clock_seconds"]),
        ]
        lines.append("| " + " | ".join(cells) + " |")
    oracle_pass = (
        f"{oracle['resolved']}/{oracle['total']} ({oracle['pass_at_1']:.1%})"
        if oracle["status"] == "completed"
        else f"pending, {oracle['resolved']} known passes across {oracle['total']} tasks"
    )
    lines.extend([
        "", "## V0.3 heterogeneous Oracle", "",
        f"{oracle_pass}. The Oracle combines {', '.join(oracle['members'])}.",
        "", "## Repository pass rates and changes vs. deepseek-flash V0.3",
    ])
    for name, group in groups.items():
        diff = group["vs_deepseek_v03"]
        lines.extend([
            "", f"### {name}", "",
            *(f"- {repo} · {format_pass(stats)}" for repo, stats in group["repositories"].items()),
            f"- Compared {diff['compared']} tasks",
            f"- Added (+) · {', '.join(diff['+']) or '—'}",
            f"- Lost (−) · {', '.join(diff['-']) or '—'}",
        ])
    for title, key in (("FIX-022", "fix022_matrix"), ("Hard5", "hard5_matrix")):
        lines.extend([
            "", f"## {title} per-task outcomes", "",
            "| Instance | " + " | ".join(groups) + " |",
            "|---|" + "---|" * len(groups),
        ])
        for iid, row in report[key].items():
            lines.append(f"| {iid} | " + " | ".join(cell["status"] for cell in row.values()) + " |")
    return "\n".join(lines) + "\n"


def write_report(args: argparse.Namespace, ids: set[str]) -> None:
    report = build_report(args, ids)
    args.output_root.mkdir(parents=True, exist_ok=True)
    write_json(args.output_root / "report.json", report)
    atomic_write(args.output_root / "report.md", report_markdown(report))
    for name, group in report["groups"].items():
        print(f"{name} {group['status']}: {format_pass(group['overall'])}")
    oracle = report["v03_oracle"]
    print(f"V0.3 Oracle {oracle['status']}: {oracle['resolved']}/{oracle['total']} known passes")


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, choices=("hard5", "glm50", "qwen50", "report", "all"))
    parser.add_argument("--output-root", type=Path, default=ROOT / "runs/week4/day6")
    parser.add_argument("--dataset", type=Path, default=ROOT / "data/swebench_verified_50.jsonl")
    parser.add_argument("--sha256-file", type=Path, default=ROOT / "data/swebench_verified_50.sha256")
    parser.add_argument("--old-dataset", type=Path, default=ROOT / "data/swebench_verified_30.jsonl")
    parser.add_argument(
        "--deepseek-v03", type=Path, default=ROOT / "runs/week4/day3/v03-reasoning-20261201-194301",
    )
    parser.add_argument(
        "--deepseek-v04", type=Path, default=ROOT / "runs/week4/day3/v04-preflight-20261202-090116",
    )
    parser.add_argument("--gen-workers", type=positive_int, default=4)
    parser.add_argument("--score-workers", type=positive_int, default=6)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    args.output_root = args.output_root.resolve()
    args.dataset = args.dataset.resolve()
    groups = [group for group in GROUPS if args.stage in {"all", group.stage}]
    keys = log_api_keys(dict(os.environ))
    try:
        if groups or args.dry_run:
            env = load_environment(ROOT / ".env")
            keys = log_api_keys(env)
        if args.dry_run and not groups:
            print_plan(args, [], keys)
            return 0
        checksum = expected_sha256(args.sha256_file) if groups else None
        if groups:
            verify_dataset(args.dataset, checksum)
        ids = dataset_ids(args.dataset)
        if not groups:
            write_report(args, ids)
            return 0
        selection = hard5_content(args.dataset) if args.stage in {"hard5", "all"} else None

        def make_plans():
            return [
                (group, build_steps(args, group, set(HARD5_IDS) if group.stage == "hard5" else ids))
                for group in groups
            ]

        if args.dry_run:
            print_plan(args, make_plans(), keys)
            return 0
        failed = False
        with output_lock(args.output_root):
            plans = make_plans()
            if any(not step.complete for _, steps in plans for step in steps):
                subprocess.run(
                    DOCKER_CHECK, cwd=ROOT, env=env, check=True, timeout=30,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            if selection is not None:
                atomic_write(args.output_root / "hard5.jsonl", selection)
            for group, steps in plans:
                try:
                    group_ids = set(HARD5_IDS) if group.stage == "hard5" else ids
                    execute_group(args, group, steps, env, checksum, group_ids)
                except (OSError, RuntimeError, ValueError) as exc:
                    print(redact_api_keys(f"{group.name}: {exc}", keys), file=sys.stderr)
                    failed = True
            if args.stage == "all":
                write_report(args, ids)
        return int(failed)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(redact_api_keys(f"Day 6: {exc}", keys), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
