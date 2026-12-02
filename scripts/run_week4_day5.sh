#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
python=.venv/bin/python
archive=runs/week4/day5
qualification_root="$archive/zero-leakage"
root="$qualification_root"
mode_arg="${1:-}"
if [[ "$mode_arg" == --locked ]]; then mode_arg="${2:-}"; fi
if [[ "$mode_arg" == --preflight-first ]]; then root="$archive/zero-leakage-preflight-first"; fi
day3=runs/week4/day3
dataset=data/swebench_verified_50.jsonl
fullprefix="$day3/v03-reasoning-20261201-194301/agent"
preflight="$day3/v04-preflight-20261202-090116/agent"
mkdir -p "$root"
if [[ "${1:-}" != --locked ]]; then
    exec "$python" - "$root" "$PWD/scripts/run_week4_day5.sh" "$@" <<'PY'
import fcntl
import os
import sys
from pathlib import Path

fd = os.open(Path(sys.argv[1]) / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    raise SystemExit("Week 4 Day 5 is already running") from None
os.set_inheritable(fd, True)
os.execl("/bin/bash", "bash", sys.argv[2], "--locked", *sys.argv[3:])
PY
fi
shift
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != --replay-only && "$1" != --preflight-first ) ]]; then
    printf 'Usage: %s [--replay-only | --preflight-first]\n' "$0" >&2
    exit 2
fi
second_pool="$root/fullprefix-2"
second_score="$root/fullprefix-2-score"
if [[ -f "$archive/fullprefix-2/.done" ]]; then
    second_pool="$archive/fullprefix-2"
    if [[ -f "$archive/fullprefix-2-score/.done" ]]; then
        second_score="$archive/fullprefix-2-score"
    fi
elif [[ -n "$mode_arg" ]]; then
    printf 'Archived fullprefix-2 pool is required for replay\n' >&2
    exit 1
fi

stage() { printf '[%s] %s\n' "$(TZ=Asia/Shanghai date '+%F %T %Z')" "$*"; }
cleanup() {
    local rc=$?
    printf '%s\n' "$rc" > "$root/exit-code"
    rm -f -- "$root/run.pid"
    if (( rc != 0 )); then stage "FAILED exit=$rc"; fi
}
trap cleanup EXIT
printf '%s\n' "$$" > "$root/run.pid"
set -a
source .env
set +a
export DOCKER_CONTEXT=win-docker PYTHONUNBUFFERED=1 LLM_MODEL=deepseek-flash
export LLM_MAX_TOKENS=16384 HARNESS_KEEP_RECENT_OBSERVATIONS=0 HARNESS_MASK_THRESHOLD_CHARS=600
export LLM_INPUT_COST_PER_1M_CNY=2 LLM_CACHED_INPUT_COST_PER_1M_CNY=0.2 LLM_OUTPUT_COST_PER_1M_CNY=2
unset LLM_INPUT_COST_PER_1M_USD LLM_CACHED_INPUT_COST_PER_1M_USD LLM_OUTPUT_COST_PER_1M_USD
verify_dataset() { (cd data && shasum -a 256 -c swebench_verified_50.sha256); }
verify_dataset
docker --context win-docker info --format '{{.OSType}}/{{.Architecture}}'
test -s "$fullprefix/predictions.jsonl"
test -s "$preflight/predictions.jsonl"

run_batch() {
    local dest=$1
    shift
    if [[ -f "$dest/inputs.json" ]]; then
        "$@" --resume
    elif "$@"; then
        return
    else
        [[ -f "$dest/inputs.json" ]] && "$@" --resume
    fi
}

if [[ "$mode_arg" == --preflight-first ]]; then
    stage "REUSING issue-only reproducers for preflight-first comparison"
    test -s "$qualification_root/reproducers.json"
    test -s "$qualification_root/qualification-summary.json"
fi
stage "ENSURING issue-only reproducers and fullprefix-2 are available"
(
    if [[ ! -s "$qualification_root/reproducers.json" ]]; then
        "$python" scripts/prepare_week4_reproducers.py --dataset "$dataset" --output-dir "$qualification_root"
    fi
) >>"$root/qualification.log" 2>&1 &
qualification_pid=$!

(
    if [[ ! -f "$second_pool/.done" ]]; then
        out="$second_pool"
        LLM_TEMPERATURE=0.4 run_batch "$out" "$python" scripts/run_agent_batch.py --dataset "$dataset" \
            --output-dir "$out" --workers 4 --max-steps 40 --max-cost 0.50 --thinking enabled --pipefail \
            --with-loop-recovery --with-repomap-tool --with-compaction --compaction-tokens 65000
        touch "$out/.done"
    fi
) >>"$root/generation.log" 2>&1 &
generation_pid=$!

rc=0
wait "$qualification_pid" || rc=$?
wait "$generation_pid" || rc=$?
(( rc == 0 )) || exit "$rc"
verify_dataset

