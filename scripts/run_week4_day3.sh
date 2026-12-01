#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
python=.venv/bin/python
week=runs/week4
root="$week/day3"
baseline="$week/v01-baseline-50"
dataset=data/swebench_verified_50.jsonl
controls="$week/day1/controls-50.json"
mkdir -p "$root"

if [[ "${1:-}" != --locked ]]; then
    exec "$python" - "$root" "$PWD/scripts/run_week4_day3.sh" <<'PY'
import fcntl
import os
import sys
from pathlib import Path

root = Path(sys.argv[1])
fd = os.open(root / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    raise SystemExit("Week 4 Day 3 is already running") from None
os.set_inheritable(fd, True)
os.execl("/bin/bash", "bash", sys.argv[2], "--locked")
PY
fi

stage() { printf '[%s] %s\n' "$(TZ=Asia/Shanghai date '+%F %T %Z')" "$*"; }
cleanup() {
    local rc=$?
    rm -f -- "$root/run.pid"
    if (( rc != 0 )); then stage "FAILED exit=$rc"; fi
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
printf '%s\n' "$$" > "$root/run.pid"
verify_dataset() { (cd data && shasum -a 256 -c swebench_verified_50.sha256); }
verify_dataset
test -s "$controls"
test -s "$baseline/score/summary.json"

set -a
source .env
set +a
export DOCKER_CONTEXT=win-docker PYTHONUNBUFFERED=1 LLM_MODEL=deepseek-flash LLM_TEMPERATURE=0
export HARNESS_KEEP_RECENT_OBSERVATIONS=0 HARNESS_MASK_THRESHOLD_CHARS=600
export LLM_INPUT_COST_PER_1M_CNY=2 LLM_CACHED_INPUT_COST_PER_1M_CNY=0.2 LLM_OUTPUT_COST_PER_1M_CNY=2
unset LLM_INPUT_COST_PER_1M_USD LLM_CACHED_INPUT_COST_PER_1M_USD LLM_OUTPUT_COST_PER_1M_USD
docker info --format '{{.Architecture}}' >/dev/null

run_or_resume() {
    local dest=$1
    shift
    if [[ -f "$dest/inputs.json" ]]; then
        "$@" --resume
    else
        "$@"
    fi
}

run_profile() {
    local profile=$1 thinking=$2 tokens=$3
    shift 3
    local agent="$root/$profile" score="$root/$profile-score"
    local opts=(--dataset "$dataset" --workers 4 --max-steps 40 --max-cost 0.50
        --thinking "$thinking" --pipefail --with-loop-recovery --output-dir "$agent")
    local grade=("$python" scripts/run_swebench_eval.py --dataset "$dataset" --mode predictions
        --predictions "$agent/predictions.jsonl" --workers 6 --timeout 600 --docker-timeout 30
        --network none --output-dir "$score")
    if [[ -f "$score/.done" ]]; then return; fi
    stage "GENERATING $profile model=$LLM_MODEL thinking=$thinking max_tokens=$tokens"
    export LLM_MAX_TOKENS=$tokens
    local generate=("$python" scripts/run_agent_batch.py "${opts[@]}" "$@")
    if ! run_or_resume "$agent" "${generate[@]}" >>"$root/$profile-generation.log" 2>&1; then
        [[ -f "$agent/inputs.json" ]]
        stage "Retrying $profile generation"
        "${generate[@]}" --resume >>"$root/$profile-generation.log" 2>&1
    fi
    verify_dataset
    stage "SCORING $profile offline with 6 workers"
    if ! run_or_resume "$score" "${grade[@]}" >>"$root/$profile-scoring.log" 2>&1; then
        [[ -f "$score/inputs.json" ]]
        stage "Retrying $profile official scoring"
        "${grade[@]}" --resume >>"$root/$profile-scoring.log" 2>&1
    fi
    touch "$score/.done"
}

run_profile v02-core disabled 4096
run_profile v03-reasoning enabled 16384 --with-repomap-tool --with-compaction --compaction-tokens 65000
verify_dataset
"$python" scripts/compare_harness_runs.py --dataset "$dataset" --noise-audit "$controls" \
    --baseline "$baseline/agent" "$baseline/score/summary.json" \
    --variant "$root/v02-core" "$root/v02-core-score/summary.json" \
    --variant "$root/v03-reasoning" "$root/v03-reasoning-score/summary.json" \
    --input-price 2 --cached-price 0.2 --output-price 2 --currency CNY --output "$root/comparison.json"
"$python" - "$controls" "$root/comparison.json" <<'PY'
import json
import sys
from pathlib import Path

from harness.eval.artifacts import write_json

controls, output = map(Path, sys.argv[1:])
audit = json.loads(controls.read_text())
retained = {row["instance_id"] for row in audit["instances"] if row["wave"] == "retained"}
report = json.loads(output.read_text())
labels = {
    "baseline": "V0.1 Settings on d68fb01 (36 steps, mask5/600, thinking=off)",
    "v02-core": "V0.2 Core (40 steps, full prefix, pipefail, loop recovery, thinking=off)",
    "v03-reasoning": "V0.3 Reasoning (V0.2 + thinking, on-demand RepoMap, 65K compaction)",
}
for key, run in {"baseline": report["baseline"], **report["variants"]}.items():
    if run["clean_infra_failures"] or run["noise_infra_failures"] or run["total"] != audit["total"]:
        raise SystemExit(f"{key} official scoring is incomplete")
    run["profile"] = labels[key]
    run["cohorts"] = {}
    for name, old in (("retained_week3", True), ("new_week4", False)):
        scores = [row for row in run["instances"] if (row["instance_id"] in retained) == old]
        run["cohorts"][name] = {"total": len(scores), "resolved": sum(row["resolved"] for row in scores)}
report["dataset_sha256"] = audit["sha256"]
write_json(output, report)
PY
stage "COMPLETED official V0.2/V0.3 scoring and comparison"
