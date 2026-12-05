from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.dashboard import (
    DashboardStore,
    ExplorerRunView,
    InstanceCompareRow,
    InstanceDetail,
    RunOverview,
    TrajectoryStep,
    TrajectoryView,
    parse_trajectory_file,
)

DJANGO = "django__django-101"
DJANGO_OTHER = "django__django-112"
REQUESTS = "psf__requests-220"
PRIVATE_TEST = "private_test_name_must_not_escape"


def write_json(path: Path, value) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def write_jsonl(path: Path, *rows) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def score(path: Path, *rows, mode="predictions") -> Path:
    return write_json(
        path,
        {
            "mode": mode,
            "total": len(rows),
            "resolved": sum(row.get("resolved") is True for row in rows),
            "instances": rows,
        },
    )


def event(kind, step, payload=None, usage=None):
    return {
        "event_type": kind,
        "step": step,
        "timestamp": "2026-12-02T01:00:00Z",
        "payload": payload or {},
        "usage": usage,
    }


def test_scan_layouts_and_skip_internal_directories(tmp_path):
    write_jsonl(tmp_path / "week4/day3/preflight/agent/results.jsonl", {"instance_id": DJANGO})
    score(tmp_path / "week4/day3/preflight/score/summary.json")
    write_json(tmp_path / "week4/day6/best-of-3/early/selection/decisions.json", [])
    write_json(tmp_path / "week4/day6/best-of-3/early/preflight-selection/decisions.json", [])
    score(tmp_path / "week4/day6/best-of-3/early/preflight-selection/inner/summary.json")
    score(tmp_path / "week4/day6/best-of-3/early/score/summary.json")
    write_jsonl(tmp_path / "week2/repomap/results.jsonl", {"instance_id": REQUESTS})
    score(tmp_path / "week2/repomap-score/summary.json")
    write_json(tmp_path / "week3/ablation/selector/decisions.json", [])
    score(tmp_path / "week3/ablation/selector-score/summary.json")
    write_jsonl(tmp_path / "week1/agent/results.jsonl", {"instance_id": DJANGO})
    write_jsonl(tmp_path / "week1/agent-final/results.jsonl", {"instance_id": DJANGO})
    score(tmp_path / "week1/scored-final/summary.json")
    write_jsonl(tmp_path / "week4/unscored/agent/results.jsonl", {"instance_id": DJANGO})
    write_json(tmp_path / "fix-audit/standalone-selection/decisions.json", [])
    score(tmp_path / "week1/gold/summary.json", mode="gold")
    score(tmp_path / "week1/empty/summary.json", mode="empty")
    score(tmp_path / "week3/rescore/summary.json")
    write_jsonl(tmp_path / "week3/archive/gen/results.jsonl", {"instance_id": DJANGO})
    score(tmp_path / "week3/archive/score/summary.json")
    write_json(tmp_path / "week3/archive2/decisions.json", [])
    write_json(tmp_path / "week3/archive2/selection/decisions.json", [])
    score(tmp_path / "week3/archive2/official/summary.json")
    write_json(tmp_path / "week3/same-dir/decisions.json", [])
    score(tmp_path / "week3/same-dir/summary.json")
    for skipped in (
        "instances",
        "logs",
        "trajectories",
        "verification-cache",
        "tmp",
        "__pycache__",
        ".hidden",
    ):
        score(tmp_path / "week4" / skipped / "internal-run" / "summary.json")
    write_jsonl(tmp_path / "week4/predictions-only/predictions.jsonl")
    store = DashboardStore(tmp_path)
    assert {run.run_id: (run.kind, run.has_score) for run in store.list_runs()} == {
        "fix-audit/standalone-selection": ("selection", False),
        "week1/agent": ("agent", False),
        "week1/agent-final": ("agent", True),
        "week1/empty": ("control", True),
        "week1/gold": ("control", True),
        "week2/repomap": ("agent", True),
        "week3/ablation/selector": ("selection", True),
        "week3/archive": ("agent", True),
        "week3/archive2": ("selection", True),
        "week3/rescore": ("score_only", True),
        "week3/same-dir": ("selection", True),
        "week4/day3/preflight": ("agent", True),
        "week4/day6/best-of-3/early": ("selection", True),
        "week4/unscored": ("agent", False),
    }
    run = store.get_run("week4/unscored")
    assert (run.group, run.label, run.resolved, run.pass_at_1) == ("week4", "unscored", None, None)
    assert not run.has_trajectories
    assert store.get_run("fix-audit/standalone-selection").group == "fix-audit"
    assert DashboardStore(tmp_path / "nonexistent").list_runs() == []


