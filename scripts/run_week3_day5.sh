#!/bin/bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
python=.venv/bin/python
root=runs/week3
day="$root/day5"
out="$day/explorer-30"
audit="$root/day1/controls-audit.json"

mkdir -p "$day"
if [[ "${1:-}" != "--locked" ]]; then
    exec "$python" - "$day" "scripts/run_week3_day5.sh" <<'PYLOCK'
import fcntl
import os
import sys
from pathlib import Path

day = Path(sys.argv[1])
if (day / ".done").is_file():
    raise SystemExit(0)
fd = os.open(day / ".lock", os.O_CREAT | os.O_RDWR, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    raise SystemExit(0) from None
os.set_inheritable(fd, True)
os.execl("/bin/bash", "bash", sys.argv[2], "--locked")
PYLOCK
fi
[[ ! -f "$day/.done" ]] || exit 0

set -a
source .env
set +a
export DOCKER_CONTEXT=win-docker PYTHONUNBUFFERED=1
export LLM_MAX_TOKENS=16384 HARNESS_KEEP_RECENT_OBSERVATIONS=0 HARNESS_MASK_THRESHOLD_CHARS=3000
unset LLM_INPUT_COST_PER_1M_USD LLM_CACHED_INPUT_COST_PER_1M_USD LLM_OUTPUT_COST_PER_1M_USD
export LLM_INPUT_COST_PER_1M_CNY=2 LLM_CACHED_INPUT_COST_PER_1M_CNY=0.2 LLM_OUTPUT_COST_PER_1M_CNY=2

stage() { printf '[%s] %s\n' "$(date '+%F %T %Z')" "$*"; }
resume() {
    local dest=$1
    shift
    if [[ -f "$dest/inputs.json" ]]; then
        "$@" --resume || "$@" --resume
    else
        "$@" || "$@" --resume
    fi
}
score() {
    local dataset=$1 predictions=$2 dest=$3
    resume "$dest" "$python" scripts/run_swebench_eval.py --dataset "$dataset" --mode predictions \
        --predictions "$predictions" --workers 4 --timeout 300 --docker-timeout 30 \
        --noise-audit "$audit" --output-dir "$dest"
}

printf '%s\n' "$$" > "$day/run.pid"
for attempt in 1 2 3 4 5; do
    if docker --context "$DOCKER_CONTEXT" info --format '{{.Architecture}}' >/dev/null 2>&1; then
        break
    fi
    if [[ "$attempt" == 5 ]]; then
        stage "Remote Docker context failed its readiness check"
        exit 1
    fi
    sleep 3
done
stage "Generating Explorer predictions (six planned cases first)"
resume "$out" "$python" scripts/run_agent_batch.py --dataset "$day/priority30.jsonl" --max-steps 40 \
    --max-cost 0.50 --thinking enabled --pipefail --with-loop-recovery --with-explorer \
    --workers 3 --output-dir "$out" &
batch_pid=$!
while ! "$python" - "$day" "$out" <<'PY'
import json
import sys
from pathlib import Path
from harness.eval.artifacts import atomic_write

day, out = map(Path, sys.argv[1:])
ids = [json.loads(line)["instance_id"] for line in (day / "hard6.jsonl").read_text().splitlines()]
files = [out / "instances" / (instance_id + ".json") for instance_id in ids]
if not all(path.is_file() for path in files):
    raise SystemExit(1)
records = [json.loads(path.read_text()) for path in files]
if any(record["result"]["status"] == "error" for record in records):
    raise SystemExit(1)
atomic_write(day / "hard6-predictions.jsonl", "".join(json.dumps(r["prediction"]) + "\n" for r in records))
PY
do
    if ! kill -0 "$batch_pid" 2>/dev/null; then
        wait "$batch_pid"
        stage "The full generator exited without all six priority predictions"
        exit 1
    fi
    sleep 10
done

stage "Scoring six planned cases on the official harness"
score "$day/hard6.jsonl" "$day/hard6-predictions.jsonl" "$day/hard6-score" &
hard_score_pid=$!
wait "$batch_pid"
wait "$hard_score_pid"
stage "Scoring all 30 cases on the official harness"
score "$day/priority30.jsonl" "$out/predictions.jsonl" "$day/explorer-30-score"
"$python" scripts/compare_harness_runs.py --dataset data/swebench_verified_30.jsonl \
    --baseline "$root/ablation-fullprefix" "$root/ablation-fullprefix-score/summary.json" \
    --variant "$out" "$day/explorer-30-score/summary.json" --noise-audit "$audit" \
    --input-price 2 --cached-price 0.2 --output-price 2 --currency CNY --output "$day/comparison.json"
touch "$day/.done"
stage "Day 5 official scoring and comparison complete"
