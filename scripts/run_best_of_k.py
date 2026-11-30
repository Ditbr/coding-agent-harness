"""Sample two full-prefix candidates and one Explorer candidate, then verify them."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from harness.eval.runner import load_agent_tasks_jsonl
from harness.eval.selector import load_reproducers

SCRIPTS = Path(__file__).resolve().parent
PROFILES = (
    ("fullprefix-1", "0.0", ()),
    ("fullprefix-2", "0.4", ()),
    ("preflight", "0.4", ("--explorer-mode", "preflight")),
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--reproducers", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if min(args.workers, args.timeout) < 1:
        parser.error("Workers and timeout must be positive")

    selection = args.output_dir / "selection"
    if selection.exists():
        parser.error(f"Selection already exists at {selection}")

    try:
        tasks = load_agent_tasks_jsonl(args.dataset)
        load_reproducers(args.reproducers, {task.instance_id for task in tasks})
    except (OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))

    predictions = []
    for name, temperature, options in PROFILES:
        output = args.output_dir / name
        env = {**os.environ, "HARNESS_KEEP_RECENT_OBSERVATIONS": "0", "LLM_TEMPERATURE": temperature}
        command = [
            sys.executable, str(SCRIPTS / "run_agent_batch.py"),
            "--dataset", str(args.dataset), "--output-dir", str(output),
            "--workers", str(args.workers), "--max-steps", "40", "--thinking", "enabled",
            "--pipefail", "--with-loop-recovery", *options,
        ]
        if args.resume and (output / "inputs.json").is_file():
            command.append("--resume")
        result = subprocess.run(command, env=env, check=False)
        if result.returncode:
            return result.returncode
        predictions.append(str(output / "predictions.jsonl"))

    result = subprocess.run([
        sys.executable, str(SCRIPTS / "select_verified_patches.py"),
        "--dataset", str(args.dataset), "--reproducers", str(args.reproducers),
        "--workers", str(args.workers), "--timeout", str(args.timeout),
        "--output-dir", str(selection), "--candidates", *predictions,
    ], check=False)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