def test_overview_aggregates_currency_usage_mtime_and_repositories(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_USD_TO_CNY", raising=False)
    run_dir = tmp_path / "week4" / "repomap-compaction-preflight"
    results = write_jsonl(
        run_dir / "agent/results.jsonl",
        {
            "instance_id": DJANGO,
            "status": "finished",
            "patch_chars": 8,
            "steps": 4,
            "seconds": 11.5,
            "total_cost_usd": 0.10,
            "total_prompt_tokens": 120,
            "total_cached_tokens": 80,
            "total_completion_tokens": 15,
        },
        {
            "instance_id": DJANGO_OTHER,
            "status": "loop_detected",
            "patch_chars": 0,
            "steps": 6,
            "total_cost_usd": 0.15,
            "total_prompt_tokens": 80,
            "total_completion_tokens": 10,
        },
        {"instance_id": REQUESTS, "patch_chars": 12},
    )
    predictions = write_jsonl(
        run_dir / "agent/predictions.jsonl",
        {"instance_id": DJANGO, "model_name_or_path": "test-model", "model_patch": "abc"},
    )
    trajectory_dir = run_dir / "agent/trajectories"
    trajectory_dir.mkdir()
    summary = score(
        run_dir / "score/summary.json",
        {"instance_id": DJANGO, "status": "resolved", "resolved": True},
        {"instance_id": DJANGO_OTHER, "status": "empty_patch", "resolved": False},
        {"instance_id": REQUESTS, "status": "unresolved", "resolved": False},
    )
    attribution = write_json(run_dir / "error_taxonomy.json", {"E1": 2, "E5": 1})
    for artifact in (results, predictions, attribution):
        os.utime(artifact, (1_700_000_000, 1_700_000_000))
    os.utime(summary, (1_700_000_031, 1_700_000_031))
    run = DashboardStore(tmp_path).get_run("week4/repomap-compaction-preflight")
    assert isinstance(run, RunOverview)
    assert run.model == "test-model"
    assert run.created_at == datetime.fromtimestamp(1_700_000_031, UTC).isoformat()
    assert run.config_tags == ["compaction", "preflight", "repomap"]
    assert (run.total, run.resolved, run.pass_at_1) == (3, 1, pytest.approx(1 / 3))
    assert (run.non_empty, run.empty_patches, run.loop_exits, run.avg_steps) == (2, 1, 1, 5)
    assert (run.prompt_tokens, run.cached_tokens, run.completion_tokens) == (200, 80, 25)
    assert run.cache_hit_rate == 0.4
    assert (run.cost_usd, run.cost_cny, run.cost_per_resolved_cny) == (0.25, 1.8, 1.8)
    assert run.error_taxonomy == {"E1": 2, "E5": 1}
    assert run.by_repo == {
        "django/django": {"resolved": 1, "total": 2},
        "psf/requests": {"resolved": 0, "total": 1},
    }
    assert run.has_score and run.has_trajectories and not run.has_selection
    assert json.loads(json.dumps(run.to_dict()))["by_repo"] == run.by_repo


def test_selection_cost_and_detail_use_counts_and_multiple_models(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_USD_TO_CNY", "8")
    target = tmp_path / "week4/day6/round/early/selection"
    patch = 'a revision with "quotes", \\ escapes and \U0001f680\n'
    write_jsonl(
        target / "predictions.jsonl",
        {"model_patch": patch, "model_name_or_path": "model-a", "instance_id": DJANGO},
        {"instance_id": REQUESTS, "model_name_or_path": "model-b", "model_patch": ""},
    )
    write_jsonl(target / "results.jsonl", {"instance_id": DJANGO, "total_cost_usd": 5})
    write_json(
        target / "sampling.json",
        {
            "early_exit": True,
            "profiles": [
                {"cost_usd": 0.25},
                {"cost_usd": 0.375},
                {},
            ],
        },
    )
    write_json(
        target / "decisions.json",
        [
            {
                "instance_id": DJANGO,
                "selected": 2,
                "early_exit": True,
                "candidates": [
                    {
                        "candidate": 2,
                        "tier": 1,
                        "status": "ok",
                        "regression_status": "clean",
                        "reproduction_status": "fixed",
                        "regressions": [PRIVATE_TEST],
                        "baseline_failures": [PRIVATE_TEST],
                        "candidate_failures": [],
                        "modules": [PRIVATE_TEST],
                        "reproductions": {PRIVATE_TEST: "fixed"},
                    }
                ],
                "review": {
                    "reason": "Small targeted fix",
                    "candidates": [2, PRIVATE_TEST],
                    "used_fallback": False,
                    "tests": [PRIVATE_TEST],
                },
            }
        ],
    )
    score(
        target.parent / "score/summary.json",
        {
            "instance_id": DJANGO,
            "status": "resolved",
            "resolved": True,
        },
    )
    store = DashboardStore(tmp_path)
    run = store.list_runs()[0]
    assert run.model == "model-a, model-b"
    assert run.cost_usd == 0.625
    assert run.cost_cny == run.cost_per_resolved_cny == 5.0
    assert run.config_tags == ["best-of-k", "early-exit"]
    assert (run.non_empty, run.empty_patches) == (1, 1)
    detail = store.load_instance_detail(run.run_id, DJANGO)
    assert isinstance(detail, InstanceDetail)
    assert detail.model_patch == patch
    assert detail.summary["patch_chars"] == len(patch)
    assert detail.summary["selected_candidate"] == 2
    assert detail.summary["selected_tier"] == 1
    assert detail.summary["early_exit"] is True
    assert detail.summary["review_reason"] == "Small targeted fix"
    assert detail.selection["candidates"] == [
        {
            "candidate": 2,
            "tier": 1,
            "status": "ok",
            "regression_status": "clean",
            "reproduction_status": "fixed",
            "regression_count": 1,
            "baseline_failure_count": 1,
            "candidate_failure_count": 0,
        }
    ]
    assert detail.selection["review"]["candidates"] == [2]
    assert PRIVATE_TEST not in json.dumps(detail.to_dict())


def test_compare_rows_align_statuses_and_expose_only_test_counts(tmp_path):
    first = tmp_path / "week2" / "a"
    write_jsonl(
        first / "results.jsonl",
        {"instance_id": DJANGO, "steps": 12, "seconds": 3, "patch_chars": 8},
        {"instance_id": REQUESTS, "status": "finished", "patch_chars": 3},
        {"instance_id": "repo__other-400", "status": "error", "patch_chars": 0},
        {"instance_id": "repo__other-401", "status": "finished", "patch_chars": 0},
    )
    score(
        tmp_path / "week2/a-score/summary.json",
        {
            "instance_id": DJANGO,
            "status": "resolved",
            "resolved": True,
            "fail_to_pass": {"success": [PRIVATE_TEST], "failure": []},
            "pass_to_pass": {"success": [PRIVATE_TEST, PRIVATE_TEST], "failure": []},
            "observed_f2p_failures": [PRIVATE_TEST],
        },
    )
    score(
        tmp_path / "week2/b/summary.json",
        {
            "instance_id": DJANGO,
            "status": "unresolved",
            "resolved": False,
            "fail_to_pass": {"success": [], "failure": [PRIVATE_TEST]},
            "p2p_passed": 4,
            "p2p_total": 6,
        },
        {"instance_id": DJANGO_OTHER, "status": "timeout", "resolved": False},
    )
    store = DashboardStore(tmp_path)
    first_id, second_id = "week2/a", "week2/b"
    rows = {row.instance_id: row for row in store.compare_runs([first_id, second_id])}
    assert isinstance(rows[DJANGO], InstanceCompareRow) and rows[DJANGO].repo == "django/django"
    passed, failed = rows[DJANGO].per_run.values()
    counts = ("f2p_passed", "f2p_total", "p2p_passed", "p2p_total")
    assert [passed[key] for key in counts] == [1, 1, 2, 2]
    assert [failed[key] for key in counts] == [0, 1, 4, 6]
    assert (passed["status"], passed["resolved"], passed["steps"], passed["seconds"]) == (
        "PASS",
        True,
        12,
        3,
    )
    assert (failed["status"], failed["resolved"]) == ("FAIL", False)
    assert rows[DJANGO_OTHER].per_run[first_id] == dict.fromkeys(passed) | {"status": "MISSING"}
    assert rows[DJANGO_OTHER].per_run[second_id]["status"] == "ERROR"
    assert rows[REQUESTS].per_run[first_id]["status"] == "UNSCORED"
    assert rows["repo__other-400"].per_run[first_id]["status"] == "ERROR"
    assert rows["repo__other-401"].per_run[first_id]["status"] == "EMPTY"
    assert PRIVATE_TEST not in json.dumps([row.to_dict() for row in rows.values()])
    assert PRIVATE_TEST not in json.dumps(store.load_instance_detail(first_id, DJANGO).to_dict())
    assert store.compare_runs([]) == []
    passed["status"] = "modified"
    assert store.compare_runs([first_id])[0].per_run[first_id]["status"] == "PASS"


def test_load_detail_parses_only_requested_patch_and_trajectory(tmp_path, monkeypatch):
    base = tmp_path / "week4/test/agent"
    write_jsonl(
        base / "results.jsonl",
        {"instance_id": DJANGO, "trajectory": "trajectories/resumed.jsonl"},
        {"instance_id": REQUESTS},
    )
    write_jsonl(
        base / "predictions.jsonl",
        {"instance_id": REQUESTS, "model_patch": "unrequested patch"},
        {"instance_id": DJANGO, "model_patch": "wanted patch"},
    )
    wanted = write_jsonl(base / "trajectories/resumed.jsonl", event("action", 1))
    unwanted = write_jsonl(base / f"trajectories/{REQUESTS}.jsonl", event("action", 1))
    opened = []
    decoded_patches = []
    original_open, original_loads = Path.open, json.loads

    def track_open(path, *args, **kwargs):
        opened.append(path)
        return original_open(path, *args, **kwargs)

    def track_decode(value, *args, **kwargs):
        decoded = original_loads(value, *args, **kwargs)
        if isinstance(decoded, dict) and "model_patch" in decoded:
            decoded_patches.append(decoded["model_patch"])
        return decoded

    monkeypatch.setattr(Path, "open", track_open)
    monkeypatch.setattr(json, "loads", track_decode)
    store = DashboardStore(tmp_path)
    run = store.list_runs()[0]
    assert run.has_trajectories
    assert store.compare_runs([run.run_id])[0].per_run[run.run_id]["patch_chars"] == 12
    assert wanted not in opened and unwanted not in opened
    assert decoded_patches == []
    detail = store.load_instance_detail(run.run_id, DJANGO)
    assert detail.model_patch == "wanted patch"
    assert detail.trajectory.steps[0].step == 1
    assert wanted in opened and unwanted not in opened
    assert decoded_patches == ["wanted patch"]


def test_trajectory_groups_explorer_and_steps_and_skips_damaged_lines(tmp_path):
    path = write_jsonl(
        tmp_path / "events.jsonl",
        event("task_started", 0),
        event("explorer_started", 0, {"mode": "preflight", "parent_call_id": "call-1"}),
        event(
            "explorer_llm_response",
            0,
            {"parent_call_id": "call-1", "explorer_step": 1},
            {"prompt_tokens": 7, "completion_tokens": 4},
        ),
        event(
            "explorer_action",
            0,
            {
                "parent_call_id": "call-1",
                "explorer_step": 1,
                "name": "view_file",
                "arguments": {"path": "src/module.py"},
            },
        ),
        event(
            "explorer_observation",
            0,
            {
                "parent_call_id": "call-1",
                "explorer_step": 1,
                "tool": "view_file",
                "content": "file contents",
            },
        ),
        event(
            "explorer_finished",
            0,
            {
                "parent_call_id": "call-1",
                "explorer_step": 1,
                "report": "look at module.py",
                "total_prompt_tokens": 7,
                "total_completion_tokens": 4,
            },
        ),
        event(
            "llm_response",
            1,
            {"reasoning_content": "think", "content": "act"},
            {"prompt_tokens": 20, "cached_tokens": 10},
        ),
        event("action", 1, {"tool": "run_command", "args": {"command": "make lint"}}),
        event(
            "observation",
            1,
            {
                "tool": "run_command",
                "content": "exit_code=0 duration_ms=123\noutput",
                "metadata": {"test_names": [PRIVATE_TEST]},
            },
        ),
        event(
            "compaction",
            2,
            {"estimated_tokens_before": 20, "estimated_tokens_after": 5},
            {"prompt_tokens": 10},
        ),
    )
    with path.open("ab") as stream:
        stream.write(b"{ broken }\n\xff\n[]\n")
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event("llm_response", 2, {"content": "done"})) + "\n")
        stream.write(json.dumps(event("error", 2, {"message": "timeout"})) + "\n")
    view = parse_trajectory_file(path)
    assert isinstance(view, TrajectoryView)
    first, second = view.steps
    assert isinstance(first, TrajectoryStep)
    assert (first.step, first.reasoning, first.content) == (1, "think", "act")
    assert first.timestamp == "2026-12-02T01:00:00Z"
    assert first.actions[0]["tool"] == "run_command"
    assert first.command_latency_ms == 123
    assert first.cumulative_prompt_tokens == 27
    assert first.cumulative_cached_tokens == 10
    assert first.step_cache_hit_rate == 0.5
    assert (second.step, second.content, second.cumulative_prompt_tokens) == (2, "done", 37)
    assert second.compaction["estimated_tokens_after"] == 5
    assert second.step_cache_hit_rate == 0
    assert second.errors == [{"message": "timeout"}]
    (explorer,) = view.explorer_runs
    assert isinstance(explorer, ExplorerRunView)
    assert (explorer.step, explorer.mode, explorer.events_count) == (0, "preflight", 5)
    assert explorer.files_read == ["src/module.py"]
    assert explorer.steps[0].observations[0]["content"] == "file contents"
    assert explorer.report == "look at module.py"
    assert explorer.usage == {"prompt_tokens": 7, "completion_tokens": 4}
    assert view.parse_warnings == [f"line {line}: invalid JSON object" for line in (11, 12, 13)]
    assert PRIVATE_TEST not in json.dumps(view.to_dict())


