"""Index offline run artifacts and load individual patches and trajectories on demand."""

from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from copy import deepcopy
from dataclasses import Field, asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Protocol, cast, overload

from harness.config import usd_to_cny_rate
from harness.events.schema import EventType

_SKIPPED = {"instances", "logs", "trajectories", "verification-cache", "tmp", "__pycache__"}
_INSTANCE_ID = re.compile(r"[A-Za-z0-9._-]+")
_USAGE_FIELDS = ("prompt_tokens", "cached_tokens", "completion_tokens", "cost_usd", "latency_ms")
_JSON_STRING = re.compile(r'"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"')
_JSON_ESCAPE = re.compile(
    r"\\u[dD][89a-bA-B][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}|"
    r"\\u[0-9a-fA-F]{4}|\\."
)
_DECODER = json.JSONDecoder()


class _WhitespacePattern(Protocol):
    def match(self, string: str, pos: int = 0) -> re.Match[str]: ...


# The pattern also matches empty whitespace at every valid offset.
_JSON_SPACE = cast(_WhitespacePattern, re.compile(r"[ \t\r\n]*"))


class _Serializable:
    __slots__ = ()
    if TYPE_CHECKING:
        __dataclass_fields__: ClassVar[dict[str, Field[Any]]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RunOverview(_Serializable):
    run_id: str
    label: str
    group: str
    kind: str
    model: str | None
    created_at: str | None
    config_tags: list[str]
    total: int
    resolved: int | None
    pass_at_1: float | None
    non_empty: int
    empty_patches: int
    loop_exits: int
    avg_steps: float | None
    prompt_tokens: int
    cached_tokens: int
    completion_tokens: int
    cache_hit_rate: float | None
    cost_usd: float
    cost_cny: float
    cost_per_resolved_cny: float | None
    error_taxonomy: dict[str, int]
    by_repo: dict[str, dict[str, int]]
    has_score: bool
    has_trajectories: bool
    has_selection: bool


@dataclass(slots=True)
class InstanceCompareRow(_Serializable):
    instance_id: str
    repo: str
    per_run: dict[str, dict[str, Any]]


@dataclass(slots=True)
class TrajectoryStep(_Serializable):
    step: int
    timestamp: str | None = None
    reasoning: str | None = None
    content: str | None = None
    actions: list[dict[str, Any]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    compaction: dict[str, Any] | None = None
    errors: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int | float] | None = None
    cumulative_prompt_tokens: int = 0
    cumulative_cached_tokens: int = 0
    step_cache_hit_rate: float | None = None
    command_latency_ms: int | float | None = None


@dataclass(slots=True)
class ExplorerRunView(_Serializable):
    step: int
    mode: str | None = None
    steps: list[TrajectoryStep] = field(default_factory=list)
    files_read: list[str] = field(default_factory=list)
    report: str | None = None
    usage: dict[str, int | float] | None = None
    events_count: int = 0


@dataclass(slots=True)
class TrajectoryView(_Serializable):
    steps: list[TrajectoryStep] = field(default_factory=list)
    explorer_runs: list[ExplorerRunView] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class InstanceDetail(_Serializable):
    run_id: str
    instance_id: str
    repo: str
    summary: dict[str, Any]
    model_patch: str
    selection: dict[str, Any] | None
    trajectory: TrajectoryView | None


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _objects(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, list):
        yield from (row for row in value if isinstance(row, dict))


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _integer(value: Any) -> int | None:
    return value if type(value) is int else None


def _number(value: Any) -> int | float | None:
    return value if type(value) is int or type(value) is float and math.isfinite(value) else None


def _boolean(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _valid_instance_id(value: Any) -> bool:
    return (
        isinstance(value, str) and value not in {".", ".."} and bool(_INSTANCE_ID.fullmatch(value))
    )


def _repo(instance_id: str) -> str:
    return re.sub(r"-\d+$", "", instance_id).replace("__", "/", 1)


def _read_json(path: Path | None) -> Any:
    if path is not None:
        try:
            with path.open(encoding="utf-8") as stream:
                return json.load(stream)
        except (OSError, ValueError):
            pass
    return None


def _jsonl(path: Path, warnings: list[str] | None = None) -> Iterator[tuple[int, dict[str, Any]]]:
    # Decode per line so a damaged UTF-8 record cannot break the rest of the file.
    with path.open("rb") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line.decode("utf-8"))
                if isinstance(row, dict):
                    yield number, row
                    continue
            except ValueError:
                pass
            if warnings is not None:
                warnings.append(f"line {number}: invalid JSON object")


def _prediction_row(line: str) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    pos = _JSON_SPACE.match(line).end()
    if line[pos : pos + 1] != "{":
        raise ValueError("expected prediction object")
    pos = _JSON_SPACE.match(line, pos + 1).end()
    if line[pos : pos + 1] == "}":
        return metadata
    while True:
        key, pos = _DECODER.raw_decode(line, pos)
        pos = _JSON_SPACE.match(line, pos).end()
        if not isinstance(key, str) or line[pos : pos + 1] != ":":
            raise ValueError("invalid prediction field")
        pos = _JSON_SPACE.match(line, pos + 1).end()
        # Measure the JSON string without decoding or retaining the model patch.
        if key == "model_patch" and (match := _JSON_STRING.match(line, pos)):
            end = match.end() - 1
            metadata["patch_chars"] = (
                end
                - pos
                - 1
                - sum(len(escape[0]) - 1 for escape in _JSON_ESCAPE.finditer(line, pos + 1, end))
            )
            pos = match.end()
        else:
            value, pos = _DECODER.raw_decode(line, pos)
            if key in {"instance_id", "model_name_or_path"}:
                metadata[key] = value
        pos = _JSON_SPACE.match(line, pos).end()
        if line[pos : pos + 1] == "}" and _JSON_SPACE.match(line, pos + 1).end() == len(line):
            return metadata
        if line[pos : pos + 1] != ",":
            raise ValueError("invalid prediction object")
        pos = _JSON_SPACE.match(line, pos + 1).end()


def _prediction_rows(path: Path | None) -> Iterator[dict[str, Any]]:
    if path is None:
        return
    with path.open("rb") as stream:
        offset = 0
        for line in stream:
            try:
                metadata = _prediction_row(line.decode("utf-8"))
            except ValueError:
                pass
            else:
                yield metadata | {"offset": offset}
            offset += len(line)


def _indexed(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {row["instance_id"]: row for row in rows if _valid_instance_id(row.get("instance_id"))}


@dataclass(slots=True)
class _RunPaths:
    root: Path
    data_dir: Path
    results: Path | None
    decisions: Path | None
    score: Path | None
    predictions: Path | None
    sampling: Path | None
    trajectories: Path | None
    taxonomy: Path | None
    shared_taxonomy: dict[str, Any]


@dataclass(slots=True)
class _RunEntry:
    paths: _RunPaths
    overview: RunOverview
    rows: dict[str, dict[str, Any]]
    trajectory_names: dict[str, str]
    selections: dict[str, dict[str, Any]]
    prediction_offsets: dict[str, int]


def _discover(root: Path) -> Iterator[_RunPaths]:
    directories: dict[Path, dict[str, Path]] = {}
    artifact_names = {
        "results.jsonl",
        "decisions.json",
        "summary.json",
        "predictions.jsonl",
        "sampling.json",
        "error_taxonomy.json",
        "attribution.json",
    }
    for name, dirs, files in os.walk(root):
        directory = Path(name)
        dirs[:] = sorted(
            child
            for child in dirs
            if child not in _SKIPPED
            and not child.startswith(".")
            and not (directory / child).is_symlink()
        )
        artifacts = {
            file: directory / file
            for file in artifact_names.intersection(files)
            if not (directory / file).is_symlink() and (directory / file).is_file()
        }
        if artifacts:
            directories[directory] = artifacts

    consumed_data: set[Path] = set()
    consumed_scores: set[Path] = set()
    shared_taxonomies: dict[tuple[str, str], dict[str, Any]] = {}
    for directory, artifacts in sorted(directories.items()):
        if not artifacts.keys() & {"results.jsonl", "decisions.json", "summary.json"}:
            report = _mapping(_read_json(artifacts.get("attribution.json")))
            group = _group(root, directory)
            for label, instances in report.items():
                if isinstance(instances, dict):
                    shared_taxonomies[group, label] = instances

    def make_entry(run: Path, data: Path, score_dir: Path) -> _RunPaths:
        artifacts = directories.get(data, {})
        local = directories.get(run, {})
        grade = directories.get(score_dir, {})
        trajectories = data / "trajectories"
        return _RunPaths(
            run,
            data,
            artifacts.get("results.jsonl"),
            artifacts.get("decisions.json"),
            grade.get("summary.json"),
            artifacts.get("predictions.jsonl"),
            artifacts.get("sampling.json"),
            trajectories if trajectories.is_dir() and not trajectories.is_symlink() else None,
            artifacts.get("error_taxonomy.json")
            or artifacts.get("attribution.json")
            or local.get("error_taxonomy.json")
            or local.get("attribution.json")
            or grade.get("error_taxonomy.json")
            or grade.get("attribution.json"),
            shared_taxonomies.get((_group(root, run), run.name), {}),
        )

    # Canonical selections supersede intermediate stages and older copies at the root.
    for data, artifacts in sorted(directories.items()):
        if data == root or data.name != "selection" or "decisions.json" not in artifacts:
            continue
        if data in consumed_data:
            continue
        run = data.parent
        score = next(
            (
                d
                for d in (run / "score", run, run / "official")
                if "summary.json" in directories.get(d, {})
            ),
            run / "score",
        )
        consumed_data.update({data, run, run / "agent"})
        for directory in directories:
            if directory != run and directory.is_relative_to(run):
                stage = directory.relative_to(run).parts[0]
                if stage.endswith("-selection"):
                    consumed_data.add(directory)
        consumed_scores.add(score)
        yield make_entry(run, data, score)

    for data, artifacts in sorted(directories.items()):
        if data == root or data in consumed_data or "results.jsonl" not in artifacts:
            continue
        run = data.parent
        score = run / "score"
        nested_score = "summary.json" in directories.get(score, {})
        # Week 1 used a flat run named "agent". The archived "gen" alias had a sibling score.
        flat_week1 = data.parent.name == "week1" and not nested_score
        nested_agent = data.name == "agent" and not flat_week1
        if nested_agent or (data.name == "gen" and nested_score):
            if not nested_score:
                score = run
            consumed_data.update({data, run})
            consumed_scores.add(score)
            yield make_entry(run, data, score)

    for data, artifacts in sorted(directories.items()):
        if data in consumed_data or not artifacts.keys() & {"results.jsonl", "decisions.json"}:
            continue
        sibling = data.with_name(f"{data.name}-score")
        if data.parent.name == "week1" and data.name == "agent-final":
            # The Week 1 archive predates the "<name>-score" convention.
            sibling = data.with_name("scored-final")
        if "summary.json" in artifacts:
            score = data
        elif "summary.json" in directories.get(data / "score", {}):
            score = data / "score"
        elif sibling not in consumed_scores and "summary.json" in directories.get(sibling, {}):
            score = sibling
        else:
            score = data
        consumed_data.add(data)
        consumed_scores.add(score)
        yield make_entry(data, data, score)

    for directory, artifacts in sorted(directories.items()):
        if (
            directory not in consumed_scores
            and directory not in consumed_data
            and ("summary.json" in artifacts)
        ):
            yield make_entry(directory, directory, directory)


def _counts(grade: dict[str, Any], name: str, prefix: str) -> tuple[int | None, int | None]:
    passed, total = _integer(grade.get(f"{prefix}_passed")), _integer(grade.get(f"{prefix}_total"))
    report = _mapping(grade.get(name))
    if report:
        success, failure = report.get("success"), report.get("failure")
        if passed is None:
            passed = len(success) if isinstance(success, list) else _integer(success)
        if total is None:
            failed = len(failure) if isinstance(failure, list) else _integer(failure)
            if passed is not None and failed is not None:
                total = passed + failed
    return passed, total


def _selection(decision: dict[str, Any]) -> dict[str, Any] | None:
    if not decision:
        return None
    candidates = []
    for candidate in _objects(decision.get("candidates")):
        item = {key: _integer(candidate.get(key)) for key in ("candidate", "tier")} | {
            key: _string(candidate.get(key))
            for key in ("status", "regression_status", "reproduction_status")
        }
        for count, names in (
            ("regression_count", "regressions"),
            ("baseline_failure_count", "baseline_failures"),
            ("candidate_failure_count", "candidate_failures"),
        ):
            number = _integer(candidate.get(count))
            raw = candidate.get(names)
            item[count] = len(raw) if number is None and isinstance(raw, list) else number
        candidates.append(item)

    review = _mapping(decision.get("review"))
    safe_review = None
    if review:
        reviewed = review.get("candidates")
        safe_review = {
            "candidates": [item for item in reviewed if type(item) is int]
            if isinstance(reviewed, list)
            else [],
            "tier": _integer(review.get("tier")),
            "selected": _integer(review.get("selected")),
            "reason": _string(review.get("reason")),
            "used_fallback": _boolean(review.get("used_fallback")),
        }
    return {
        "selected": _integer(decision.get("selected")),
        "candidates": candidates,
        "status": _string(decision.get("status")),
        "early_exit": _boolean(decision.get("early_exit")),
        "review": safe_review,
    }


_EMPTY = {"empty", "empty_patch", "no_patch"}
_ERRORS = {"error", "evaluation_error", "timeout", "runtime_error", "patch_apply_error"}


def _row(
    result: dict[str, Any],
    grade: dict[str, Any],
    prediction: dict[str, Any],
    selection: dict[str, Any],
    mode: str | None,
    rate: float,
) -> dict[str, Any]:
    patch_chars = _integer(result.get("patch_chars"))
    if patch_chars is None:
        patch_chars = _integer(prediction.get("patch_chars"))
    grade_status = _string(grade.get("status"))
    resolved = _boolean(grade.get("resolved"))
    if grade_status == "resolved" or resolved:
        status, resolved = "PASS", True
    elif grade_status in _ERRORS or _string(result.get("status")) == "error":
        status = "ERROR"
    elif grade_status in _EMPTY or patch_chars == 0 or mode == "empty":
        status = "EMPTY"
    elif resolved is False or grade_status == "unresolved":
        status, resolved = "FAIL", False
    else:
        status = "UNSCORED"

    f2p_passed, f2p_total = _counts(grade, "fail_to_pass", "f2p")
    p2p_passed, p2p_total = _counts(grade, "pass_to_pass", "p2p")
    selected = selection.get("selected")
    tier = next(
        (
            item["tier"]
            for item in selection.get("candidates", [])
            if selected is not None and item["candidate"] == selected
        ),
        None,
    )
    cost_usd = _number(result.get("total_cost_usd"))
    seconds = _number(result.get("seconds"))
    return {
        "status": status,
        "resolved": resolved,
        "f2p_passed": f2p_passed,
        "f2p_total": f2p_total,
        "p2p_passed": p2p_passed,
        "p2p_total": p2p_total,
        "steps": _integer(result.get("steps")),
        "cost_cny": cost_usd * rate if cost_usd is not None else None,
        "seconds": seconds if seconds is not None else _number(grade.get("seconds")),
        "patch_chars": patch_chars,
        "selected_candidate": selected,
        "selected_tier": tier,
        "early_exit": selection.get("early_exit"),
        "review_reason": _mapping(selection.get("review")).get("reason"),
    }


_MISSING = dict.fromkeys(_row({}, {}, {}, {}, None, 0)) | {"status": "MISSING"}


def _taxonomy(paths: _RunPaths, summary: dict[str, Any]) -> dict[str, int]:
    counts = _mapping(summary.get("error_taxonomy"))
    if not counts:
        counts = _mapping(_read_json(paths.taxonomy))
        counts = _mapping(counts.get("error_taxonomy", counts))
    if not counts:
        counts = paths.shared_taxonomy
    if not counts:
        # Week 2 also published a precomputed count table alongside the run.
        markdown = paths.root.with_name(f"{paths.root.name}-attribution.md")
        if markdown.is_file() and not markdown.is_symlink():
            return {
                match[1]: int(match[2])
                for match in re.finditer(
                    r"(?m)^\|\s*(E\d+)\s*\|\s*(\d+)\s*\|",
                    markdown.read_text(encoding="utf-8"),
                )
            }
    if counts and not any(type(value) is int for value in counts.values()):
        return dict(
            Counter(
                category
                for row in counts.values()
                if (category := _string(_mapping(row).get("category"))) is not None
            )
        )
    return {key: value for key, value in counts.items() if type(value) is int}


def _group(root: Path, run: Path) -> str:
    parts = run.relative_to(root).parts
    return parts[0] if parts else run.name


def _build_entry(paths: _RunPaths, root: Path, rate: float) -> _RunEntry:
    results = _indexed(row for _, row in _jsonl(paths.results)) if paths.results else {}
    summary = _mapping(_read_json(paths.score))
    mode = _string(summary.get("mode"))
    # Gold control predictions can contain reference diffs copied from the dataset.
    predictions = {} if mode == "gold" else _indexed(_prediction_rows(paths.predictions))
    grades = _indexed(_objects(summary.get("instances")))
    decisions = _read_json(paths.decisions)
    if isinstance(decisions, dict):
        decisions = decisions.get("decisions")
    selections = {
        iid: selection
        for iid, decision in _indexed(_objects(decisions)).items()
        if (selection := _selection(decision)) is not None
    }
    sampling = _mapping(_read_json(paths.sampling))
    rows = {
        iid: _row(
            results.get(iid, {}),
            grades.get(iid, {}),
            predictions.get(iid, {}),
            selections.get(iid, {}),
            mode,
            rate,
        )
        for iid in sorted(results.keys() | grades.keys() | predictions.keys() | selections.keys())
    }
    by_repo: dict[str, dict[str, int]] = {}
    for iid, row in rows.items():
        repo = by_repo.setdefault(_repo(iid), {"resolved": 0, "total": 0})
        repo["total"] += 1
        repo["resolved"] += row["resolved"] is True

    run_id = paths.root.relative_to(root).as_posix()
    label = paths.root.name
    group = _group(root, paths.root)
    has_score, has_selection = bool(summary), paths.decisions is not None
    kind = "selection" if has_selection else "agent" if paths.results else "score_only"
    if mode in {"gold", "empty"}:
        kind = "control"

    models = dict.fromkeys(
        model for row in predictions.values() if (model := _string(row.get("model_name_or_path")))
    )
    tags = {
        tag
        for tag in (
            "preflight",
            "compaction",
            "repomap",
            "guardrails",
            "fullprefix",
            "reasoning",
            "explorer",
            "nothink",
        )
        if tag in run_id.lower()
    }
    if (
        paths.sampling
        or re.search(r"best-of-(?:\d+|k)", run_id.lower())
        or any(len(selection["candidates"]) > 1 for selection in selections.values())
    ):
        tags.add("best-of-k")
    if (
        "early-exit" in run_id.lower()
        or sampling.get("early_exit") is True
        or any(row["early_exit"] is True for row in rows.values())
    ):
        tags.add("early-exit")
    mtimes = [
        path.stat().st_mtime
        for path in (
            paths.results,
            paths.predictions,
            paths.score,
            paths.decisions,
            paths.sampling,
            paths.taxonomy,
        )
        if path is not None
    ]
    created_at = datetime.fromtimestamp(max(mtimes), UTC).isoformat() if mtimes else None

    total = _integer(summary.get("total"))
    total = len(rows) if total is None else total
    resolved = _integer(summary.get("resolved"))
    if resolved is None and grades and has_score:
        resolved = sum(row["resolved"] is True for row in rows.values())
    pass_at_1 = _number(summary.get("pass_at_1"))
    if pass_at_1 is None and resolved is not None and total:
        pass_at_1 = resolved / total
    steps = [row["steps"] for row in rows.values() if row["steps"] is not None]

    def result_sum(key: str) -> int:
        return sum(_integer(row.get(key)) or 0 for row in results.values())

    prompt, cached = result_sum("total_prompt_tokens"), result_sum("total_cached_tokens")
    profile_costs = [
        cost
        for profile in _objects(sampling.get("profiles"))
        if (cost := _number(profile.get("cost_usd"))) is not None
    ]
    cost_usd = (
        sum(profile_costs)
        if profile_costs
        else sum(_number(row.get("total_cost_usd")) or 0 for row in results.values())
    )
    cost_cny = cost_usd * rate
    trajectory_names = {
        iid: name for iid, row in results.items() if (name := _string(row.get("trajectory")))
    }
    overview = RunOverview(
        run_id=run_id,
        label=label,
        group=group,
        kind=kind,
        model=", ".join(models) or None,
        created_at=created_at,
        config_tags=sorted(tags),
        total=total,
        resolved=resolved,
        pass_at_1=pass_at_1,
        non_empty=sum(
            size > 0
            if (size := row["patch_chars"]) is not None
            else row["status"] in {"PASS", "FAIL"}
            for row in rows.values()
        ),
        empty_patches=sum(
            row["patch_chars"] == 0 or row["status"] == "EMPTY" for row in rows.values()
        ),
        loop_exits=sum(row.get("status") == "loop_detected" for row in results.values()),
        avg_steps=sum(steps) / len(steps) if steps else None,
        prompt_tokens=prompt,
        cached_tokens=cached,
        completion_tokens=result_sum("total_completion_tokens"),
        cache_hit_rate=cached / prompt if prompt else None,
        cost_usd=float(cost_usd),
        cost_cny=cost_cny,
        cost_per_resolved_cny=cost_cny / resolved if resolved else None,
        error_taxonomy=_taxonomy(paths, summary),
        by_repo=by_repo,
        has_score=has_score,
        has_trajectories=paths.trajectories is not None or bool(trajectory_names),
        has_selection=has_selection,
    )
    return _RunEntry(
        paths,
        overview,
        rows,
        trajectory_names,
        selections,
        {iid: row["offset"] for iid, row in predictions.items()},
    )


def _checked_path(root: Path, path: Path) -> Path:
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError("Invalid artifact path") from exc
    if not resolved.is_relative_to(root):
        raise ValueError("Artifact path is outside the run directory")
    return resolved


def _trajectory_path(entry: _RunEntry, instance_id: str) -> Path:
    paths = entry.paths
    fallback = paths.data_dir / "trajectories" / f"{instance_id}.jsonl"
    if name := entry.trajectory_names.get(instance_id):
        recorded = Path(name)
        if recorded.is_absolute() or recorded.suffix != ".jsonl":
            raise ValueError("Expected a relative JSONL trajectory path")
        candidate = _checked_path(paths.root, paths.data_dir / recorded)
        if not candidate.is_file() and paths.data_dir != paths.root and ".." not in recorded.parts:
            candidate = _checked_path(paths.root, paths.root / recorded)
        if candidate.is_file():
            return candidate
    return _checked_path(paths.root, fallback)


class DashboardStore:
    """Build an index of a runs directory without modifying its artifacts."""

    def __init__(self, runs_dir: Path) -> None:
        root = runs_dir.resolve()
        rate = usd_to_cny_rate()
        self._runs_by_id: dict[str, _RunEntry] = {}
        for paths in _discover(root):
            entry = _build_entry(paths, root, rate)
            self._runs_by_id[entry.overview.run_id] = entry

    def list_runs(self) -> list[RunOverview]:
        return [self.get_run(run_id) for run_id in sorted(self._runs_by_id)]

    def get_run(self, run_id: str) -> RunOverview:
        return deepcopy(self._runs_by_id[run_id].overview)

    def compare_runs(self, run_ids: Iterable[str]) -> list[InstanceCompareRow]:
        entries = {run_id: self._runs_by_id[run_id] for run_id in run_ids}
        instance_ids = sorted({iid for entry in entries.values() for iid in entry.rows})
        return [
            InstanceCompareRow(
                iid,
                _repo(iid),
                {run_id: entry.rows.get(iid, _MISSING).copy() for run_id, entry in entries.items()},
            )
            for iid in instance_ids
        ]

    def _instance_entry(self, run_id: str, instance_id: str) -> _RunEntry:
        if not _valid_instance_id(instance_id):
            raise ValueError("Invalid instance_id")
        entry = self._runs_by_id[run_id]
        if instance_id not in entry.rows:
            raise KeyError(instance_id)
        return entry

    def has_instance_trajectory(self, run_id: str, instance_id: str) -> bool:
        """Check for an instance trajectory without parsing it or loading its diff."""
        return _trajectory_path(self._instance_entry(run_id, instance_id), instance_id).is_file()

    def load_instance_detail(self, run_id: str, instance_id: str) -> InstanceDetail:
        entry = self._instance_entry(run_id, instance_id)
        summary = entry.rows[instance_id].copy()
        paths = entry.paths
        trajectory_path = _trajectory_path(entry, instance_id)
        trajectory = parse_trajectory_file(trajectory_path) if trajectory_path.is_file() else None
        patch = ""
        if paths.predictions and instance_id in entry.prediction_offsets:
            predictions = _checked_path(paths.root, paths.predictions)
            if predictions.is_file():
                with predictions.open("rb") as stream:
                    stream.seek(entry.prediction_offsets[instance_id])
                    try:
                        row = _mapping(json.loads(stream.readline()))
                    except ValueError:
                        row = {}
                    if row.get("instance_id") == instance_id:
                        patch = _string(row.get("model_patch")) or ""
        return InstanceDetail(
            run_id,
            instance_id,
            _repo(instance_id),
            summary,
            patch,
            deepcopy(entry.selections.get(instance_id)),
            trajectory,
        )


def _usage(value: Any) -> dict[str, int | float] | None:
    return {
        key: number
        for key, raw in _mapping(value).items()
        if key in _USAGE_FIELDS and (number := _number(raw)) is not None
    } or None


@overload
def _add_usage(
    left: dict[str, int | float] | None,
    right: dict[str, int | float],
) -> dict[str, int | float]: ...


@overload
def _add_usage(
    left: dict[str, int | float] | None,
    right: dict[str, int | float] | None,
) -> dict[str, int | float] | None: ...


def _add_usage(
    left: dict[str, int | float] | None,
    right: dict[str, int | float] | None,
) -> dict[str, int | float] | None:
    if not left or not right:
        return left or right
    return {key: left.get(key, 0) + right.get(key, 0) for key in left.keys() | right.keys()}


_TEST_DETAIL_FIELDS = {
    "patch",
    "test_patch",
    "fail_to_pass",
    "pass_to_pass",
    "test_names",
    "test_ids",
    "tests",
    "passed_tests",
    "failed_tests",
    "observed_f2p_failures",
    "baseline_failures",
    "candidate_failures",
    "regressions",
    "test_results",
}


def _safe_event_data(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _safe_event_data(item)
            for key, item in value.items()
            if key.lower() not in _TEST_DETAIL_FIELDS
        }
    if isinstance(value, list):
        return [_safe_event_data(item) for item in value]
    return value


def _command_latency(payload: dict[str, Any]) -> int | float | None:
    if payload.get("tool") != "run_command":
        return None
    for source in (payload, _mapping(payload.get("metadata"))):
        for key in ("duration_ms", "latency_ms", "command_latency_ms"):
            if (latency := _number(source.get(key))) is not None:
                return latency
    content = _string(payload.get("content")) or ""
    match = re.match(r"exit_code=-?\d+ duration_ms=(\d+)\b", content)
    return int(match[1]) if match else None


def _apply_event(
    steps: dict[int, TrajectoryStep],
    number: int,
    kind: EventType,
    event: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    if number not in steps:
        steps[number] = TrajectoryStep(number)
    step = steps[number]
    step.timestamp = step.timestamp or _string(event.get("timestamp"))
    step.usage = _add_usage(step.usage, _usage(event.get("usage")))
    if kind in {EventType.LLM_RESPONSE, EventType.EXPLORER_LLM_RESPONSE}:
        step.reasoning = _string(payload.get("reasoning_content")) or _string(
            payload.get("reasoning")
        )
        step.content = _string(payload.get("content"))
    elif kind in {EventType.ACTION, EventType.EXPLORER_ACTION, EventType.CHECKPOINT}:
        if kind == EventType.CHECKPOINT:
            payload = {"event_type": kind.value, **payload}
        step.actions.append(_safe_event_data(payload))
    elif kind in {EventType.OBSERVATION, EventType.EXPLORER_OBSERVATION}:
        step.observations.append(_safe_event_data(payload))
        if (latency := _command_latency(payload)) is not None:
            step.command_latency_ms = (step.command_latency_ms or 0) + latency
    elif kind == EventType.COMPACTION:
        step.compaction = _safe_event_data(payload)
    elif kind == EventType.ERROR:
        step.errors.append(_safe_event_data(payload))


def _finish_steps(
    steps: dict[int, TrajectoryStep],
    extra_usage: dict[int, dict[str, int | float]] | None = None,
) -> list[TrajectoryStep]:
    extra_usage = extra_usage or {}
    prompt_total = cached_total = 0
    ordered = []
    for number in sorted(steps.keys() | extra_usage.keys()):
        step = steps.get(number)
        usage = _add_usage(step.usage if step else None, extra_usage.get(number)) or {}
        prompt = _integer(usage.get("prompt_tokens")) or 0
        cached = _integer(usage.get("cached_tokens")) or 0
        prompt_total += prompt
        cached_total += cached
        if step is not None:
            step.cumulative_prompt_tokens = prompt_total
            step.cumulative_cached_tokens = cached_total
            own_usage = step.usage or {}
            own_prompt = own_usage.get("prompt_tokens", 0)
            if own_prompt:
                step.step_cache_hit_rate = own_usage.get("cached_tokens", 0) / own_prompt
            ordered.append(step)
    return ordered


@dataclass(slots=True)
class _ExplorerEvents:
    view: ExplorerRunView
    steps: dict[int, TrajectoryStep] = field(default_factory=dict)
    totals: dict[str, int | float] | None = None

    def finish(self) -> None:
        self.view.steps = _finish_steps(self.steps)
        usage = None
        files_read = dict.fromkeys(self.view.files_read)
        for step in self.view.steps:
            usage = _add_usage(usage, step.usage)
            for action in step.actions:
                if action.get("name", action.get("tool")) in ("view_file", "read_file"):
                    args = _mapping(action.get("arguments", action.get("args")))
                    if path := _string(args.get("path")):
                        files_read[path] = None
        self.view.files_read = list(files_read)
        self.view.usage = (usage or {}) | (self.totals or {}) or None


_MAIN_EVENTS = {
    EventType.LLM_RESPONSE,
    EventType.ACTION,
    EventType.OBSERVATION,
    EventType.COMPACTION,
    EventType.ERROR,
    EventType.CHECKPOINT,
}
_EXPLORER_EVENTS = {
    EventType.EXPLORER_STARTED,
    EventType.EXPLORER_LLM_RESPONSE,
    EventType.EXPLORER_ACTION,
    EventType.EXPLORER_OBSERVATION,
    EventType.EXPLORER_FINISHED,
}


def parse_trajectory_file(path: Path) -> TrajectoryView:
    """Parse one event stream, preserving child Explorer timelines and line warnings."""
    view = TrajectoryView()
    steps: dict[int, TrajectoryStep] = {}
    explorers: list[_ExplorerEvents] = []
    active: dict[str | None, _ExplorerEvents] = {}

    for line, event in _jsonl(path, view.parse_warnings):
        number = _integer(event.get("step"))
        try:
            kind = EventType(event.get("event_type"))
            if number is None or number < 0:
                raise ValueError("invalid step")
        except ValueError:
            view.parse_warnings.append(f"line {line}: invalid event type or step")
            continue

        payload = _mapping(event.get("payload"))
        if kind in _MAIN_EVENTS:
            _apply_event(steps, number, kind, event, payload)
        elif kind in _EXPLORER_EVENTS:
            call_id = _string(payload.get("parent_call_id"))
            if kind == EventType.EXPLORER_STARTED or call_id not in active:
                explorer = _ExplorerEvents(ExplorerRunView(number, _string(payload.get("mode"))))
                active[call_id] = explorer
                explorers.append(explorer)
            explorer = active[call_id]
            explorer.view.events_count += 1
            if kind == EventType.EXPLORER_FINISHED:
                explorer.view.report = _string(payload.get("report"))
                files = payload.get("files_read")
                if isinstance(files, list):
                    explorer.view.files_read = [file for file in files if isinstance(file, str)]
                explorer.totals = _usage(
                    {key: payload.get(f"total_{key}") for key in _USAGE_FIELDS}
                )
                explorer.totals = (_usage(event.get("usage")) or {}) | (explorer.totals or {})
                active.pop(call_id)
            elif kind != EventType.EXPLORER_STARTED:
                child_step = _integer(payload.get("explorer_step"))
                _apply_event(
                    explorer.steps,
                    number if child_step is None else child_step,
                    kind,
                    event,
                    payload,
                )

    explorer_usage: dict[int, dict[str, int | float]] = {}
    for explorer in explorers:
        explorer.finish()
        view.explorer_runs.append(explorer.view)
        if explorer.view.usage:
            number = explorer.view.step
            explorer_usage[number] = _add_usage(
                explorer_usage.get(number),
                explorer.view.usage,
            )
    view.steps = _finish_steps(steps, explorer_usage)
    return view
