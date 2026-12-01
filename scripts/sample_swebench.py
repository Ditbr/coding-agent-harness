"""Generate the frozen Week 1 subsets from a pinned SWE-bench Verified revision."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import tempfile
import urllib.request
from collections import Counter
from pathlib import Path

DATASET = "SWE-bench/SWE-bench_Verified"
REVISION = "78f471bf655a3137b2e8a75af1501690ec009ec3"
PARQUET_SHA256 = "030cfd7f2a704c4c0226e7f104c725a3b41230b1d3517f9c915ad7ea5be3fa25"
SEED = 20261126
REPOS = (
    "django/django",
    "matplotlib/matplotlib",
    "psf/requests",
    "pytest-dev/pytest",
    "scikit-learn/scikit-learn",
    "sympy/sympy",
)
DIFFICULTIES = (
    "<15 min fix", "15 min - 1 hour", "1-4 hours", "<15 min fix", "15 min - 1 hour",
)
ROOT = Path(__file__).resolve().parents[1]
WEEK4_SEED = 20261201
WEEK4_REPOS = tuple(repo for repo in REPOS if repo != "psf/requests") + (
    "astropy/astropy", "sphinx-doc/sphinx", "pydata/xarray",
)
NETWORK_HINT = re.compile(
    r"https?://(?:[\w-]+\.)*(?:httpbin\.org|figshare\.com|zenodo\.org)"
    r"|\b(?:requires?_internet|remote_data|download_file|urlopen|internet access)\b",
    re.IGNORECASE,
)
SECURITY_HINT = re.compile(
    r"\b(?:CVE-\d+|vulnerabilit\w*|exploit\w*|path traversal|"
    r"command injection|arbitrary code execution|credential leak\w*)\b",
    re.IGNORECASE,
)


def sample(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    rng = random.Random(SEED)
    selected = []
    smoke = []
    for repo in REPOS:
        pool = sorted(
            (row for row in rows if row["repo"] == repo),
            key=lambda row: row["instance_id"],
        )
        rng.shuffle(pool)
        env_counts = Counter((row["version"], row["environment_setup_commit"]) for row in pool)
        used_envs: Counter = Counter()
        chosen = []
        for difficulty in DIFFICULTIES:
            candidates = [row for row in pool if row["difficulty"] == difficulty] or pool
            row = max(
                candidates,
                key=lambda row: (
                    used_envs[row["version"], row["environment_setup_commit"]],
                    env_counts[row["version"], row["environment_setup_commit"]],
                ),
            )
            used_envs[row["version"], row["environment_setup_commit"]] += 1
            pool.remove(row)
            chosen.append(row)
        selected.extend(chosen)
        # The historical Requests suite depends on the public httpbin service,
        # whose TLS and rate limits can change the outcome of smoke controls.
        if repo != "psf/requests":
            smoke.append(min(chosen, key=lambda row: (
                row["difficulty"] != DIFFICULTIES[0],
                len(row["PASS_TO_PASS"]) + len(row["FAIL_TO_PASS"]),
            )))
    return selected, smoke


def network_hint(row: dict) -> bool:
    return bool(NETWORK_HINT.search(
        row["problem_statement"] + str(row["FAIL_TO_PASS"]) + str(row["PASS_TO_PASS"]),
    ))


def requires_security_review(row: dict) -> bool:
    statement = row["problem_statement"]
    return bool(SECURITY_HINT.search(statement) or re.search(
        r"\b(?:csrf|xss|cross.site scripting|authentication bypass|view permission|view.only)\b",
        statement, re.IGNORECASE,
    ))


def sample_week4(
    rows: list[dict], baseline: list[dict], audit: dict,
) -> tuple[list[dict], list[dict]]:
    baseline_ids = {row["instance_id"] for row in baseline}
    audited = {row["instance_id"]: row for row in audit["instances"]}
    excluded = set(audit["external_noise_ids"])
    if len(baseline) != 30 or len(baseline_ids) != 30 or audited.keys() != baseline_ids or (
        len(excluded) != 4 or excluded != {
            iid for iid, row in audited.items() if row["observed_external_noise"]
        }
    ):
        raise ValueError("Expected the frozen 30 and its four documented external-noise exclusions")
    retained = [row for row in baseline if row["instance_id"] not in excluded]
    retained_ids = {row["instance_id"] for row in retained}
    if not all(audited[iid]["default_controls_ok"] for iid in retained_ids):
        raise ValueError("Every retained case must have passed the Week 3 controls")

    rng = random.Random(WEEK4_SEED)
    additions = []
    reserves = []
    for repo in WEEK4_REPOS:
        pool = sorted((
            row for row in rows if row["repo"] == repo and row["instance_id"] not in baseline_ids
            and not SECURITY_HINT.search(row["problem_statement"])
        ), key=lambda row: row["instance_id"])
        rng.shuffle(pool)
        pool.sort(key=network_hint)
        for difficulty in DIFFICULTIES[:3]:
            if not pool:
                raise ValueError(f"Not enough cases for {repo}")
            choice = min(range(len(pool)), key=lambda idx: (
                network_hint(pool[idx]),
                pool[idx]["difficulty"] != difficulty,
            ))
            additions.append(pool.pop(choice))
        reserves.extend(pool)
    selected = [*retained, *additions]
    if any(requires_security_review(row) for row in selected):
        raise ValueError("An initial Week 4 case falls outside the functional benchmark scope")
    return selected, [row for row in reserves if not requires_security_review(row)]


def jsonl(rows: list[dict]) -> str:
    return "".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        for row in rows
    )


def main() -> None:
    from pyarrow.parquet import read_table

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parquet", type=Path, help="Local copy of the pinned source Parquet")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--week4", action="store_true", help="Generate the Week 4 candidate and reserve pools")
    parser.add_argument("--baseline", type=Path, default=ROOT / "data/swebench_verified_30.jsonl")
    parser.add_argument("--noise-audit", type=Path, default=ROOT / "runs/week3/day1/controls-audit.json")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        source = args.parquet
        if source is None:
            source = Path(tmp) / "verified.parquet"
            url = (
                f"https://huggingface.co/datasets/{DATASET}/resolve/{REVISION}"
                "/data/test-00000-of-00001.parquet"
            )
            with urllib.request.urlopen(url, timeout=60) as response:
                source.write_bytes(response.read())
        with source.open("rb") as fh:
            digest = hashlib.file_digest(fh, "sha256").hexdigest()
        if digest != PARQUET_SHA256:
            parser.error("Source checksum differs from the pinned SWE-bench Verified Parquet")
        rows = read_table(source).to_pylist()
    if len(rows) != 500 or len({row["instance_id"] for row in rows}) != 500:
        parser.error("Expected 500 distinct SWE-bench Verified instances")
    if args.week4:
        try:
            baseline = [json.loads(line) for line in args.baseline.read_text().splitlines()]
            original, reserves = sample_week4(rows, baseline, json.loads(args.noise_audit.read_text()))
        except (OSError, KeyError, ValueError) as exc:
            parser.error(str(exc))
        subsets = (("initial-50.jsonl", original), ("reserves.jsonl", reserves))
    else:
        baseline, smoke = sample(rows)
        subsets = (("swebench_verified_30.jsonl", baseline), ("smoke_5.jsonl", smoke))
    directory = args.output_dir or (ROOT / ("runs/week4/day1" if args.week4 else "data"))
    outputs = {directory / name: jsonl(subset) for name, subset in subsets}
    for path, content in outputs.items():
        if path.exists() and path.read_text(encoding="utf-8") != content:
            parser.error(f"{path} is frozen and differs from this sample")
    directory.mkdir(parents=True, exist_ok=True)
    for path, content in outputs.items():
        if not path.exists():
            path.write_text(content, encoding="utf-8")
        print(path)


if __name__ == "__main__":
    main()