@pytest.mark.parametrize("iid", ["../outside", "team/repo", "..", ".", "é", "x\n", r"a\b"])
def test_rejects_invalid_instance_ids(tmp_path, iid):
    write_jsonl(tmp_path / "run/results.jsonl", {"instance_id": DJANGO})
    with pytest.raises(ValueError, match="instance_id"):
        DashboardStore(tmp_path).load_instance_detail("run", iid)


@pytest.mark.parametrize("run_id", ["../outside", "run/../run", "./run", "/run"])
def test_queries_use_only_registered_runs(tmp_path, run_id):
    write_jsonl(tmp_path / "run/results.jsonl", {"instance_id": DJANGO})
    store = DashboardStore(tmp_path)
    with pytest.raises(KeyError):
        store.get_run(run_id)
    with pytest.raises(KeyError):
        store.compare_runs(["run", run_id])
    with pytest.raises(KeyError):
        store.load_instance_detail(run_id, DJANGO)


@pytest.mark.parametrize("escape", ["relative", "absolute", "symlink", "default_symlink"])
def test_trajectory_cannot_escape_run_even_to_another_registered_run(tmp_path, escape):
    escaped = write_jsonl(tmp_path / "other/events.jsonl", event("llm_response", 1))
    write_jsonl(tmp_path / "other/results.jsonl", {"instance_id": DJANGO})
    base = tmp_path / "run/agent"
    fallback = write_jsonl(base / f"trajectories/{DJANGO}.jsonl", event("llm_response", 1))
    name = "../../other/events.jsonl"
    if escape == "absolute":
        name = str(escaped)
    elif escape == "symlink":
        name = "trajectories/linked.jsonl"
        (base / name).symlink_to(escaped)
    elif escape == "default_symlink":
        name = None
        fallback.unlink()
        fallback.symlink_to(escaped)
    write_jsonl(base / "results.jsonl", {"instance_id": DJANGO, "trajectory": name})

    store = DashboardStore(tmp_path)
    assert len(store.compare_runs(["run", "other"])) == 1
    with pytest.raises(ValueError):
        store.load_instance_detail("run", DJANGO)


