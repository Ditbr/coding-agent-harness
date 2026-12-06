"""Export a self-contained dashboard with optional lazy-loaded instance files."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, TypedDict

from .loader import DashboardStore, InstanceCompareRow
from .server import _read_index

TrajectoryMode = Literal["none", "diffs", "top", "all"]
_BOOTSTRAP = "<!-- DASHBOARD_STATIC_DATA -->"
_FAILURES = {"FAIL", "ERROR", "EMPTY"}


class _Manifest(TypedDict):
    run_slugs: dict[str, str]
    instances: dict[str, dict[str, str]]


@dataclass(slots=True)
class ExportSummary:
    out_dir: Path
    runs_exported: int
    instances_exported: int
    trajectories_exported: int
    include_trajectories: TrajectoryMode
    files: list[str]

    def to_dict(self) -> dict[str, object]:
        return asdict(self) | {"out_dir": str(self.out_dir)}


def _slug(run_id: str) -> str:
    prefix = re.sub(r"[^a-z0-9_-]+", "-", run_id.lower()).strip("-")[:64] or "run"
    return f"{prefix}-{sha256(run_id.encode('utf-8', 'surrogateescape')).hexdigest()[:16]}"


def _select_runs(store: DashboardStore, root: Path, run_ids: list[str] | None) -> list[str]:
    runs = store.list_runs()
    registered = {run.run_id for run in runs}
    if not run_ids:
        return [run.run_id for run in runs if run.kind != "control"] or sorted(registered)

    selected: dict[str, None] = {}
    for value in run_ids:
        if value in registered:
            selected[value] = None
            continue
        path = Path(value)
        candidates = (path,) if path.is_absolute() else (path, root / path)
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved.is_relative_to(root):
                run_id = resolved.relative_to(root).as_posix()
                if run_id in registered:
                    selected[run_id] = None
                    break
        else:
            raise ValueError(f"Unknown run: {value}")
    return list(selected)


def _selected_instances(
    store: DashboardStore,
    rows: list[InstanceCompareRow],
    mode: TrajectoryMode,
    limit: int,
) -> list[tuple[str, str]]:
    if mode == "none" or (mode == "top" and limit == 0):
        return []

    candidates = []
    for row in rows:
        differs = len({summary["status"] for summary in row.per_run.values()}) > 1
        if mode == "diffs" and not differs:
            continue
        for run_id, summary in row.per_run.items():
            if summary["status"] == "MISSING":
                continue
            priority = (not differs, summary["status"] not in _FAILURES)
            candidates.append((priority, run_id, row.instance_id))
    if mode != "top":
        return [(run_id, iid) for _, run_id, iid in candidates]

    ranked = []
    for priority, run_id, iid in candidates:
        has_trajectory = store.has_instance_trajectory(run_id, iid)
        ranked.append((*priority, not has_trajectory, iid, run_id))
    return [(run_id, iid) for *_, iid, run_id in sorted(ranked)[:limit]]


def _publish(staged: Path, out_dir: Path) -> None:
    lock = out_dir.with_name(f".{out_dir.name}.dashboard-lock")
    lock.mkdir()
    try:
        if out_dir.is_symlink() or (out_dir.exists() and not out_dir.is_dir()):
            raise ValueError("Export destination must be a directory")
        backup = staged.with_name("previous")
        if out_dir.exists():
            out_dir.replace(backup)
        try:
            staged.replace(out_dir)
        except BaseException:
            if backup.exists():
                backup.replace(out_dir)
            raise
    finally:
        lock.rmdir()


def export_dashboard(
    *,
    runs_dir: Path,
    run_ids: list[str] | None = None,
    out_dir: Path,
    include_trajectories: TrajectoryMode = "diffs",
    max_trajectories: int = 30,
) -> ExportSummary:
    """Export detail files per (run, instance); top caps the number of detail files."""
    if include_trajectories not in {"none", "diffs", "top", "all"}:
        raise ValueError("Invalid trajectory inclusion policy")
    if max_trajectories < 0:
        raise ValueError("max_trajectories must be nonnegative")
    if out_dir.is_symlink():
        raise ValueError("Export destination must be a directory")
    root, out_dir = runs_dir.resolve(), out_dir.resolve()
    if root.is_relative_to(out_dir) or out_dir.is_relative_to(root):
        raise ValueError("Export destination must be outside the runs directory")

    store = DashboardStore(root)
    selected = _select_runs(store, root, run_ids)
    overview = {"runs": [store.get_run(run_id).to_dict() for run_id in selected]}
    rows = store.compare_runs(selected)
    compare = overview | {"rows": [row.to_dict() for row in rows]}
    manifest: _Manifest = {
        "run_slugs": {run_id: _slug(run_id) for run_id in selected},
        "instances": {run_id: {} for run_id in selected},
    }
    instances = _selected_instances(store, rows, include_trajectories, max_trajectories)
    summary = ExportSummary(out_dir, len(selected), len(instances), 0, include_trajectories, [])
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out_dir.parent, prefix=f".{out_dir.name}-") as temporary:
        staging = Path(temporary) / "export"

        def write(filename: str, content: str) -> None:
            path = staging / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            summary.files.append(filename)

        write("data/overview.json", json.dumps(overview, allow_nan=False))
        write("data/compare.json", json.dumps(compare, allow_nan=False))
        for run_id, iid in instances:
            detail = store.load_instance_detail(run_id, iid)
            filename = f"data/instances/{manifest['run_slugs'][run_id]}/{iid}.json"
            write(filename, json.dumps(detail.to_dict(), allow_nan=False))
            manifest["instances"][run_id][iid] = filename
            summary.trajectories_exported += detail.trajectory is not None
        write("data/manifest.json", json.dumps(manifest, allow_nan=False))

        bootstrap = json.dumps(
            {"overview": overview, "compare": compare, "manifest": manifest}, allow_nan=False
        )
        # Neutralize HTML script parsing, including comment and nested script openers.
        bootstrap = re.sub(r"<(?!/)", lambda _: r"\u003c", bootstrap).replace("</", r"<\/")
        html = _read_index().replace(
            _BOOTSTRAP, f'<script id="dashboard-static-data" type="application/json">{bootstrap}</script>'
        )
        write("index.html", html)
        _publish(staging, out_dir)
    summary.files.sort()
    return summary
