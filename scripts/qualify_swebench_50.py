"""Run offline controls in deterministic waves before freezing the Week 4 cohort."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

from audit_swebench_controls import observed_empty_failures
from sample_swebench import (
    PARQUET_SHA256,
    REVISION,
    ROOT,
    WEEK4_SEED,
    jsonl,
    requires_security_review,
)

from harness.eval.artifacts import atomic_write, write_json
from harness.eval.runner import EVALUATION_INTERRUPTED, read_jsonl

SCRIPTS = Path(__file__).resolve().parent
TOTAL = 50
RETAINED = 26


def frozen_write(path: Path, content: str) -> None:
    if path.is_file():
        if path.read_text(encoding="utf-8") != content:
            raise ValueError(f"Existing frozen content differs: {path}")
        return
    atomic_write(path, content)


def control_results(batch: list[dict], path: Path, mode: str) -> dict[str, dict]:
    report = json.loads(path.read_text())
    rows = {row["instance_id"]: row for row in report["instances"]}
    expected = {row["instance_id"] for row in batch}
    if (report["mode"] != mode or report["network"] != "none"
            or rows.keys() != expected or len(report["instances"]) != len(rows)):
        raise ValueError(f"Control does not match the offline {mode} cohort: {path}")
    return rows


def failures(gold: dict, empty: dict, empty_dir: Path) -> list[str]:
    problems = []
    if gold["status"] != "resolved" or gold["resolved"] is not True:
        problems.append("gold:" + gold["status"])
    log = empty_dir / (empty.get("log_dir") or "") / "test_output.txt"
    if empty["status"] != "unresolved" or empty["resolved"] is not False:
        problems.append("empty:" + empty["status"])
    elif not observed_empty_failures(empty, log):
        problems.append("empty:no_observed_target_failure")
    if (empty.get("pass_to_pass") or {}).get("failure"):
        problems.append("empty:existing_test_failures")
    if gold.get("network_failure_evidence") or empty.get("network_failure_evidence"):
        problems.append("network_failure_evidence")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, default=ROOT / "runs/week4/day1")
    parser.add_argument("--output", type=Path, default=ROOT / "data/swebench_verified_50.jsonl")
    parser.add_argument("--mirror", help="Pull images by digest via a registry mirror")
    parser.add_argument("--crane", type=Path, help="Resolve canonical Docker Hub digests for --mirror")
    parser.add_argument(
        "--replace-unavailable-images", action="store_true",
        help="Use recorded partial pulls and replace cases whose images failed to load",
    )
    parser.add_argument(
        "--prefer-recovered-images", action="store_true",
        help="Recheck restored official images before replacing their original cases",
    )
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--timeout", type=int, default=600)
    args = parser.parse_args()
    if args.mirror and args.crane is None:
        parser.error("--mirror requires --crane")
    if min(args.workers, args.timeout) < 1:
        parser.error("Workers and timeout must be positive")
    work = args.work_dir.resolve()
    initial = read_jsonl(work / "initial-50.jsonl")
    reserves = [
        row for row in read_jsonl(work / "reserves.jsonl")
        if not requires_security_review(row)
    ]
    used = {row["instance_id"] for row in initial}
    if len(initial) != TOTAL or len(used) != TOTAL or any(
        row["instance_id"] in used for row in reserves
    ) or len({row["instance_id"] for row in reserves}) != len(reserves):
        parser.error("Initial and reserve pools must be disjoint and have unique IDs")
    if any(requires_security_review(row) for row in initial):
        parser.error("Initial cohort contains a case outside the functional benchmark scope")
    env = {**os.environ, "DOCKER_CONTEXT": "win-docker"}
    outcomes = []

    def check(batch: list[dict], stem: str, dataset_name: str) -> list[dict]:
        dataset = work / dataset_name
        frozen_write(dataset, jsonl(batch))
        image_manifest = work / f"{stem}-images.json"
        image_ids = {row["instance_id"] for row in batch}
        images = json.loads(image_manifest.read_text()) if image_manifest.is_file() else {}
        if not images or (images.keys() != image_ids and not args.replace_unavailable_images):
            pull = [
                sys.executable, str(SCRIPTS / "pull_images.py"), "--dataset", str(dataset),
                "--platform", "linux/amd64", "--workers", "3", "--manifest-out", str(image_manifest),
            ]
            if args.mirror:
                pull.extend(["--mirror", args.mirror, "--crane", str(args.crane.resolve())])
            with (work / f"{stem}-images.log").open("a", encoding="utf-8") as log:
                subprocess.run(
                    pull, env=env, stdout=log, stderr=subprocess.STDOUT,
                    check=not args.replace_unavailable_images,
                )
            images = json.loads(image_manifest.read_text()) if image_manifest.is_file() else {}
        if not images or not images.keys() <= image_ids:
            raise ValueError(f"Image manifest does not contain any verified batch images: {image_manifest}")
        ready = [row for row in batch if row["instance_id"] in images]
        control_stem = stem
        if len(ready) != len(batch):
            control_stem = f"{stem}-ready"
            dataset = work / f"{control_stem}.jsonl"
            frozen_write(dataset, jsonl(ready))
        reports = {}
        for mode in ("gold", "empty"):
            directory = work / f"{control_stem}-{mode}"
            summary = directory / "summary.json"
            cached = control_results(ready, summary, mode) if summary.is_file() else {}
            if not cached or any(row["status"] in EVALUATION_INTERRUPTED for row in cached.values()):
                command = [
                    sys.executable, "-u", str(SCRIPTS / "run_swebench_eval.py"),
                    "--dataset", str(dataset), "--mode", mode, "--network", "none",
                    "--workers", str(args.workers), "--timeout", str(args.timeout),
                    "--docker-timeout", "30", "--output-dir", str(directory),
                ]
                print(f"{control_stem}: {mode} offline controls for {len(ready)} cases", flush=True)
                for attempt in range(2):
                    resume = (directory / "inputs.json").is_file()
                    with (work / f"{control_stem}-{mode}.log").open("a", encoding="utf-8") as log:
                        subprocess.run(
                            [*command, *(["--resume"] if resume else [])], env=env,
                            stdout=log, stderr=subprocess.STDOUT, check=False,
                        )
                    cached = control_results(ready, summary, mode)
                    if not any(row["status"] in EVALUATION_INTERRUPTED for row in cached.values()):
                        break
                    if mode == "empty" and attempt == 1:
                        print(f"{stem}: some Empty controls remain interrupted", flush=True)
            reports[mode] = cached

        result = []
        for row in batch:
            iid = row["instance_id"]
            if iid not in images:
                result.append({
                    "instance_id": iid, "wave": stem, "accepted": False,
                    "gold": "not_run", "empty": "not_run",
                    "reasons": ["image_unavailable"],
                    "image_manifest": image_manifest.name,
                })
                continue
            gold, empty = (reports[mode][iid] for mode in ("gold", "empty"))
            reasons = failures(gold, empty, work / f"{control_stem}-empty")
            result.append({
                "instance_id": iid, "wave": stem, "accepted": not reasons,
                "gold": gold["status"], "empty": empty["status"], "reasons": reasons,
                "reports": {mode: f"{control_stem}-{mode}/summary.json" for mode in reports},
            })
        outcomes.extend(result)
        write_json(work / "qualification-progress.json", outcomes)
        print(f"{stem}: {sum(row['accepted'] for row in result)}/{len(batch)} qualified", flush=True)
        return result

    cohort = initial.copy()
    pending = []
    for offset, batch, stem, name in (
        (0, initial[:RETAINED], "retained", "retained-26.jsonl"),
        (RETAINED, initial[RETAINED:], "new", "new-24.jsonl"),
    ):
        result = check(batch, stem, name)
        pending.extend(offset + i for i, row in enumerate(result) if not row["accepted"])

    if args.prefer_recovered_images and pending:
        archive = work / "recovered-originals.jsonl"
        rejected_images = {row["instance_id"] for row in outcomes if row["reasons"] == ["image_unavailable"]}
        if archive.is_file():
            recovered_ids = {row["instance_id"] for row in read_jsonl(archive)}
        else:
            names = set(subprocess.check_output(
                ["docker", "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"], env=env, text=True,
            ).splitlines())
            recovered_ids = {
                row["instance_id"] for row in cohort
                if row["instance_id"] in rejected_images and row["image"] in names
            }
        slots = [slot for slot in pending if cohort[slot]["instance_id"] in recovered_ids]
        if slots:
            result = check([cohort[i] for i in slots], "recovered", archive.name)
            passed = {i for i, row in zip(slots, result, strict=True) if row["accepted"]}
            pending = [slot for slot in pending if slot not in passed]

    wave = 0
    while pending:
        wave += 1
        batch = []
        for slot in pending:
            repo = cohort[slot]["repo"]
            available = [row for row in reserves if row["instance_id"] not in used]
            if not available:
                raise ValueError("Ran out of deterministic reserve candidates")
            counts = Counter(row["repo"] for idx, row in enumerate(cohort) if idx != slot)
            replacement = min(available, key=lambda row: (
                row["repo"] != repo, counts[row["repo"]] if row["repo"] != repo else 0,
            ))
            used.add(replacement["instance_id"])
            cohort[slot] = replacement
            batch.append(replacement)
        stem = f"replacement-{wave:02}"
        result = check(batch, stem, stem + ".jsonl")
        pending = [slot for slot, row in zip(pending, result, strict=True) if not row["accepted"]]

    output = args.output.resolve()
    content = jsonl(cohort)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    output.parent.mkdir(parents=True, exist_ok=True)
    frozen_write(output, content)
    frozen_write(output.with_suffix(".sha256"), f"{digest}  {output.name}\n")
    accepted = {row["instance_id"]: row for row in outcomes if row["accepted"]}
    final_instances = [accepted[row["instance_id"]] for row in cohort]
    write_json(work / "controls-50.json", {
        "dataset": str(output.relative_to(ROOT)) if output.is_relative_to(ROOT) else str(output),
        "sha256": digest, "source_revision": REVISION, "source_parquet_sha256": PARQUET_SHA256,
        "seed": WEEK4_SEED, "network": "none", "total": TOTAL,
        "gold_resolved": TOTAL, "empty_resolved": 0, "external_noise_ids": [],
        "timeouts": 0, "retained_week3": len({row["instance_id"] for row in cohort}
                                              & {row["instance_id"] for row in initial[:RETAINED]}),
        "repositories": dict(sorted(Counter(row["repo"] for row in cohort).items())),
        "instances": final_instances, "rejected": [
            row for row in outcomes if not row["accepted"] and row["instance_id"] not in accepted
        ],
        "recovered": [
            row for row in outcomes if row["accepted"] and row["wave"] == "recovered"
        ],
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
