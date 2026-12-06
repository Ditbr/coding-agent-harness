#!/usr/bin/env python3
"""Benchmark local repository operations against reproducible synthetic inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import tempfile
import time
import tracemalloc
from pathlib import Path

from harness.events.schema import Event, EventType
from harness.events.stream import EventStream, JsonlTrajectoryLogger
from harness.repomap.mapper import RepoMapper
from harness.runtime.local import LocalWorkspaceRuntime

RARE_SYMBOL = "synthetic_rare_marker"
COLD_QUERY = "Component00000 compose00000"
WARM_QUERY = "Component00001 compose00001"
EVENT_COUNT = 10_000


def module_path(index: int) -> Path:
    group = index // 25
    return Path(f"package_{group // 20:02d}", f"group_{group:03d}", f"module_{index:05d}.py")


def populate(root: Path, num_files: int, seed: int) -> list[str]:
    rng = random.Random(seed)
    expected = []
    for index in range(num_files):
        relative = module_path(index)
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        previous = (index - 1) % num_files
        module = ".".join(module_path(previous).with_suffix("").parts)
        lines = [
            f"from {module} import Component{previous:05d}",
            "",
            f"class Component{index:05d}:",
            f"    def compute{index:05d}(self, value: int) -> int:",
            f"        return value + {rng.randrange(10_000)}",
            "",
            f"def compose{index:05d}(value: int) -> int:",
            f"    return Component{previous:05d}().compute{previous:05d}(value)",
        ]
        lines.extend(f"# Synthetic fixture value {rng.getrandbits(64):016x}"
                     for _ in range(rng.randrange(8, 64)))
        if index % 997 == 0:
            lines.append(f"{RARE_SYMBOL} = {index}")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        expected.append(relative.as_posix())

    for name in ("__pycache__", ".pytest_cache"):
        ignored = root / module_path(0).parent / name
        ignored.mkdir()
        (ignored / "ignored.py").write_text(f"{RARE_SYMBOL} = -1\n", encoding="utf-8")
    outside = root.parent / "outside.py"
    outside.write_text(f"{RARE_SYMBOL} = -2\n", encoding="utf-8")
    (root / "internal.py").symlink_to(module_path(num_files - 1))
    (root / "external.py").symlink_to(outside)
    (root / "external_dir").symlink_to(root.parent, target_is_directory=True)
    return sorted([*expected, "internal.py"])


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def write_events(path: Path) -> int:
    path.unlink(missing_ok=True)
    stream = EventStream()
    logger = JsonlTrajectoryLogger(path)
    stream.subscribe(logger)
    try:
        for step in range(EVENT_COUNT):
            stream.publish(Event(
                "synthetic-run", "synthetic-instance", step, EventType.TASK_STARTED,
                payload={"message": "合成事件", "value": step % 97},
                timestamp="2026-01-01T00:00:00+00:00",
            ))
        return len(stream)
    finally:
        close = getattr(logger, "close", None)
        if close is not None:
            close()


def percentile_95(samples: list[float]) -> float:
    ordered = sorted(samples)
    # Linear interpolation also yields the single sample when runs=1.
    index = (len(ordered) - 1) * 0.95
    lower = int(index)
    return ordered[lower] + (index - lower) * (ordered[min(lower + 1, len(ordered) - 1)] - ordered[lower])


def run_benchmark(num_files: int, runs: int, seed: int) -> dict:
    # Import optional libraries outside the timed cold mapper runs.
    import networkx  # noqa: F401
    import scipy.sparse  # noqa: F401
    import tree_sitter  # noqa: F401
    import tree_sitter_python  # noqa: F401

    with tempfile.TemporaryDirectory(prefix="harness-perf-") as directory:
        tmp = Path(directory)
        root = tmp / "repo"
        expected_files = populate(root, num_files, seed)
        runtime = LocalWorkspaceRuntime(root)
        trajectory = tmp / "trajectory.jsonl"

        def check_list(result):
            if sorted(result) != expected_files:
                raise ValueError("Unexpected workspace file list")
            return {"file_count": len(result), "sha256": digest(result)}

        def check_search(result):
            total, counts, excerpts = result
            expected = {module_path(i).as_posix(): 1 for i in range(0, num_files, 997)}
            if (num_files - 1) % 997 == 0:
                expected["internal.py"] = 1
            if total != len(expected) or counts != expected:
                raise ValueError("Unexpected synthetic search matches")
            return {
                "hit_count": total,
                "file_count": len(counts),
                "sha256": digest([total, list(counts.items()), list(excerpts.items())]),
            }

        def check_map(result):
            return {"line_count": len(result.splitlines()), "sha256": digest(result)}

        def check_events(count):
            raw = trajectory.read_bytes()
            lines = raw.splitlines()
            tail = json.loads(lines[-1])
            if (count != EVENT_COUNT or len(lines) != EVENT_COUNT
                    or tail["step"] != EVENT_COUNT - 1 or tail["run_id"] != "synthetic-run"):
                raise ValueError("Unexpected synthetic trajectory output")
            return {
                "line_count": len(lines), "tail_step": tail["step"],
                "sha256": hashlib.sha256(raw).hexdigest(),
            }

        def prepare_warm():
            mapper = RepoMapper(runtime)
            mapper.build_ranked_map(query=COLD_QUERY, max_tokens=1500)
            return lambda: mapper.build_ranked_map(query=WARM_QUERY, max_tokens=1500)

        workloads = [
            ("workspace_list", lambda: lambda: runtime.list_files("."), check_list),
            ("search_code", lambda: lambda: runtime.search(RARE_SYMBOL, ".", "*.py", 50), check_search),
            ("repomap_ast", lambda: lambda: RepoMapper(runtime).build_map(max_tokens=1500), check_map),
            ("repomap_ranked_cold",
             lambda: lambda: RepoMapper(runtime).build_ranked_map(query=COLD_QUERY, max_tokens=1500),
             check_map),
            ("repomap_ranked_warm", prepare_warm, check_map),
            ("event_stream_jsonl", lambda: lambda: write_events(trajectory), check_events),
        ]
        results = {}
        for name, prepare, check in workloads:
            samples = []
            summaries = []
            for _ in range(runs):
                operation = prepare()
                start = time.perf_counter_ns()
                result = operation()
                samples.append((time.perf_counter_ns() - start) / 1_000_000)
                summaries.append(check(result))

            operation = prepare()
            tracemalloc.start()
            try:
                result = operation()
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            summaries.append(check(result))
            if any(summary != summaries[0] for summary in summaries[1:]):
                raise ValueError(f"Inconsistent output across runs for {name}")
            results[name] = {
                "p50_ms": statistics.median(samples), "p95_ms": percentile_95(samples),
                "min_ms": min(samples), "max_ms": max(samples), "samples_ms": samples,
                "peak_memory_mb": peak / 1024**2, "output": summaries[0],
            }
            print(f"{name} P50 {results[name]['p50_ms']:.2f} ms", flush=True)
        return {"num_files": num_files, "runs": runs, "seed": seed, "workloads": results}


def compare(report: dict, baseline: dict) -> dict:
    for key in ("num_files", "runs", "seed"):
        if report[key] != baseline[key]:
            raise ValueError(f"Baseline {key} differs")
    if report["workloads"].keys() != baseline["workloads"].keys():
        raise ValueError("Baseline workloads differ")
    comparisons = {}
    for name, after in report["workloads"].items():
        before = baseline["workloads"][name]
        comparisons[name] = {"output_matches": before["output"] == after["output"]}
        for metric in ("p50", "p95"):
            comparisons[name][metric] = {
                "before_ms": before[f"{metric}_ms"], "after_ms": after[f"{metric}_ms"],
                "speedup": before[f"{metric}_ms"] / after[f"{metric}_ms"],
            }
    return comparisons


def render_markdown(report: dict) -> str:
    lines = [
        "# Synthetic large repository benchmark", "",
        f"{report['num_files']:,} generated Python files, {report['runs']} runs, seed {report['seed']}.",
        ("Latency uses untraced runs and a linearly interpolated P95. Peak memory (MiB) "
        "uses a separate tracemalloc run. Warm setup and output verification are excluded."), "",
        "| Workload | P50 ms | P95 ms | Min ms | Max ms | Peak MiB | Output summary |",
        "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for name, row in report["workloads"].items():
        summary = ", ".join(f"{key}={value}" for key, value in row["output"].items())
        lines.append(
            f"| {name} | {row['p50_ms']:.2f} | {row['p95_ms']:.2f} | {row['min_ms']:.2f} | "
            f"{row['max_ms']:.2f} | {row['peak_memory_mb']:.2f} | {summary} |"
        )
    if "comparison" in report:
        lines.extend([
            "", "## Before/After", "",
            ("| Workload | Before P50 ms | After P50 ms | P50 speedup | Before P95 ms | "
            "After P95 ms | P95 speedup | Output |"),
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
        ])
        for name, row in report["comparison"].items():
            p50, p95 = row["p50"], row["p95"]
            status = "PASS" if row["output_matches"] else "FAIL"
            lines.append(
                f"| {name} | {p50['before_ms']:.2f} | {p50['after_ms']:.2f} | "
                f"{p50['speedup']:.2f}x | {p95['before_ms']:.2f} | {p95['after_ms']:.2f} | "
                f"{p95['speedup']:.2f}x | {status} |"
            )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--num-files", type=int, default=10_000)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out-dir", type=Path, default=Path("runs/week7/perf-benchmark"))
    parser.add_argument("--compare-baseline", type=Path)
    args = parser.parse_args()
    if args.num_files < 1 or args.runs < 1:
        parser.error("--num-files and --runs must both be positive")
    try:
        report = run_benchmark(args.num_files, args.runs, args.seed)
        if args.compare_baseline:
            baseline = json.loads(args.compare_baseline.read_text(encoding="utf-8"))
            report["comparison"] = compare(report, baseline)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "benchmark_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8",
    )
    (args.out_dir / "benchmark_report.md").write_text(render_markdown(report), encoding="utf-8")
    return int(any(not row["output_matches"] for row in report.get("comparison", {}).values()))


if __name__ == "__main__":
    raise SystemExit(main())
