"""Pull all SWE-bench images for a frozen dataset onto the active Docker context (local or remote)."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harness.eval.runner import read_jsonl

ROOT = Path(__file__).resolve().parents[1]


def docker_cmd(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], text=True, capture_output=True, check=check)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT / "data/swebench_verified_30.jsonl")
    parser.add_argument("--platform", type=str, default="linux/amd64")
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--pull-timeout", type=int, default=600, help="Maximum seconds for each image pull")
    parser.add_argument("--manifest-out", type=Path, help="Optional JSON path to record pulled image digests")
    parser.add_argument("--mirror", help="Registry hostname for a digest-pinned Docker Hub mirror")
    parser.add_argument("--crane", type=Path, help="Resolve canonical Docker Hub digests for --mirror")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    if args.mirror and (not args.crane or not re.fullmatch(r"[a-zA-Z0-9.-]+", args.mirror)):
        parser.error("--mirror requires a registry hostname and --crane")
    if min(args.retries, args.workers, args.pull_timeout) < 1:
        parser.error("Retries, workers and pull timeout must be positive")

    info = docker_cmd("info", "--format", "{{.Name}} | {{.Architecture}} | {{.OperatingSystem}}")
    ctx = docker_cmd("context", "show").stdout.strip()
    print(f"Active Docker context: {ctx} ({info.stdout.strip()})", flush=True)

    rows = read_jsonl(args.dataset)
    images = [(row["instance_id"], row["image"]) for row in rows]

    def mirror_reference(image: str) -> str:
        digest = subprocess.check_output([
            str(args.crane.resolve()), "digest", "--platform", args.platform, f"docker.io/{image}",
        ], text=True, timeout=30).strip()
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise ValueError(f"Invalid canonical digest for {image}")
        return f"{args.mirror}/{image.rsplit(':', 1)[0]}@{digest}"

    def pull_one(item: tuple[int, tuple[str, str]]) -> tuple[str, dict[str, str] | None]:
        idx, (instance_id, image) = item
        inspect = docker_cmd("image", "inspect", image, check=False)
        if inspect.returncode == 0:
            print(f"[{idx}/{len(images)}] cached  {instance_id} -> {image}", flush=True)
        else:
            print(f"[{idx}/{len(images)}] pulling {instance_id} -> {image}", flush=True)
            try:
                reference = mirror_reference(image) if args.mirror else image
            except (subprocess.SubprocessError, ValueError) as exc:
                print(f"{instance_id}: {exc}", file=sys.stderr, flush=True)
                return instance_id, None
            for attempt in range(1, args.retries + 1):
                try:
                    status = subprocess.run(
                        ["docker", "pull", "--platform", args.platform, reference],
                        check=False, timeout=args.pull_timeout,
                    ).returncode
                except subprocess.TimeoutExpired:
                    print(f"{instance_id}: pull exceeded {args.pull_timeout}s", file=sys.stderr, flush=True)
                    status = 124
                if status == 0:
                    if reference != image and docker_cmd("tag", reference, image, check=False).returncode:
                        return instance_id, None
                    break
                print(f"  retry {attempt}/{args.retries} failed for {image}", file=sys.stderr, flush=True)
                if attempt < args.retries:
                    time.sleep(min(3 * attempt, 10))
            else:
                return instance_id, None

        meta_proc = docker_cmd("image", "inspect", image, "--format", "{{json .}}", check=False)
        if meta_proc.returncode != 0:
            return instance_id, None
        meta = json.loads(meta_proc.stdout)
        platform = f"{meta['Os']}/{meta['Architecture']}"
        if platform != args.platform:
            print(f"{instance_id}: expected {args.platform}, got {platform}", file=sys.stderr, flush=True)
            return instance_id, None
        digests = meta.get("RepoDigests") or []
        return instance_id, {
            "tag": image, "digest": digests[0] if digests else "",
            "id": meta["Id"], "platform": platform,
        }

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        records = dict(pool.map(pull_one, enumerate(images, start=1)))
    manifest = {iid: metadata for iid, metadata in records.items() if metadata is not None}
    failed = [iid for iid in records if iid not in manifest]

    if args.manifest_out:
        args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
        args.manifest_out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"Manifest written to {args.manifest_out}", flush=True)

    df = docker_cmd("system", "df", check=False)
    if df.returncode == 0:
        print("\n" + df.stdout.strip(), flush=True)

    if failed:
        print(f"Failed instances ({len(failed)}): {', '.join(failed)}", file=sys.stderr)
        return 1
    print(f"All {len(images)} images ready on context '{ctx}'.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
