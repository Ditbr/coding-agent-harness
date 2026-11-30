#!/usr/bin/env bash
# Run a benchmark entry point from WSL without the remote Docker tunnel.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ $# -eq 0 ]]; then
    echo "Usage: bash scripts/wsl_benchmark.sh scripts/<entry-point>.py [args...]" >&2
    exit 2
fi
if [[ -f .env ]]; then
    set -a
    source .env
    set +a
fi
unset DOCKER_CONTEXT DOCKER_TLS DOCKER_TLS_VERIFY DOCKER_CERT_PATH
export DOCKER_HOST=unix:///var/run/docker.sock
args=("$@")
if [[ "$1" == "scripts/run_agent_batch.py" ]]; then
    export SANDBOX_CPU_CORES=4.0 SANDBOX_MEMORY_LIMIT=4g
    args=("$1" --workers 4 "${@:2}")
fi
docker info --format 'WSL Docker: {{.NCPU}} CPUs, {{.MemTotal}} bytes'
exec .venv/bin/python "${args[@]}"