def test_scan_ignores_symlinked_artifacts(tmp_path):
    runs = tmp_path / "runs"
    outside = write_jsonl(tmp_path / "external/results.jsonl", {"instance_id": DJANGO})
    runs.mkdir()
    (runs / "external").symlink_to(outside.parent, target_is_directory=True)
    (runs / "run").mkdir()
    (runs / "run/results.jsonl").symlink_to(outside)
    assert DashboardStore(runs).list_runs() == []


def test_legacy_attribution_and_missing_optional_artifacts(tmp_path):
    write_jsonl(
        tmp_path / "week3/ablation/results.jsonl",
        {"instance_id": DJANGO, "status": "finished"},
    )
    write_json(
        tmp_path / "week3/day3/attribution.json",
        {
            "ablation": {DJANGO: {"category": "E1", "evidence": [PRIVATE_TEST]}},
        },
    )
    malformed = write_json(tmp_path / "week3/ablation-score/summary.json", {})
    malformed.write_text("{truncated", encoding="utf-8")
    store = DashboardStore(tmp_path)
    (run,) = store.list_runs()
    assert not run.has_score
    assert (run.resolved, run.pass_at_1, run.cache_hit_rate, run.avg_steps) == (None,) * 4
    assert run.error_taxonomy == {"E1": 1}
    detail = store.load_instance_detail(run.run_id, DJANGO)
    assert detail.model_patch == ""
    assert detail.trajectory is None
    assert detail.selection is None
    assert detail.summary["status"] == "UNSCORED"
    assert PRIVATE_TEST not in json.dumps(run.to_dict())


def test_fallback_trajectory_and_prediction_offsets_after_malformed_lines(tmp_path):
    base = tmp_path / "run"
    write_jsonl(
        base / "results.jsonl",
        {"instance_id": DJANGO, "trajectory": "trajectories/missing.jsonl"},
    )
    predictions = base / "predictions.jsonl"
    with predictions.open("wb") as stream:
        stream.write(b"broken\n")
        stream.write(json.dumps({"instance_id": DJANGO, "model_patch": "old"}).encode() + b"\n")
        stream.write(b"\xff\n")
        stream.write(json.dumps({"instance_id": DJANGO, "model_patch": "latest"}).encode() + b"\n")
    write_jsonl(base / f"trajectories/{DJANGO}.jsonl", event("llm_response", 1))
    store = DashboardStore(tmp_path)
    detail = store.load_instance_detail("run", DJANGO)
    assert detail.model_patch == "latest"
    assert detail.summary["patch_chars"] == 6
    assert detail.trajectory.steps[0].step == 1
    with pytest.raises(KeyError):
        store.load_instance_detail("run", REQUESTS)