dest="$second_score"
if [[ ! -f "$dest/.done" ]]; then
    stage "SCORING the newly sampled fullprefix-2 pool offline"
    run_batch "$dest" "$python" scripts/run_swebench_eval.py --dataset "$dataset" --mode predictions \
        --predictions "$second_pool/predictions.jsonl" --output-dir "$dest" --workers 6 \
        --network none --timeout 600 --docker-timeout 30 >>"$root/fullprefix-2-scoring.log" 2>&1
    touch "$dest/.done"
fi

for mode in fixed early; do
    if [[ ! -d "$root/$mode/selection" ]]; then
        stage "VERIFYING $mode using three archived pools"
        select=("$python" scripts/run_best_of_k.py --dataset "$dataset" --reproducers "$qualification_root/reproducers.json"
            --output-dir "$root/$mode" --verify-workers 6 --timeout 300 --llm-reviewer --resume
            --archived-pools "$fullprefix" "$second_pool" "$preflight")
        if [[ "$mode" == early ]]; then select+=(--early-exit); fi
        if [[ "$mode_arg" == --preflight-first ]]; then select+=(--preflight-first); fi
        "${select[@]}" >>"$root/$mode-verification.log" 2>&1
    fi
    dest="$root/$mode/score"
    if [[ ! -f "$dest/.done" ]]; then
        stage "SCORING $mode offline"
        run_batch "$dest" "$python" scripts/run_swebench_eval.py --dataset "$dataset" --mode predictions \
            --predictions "$root/$mode/selection/predictions.jsonl" --output-dir "$dest" --workers 6 \
            --network none --timeout 600 --docker-timeout 30 >>"$root/$mode-scoring.log" 2>&1
        touch "$dest/.done"
    fi
done

"$python" - "$root" "$fullprefix" "$preflight" "$second_score" "$qualification_root" <<'PY'
import json
import sys
from collections import Counter
from pathlib import Path

from harness.config import usd_to_cny_rate
from harness.eval.artifacts import write_json

root, fullprefix, preflight, second_score, qualification_root = map(Path, sys.argv[1:])
def read(path):
    return json.loads(path.read_text())

def results(root):
    score = read(root / "score/summary.json")
    return {row["instance_id"] for row in score["instances"] if row["resolved"]}

qualification = read(qualification_root / "qualification-summary.json")
report = {"reproducer_qualification": qualification["statuses"], "sampling_mode": "archived_replay"}
passed = {}
for mode in ("fixed", "early"):
    path = root / mode
    score = read(path / "score/summary.json")
    if score["total"] != qualification["total"] or score["network"] != "none" or score["clean_infra_failures"]:
        raise SystemExit(f"{mode} score is incomplete")
    sampling = read(path / "selection/sampling.json")
    decisions = read(path / "selection/decisions.json")
    tiers = Counter(
        next((candidate.get("tier") for candidate in row["candidates"]
              if candidate["candidate"] == row["selected"]), None)
        for row in decisions
    )
    passed[mode] = results(path)
    stopped = {row["instance_id"] for row in decisions if row["early_exit"]}
    report[mode] = {
        "resolved": score["resolved"], "total": score["total"], "pass_at_1": score["pass_at_1"],
        "selected_tiers": {str(key) if key is not None else "unselected": value for key, value in tiers.items()},
        "early_exits": len(stopped),
        "early_exit_true_positives": len(stopped & passed[mode]),
        "early_exit_false_positives": sorted(stopped - passed[mode]),
        "early_exit_precision": len(stopped & passed[mode]) / len(stopped) if stopped else None,
        "sampled": sampling["sampled"],
        "sample_cost_cny": round(sum(p["cost_usd"] for p in sampling["profiles"]) * usd_to_cny_rate(), 4),
        "profiles": sampling["profiles"],
    }

oracle = results(fullprefix.parent) | results(preflight.parent)
report["archived_two_pool_oracle"] = len(oracle)
second = read(second_score / "summary.json")
report["fullprefix_2_resolved"] = second["resolved"]
report["three_pool_oracle"] = len(oracle | {
    row["instance_id"] for row in second["instances"] if row["resolved"]
})
report["early_vs_fixed"] = {
    "new_passes": sorted(passed["early"] - passed["fixed"]),
    "lost_passes": sorted(passed["fixed"] - passed["early"]),
    "samples_saved": report["fixed"]["sampled"] - report["early"]["sampled"],
    "later_sample_savings_rate": (report["fixed"]["sampled"] - report["early"]["sampled"]) / (2 * qualification["total"]),
    "sample_cost_saved_cny": round(report["fixed"]["sample_cost_cny"] - report["early"]["sample_cost_cny"], 4),
}
write_json(root / "result.json", report)
PY
stage "COMPLETED V0.5 official scores and early-exit replay"
