"""Regression coverage for the large repository hot paths."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from harness.events.schema import Event, EventType
from harness.events.stream import EventStream, JsonlTrajectoryLogger
from harness.repomap.mapper import RepoMapper
from harness.runtime.local import LocalWorkspaceRuntime
from harness.runtime.search import search_files


@pytest.mark.parametrize(
    ("query", "glob", "limit"),
    [
        ("rare", "*.py", 1),
        ("r[ae]re|absent", "pkg/*.py", 2),
        ("^rare$", "*.py", 50),
        ("rare$", "", 50),
        (r"\Arare\Z", "*.py", 3),
        (r"\brare\b", "*.py", 0),
        (r"(?<!x)rare(?=$)", "*.py", 50),
        (r"(?m)^rare$", "*.py", 50),
        (r".*+rare", "*.py", 50),
        ("[rare", "*.py", 50),
        ("^$", "*.py", 50),
        ("", "*.py", 50),
        ("rare\r\nrare", "*.py", 50),
    ],
)
def test_search_prefilter_matches_line_by_line(query, glob, limit):
    files = {
        "pkg/a.py": "xrare\r\nrare\r\nrare ending\n[rare\rrare\vrare\u2028rare\u2029",
        "b.py": "\nrare\n\n" + " " * 20 + "rare" * 100,
        "empty.py": "",
        "notes.txt": "rare",
    }
    try:
        pattern = re.compile(query)
    except re.error:
        pattern = re.compile(re.escape(query))
    total = 0
    counts = {}
    excerpts = {}
    for path, text in files.items():
        if glob and not (fnmatch.fnmatch(path, glob) or fnmatch.fnmatch(Path(path).name, glob)):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if pattern.search(line):
                counts[path] = counts.get(path, 0) + 1
                total += 1
                if total <= limit:
                    excerpts.setdefault(path, []).append((number, line.strip()[:160]))
    assert search_files(query, glob, files, files.__getitem__, limit) == (total, counts, excerpts)


def test_search_skips_splitting_files_without_a_possible_match():
    class UnmatchedText(str):
        def splitlines(self, *args, **kwargs):
            pytest.fail("a file without any possible match was split into lines")

    files = {"miss.py": UnmatchedText("nothing\r\nhere"), "match.py": "a\r\nrare\r\n"}
    assert search_files("r[ae]re", "*.py", files, files.__getitem__, 10) == (
        1, {"match.py": 1}, {"match.py": [(2, "rare")]},
    )


@pytest.mark.skipif(os.open not in os.supports_dir_fd, reason="Requires POSIX file opening")
def test_local_search_avoids_resolving_regular_files(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "real.py").write_bytes(b"first\r\nrare\r\n")
    (root / "inside.py").symlink_to("real.py")
    outside = tmp_path / "outside.py"
    outside.write_text("rare", encoding="utf-8")
    (root / "outside.py").symlink_to(outside)
    runtime = LocalWorkspaceRuntime(root)
    resolve = runtime._resolve_safe
    resolved = []

    def record(path):
        resolved.append(path)
        return resolve(path)

    monkeypatch.setattr(runtime, "_resolve_safe", record)
    assert runtime.search("^rare$", ".", "*.py", 50) == (
        2, {"inside.py": 1, "real.py": 1}, {"inside.py": [(2, "rare")], "real.py": [(2, "rare")]},
    )
    assert resolved == [".", "inside.py"]
    with pytest.raises(PermissionError):
        runtime.search("rare", "outside.py", "*.py", 50)


def test_ranked_map_reuses_unchanged_index_and_rebuilds_after_edits(tmp_path, monkeypatch):
    a = tmp_path / "a.py"
    a.write_text("def before():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text(
        "from a import before\n\ndef caller():\n    return before()\n", encoding="utf-8",
    )
    runtime = LocalWorkspaceRuntime(tmp_path)
    mapper = RepoMapper(runtime)
    expected_warm = RepoMapper(runtime).build_ranked_map("caller")
    index = mapper._index_python
    indexed = []

    def record(root):
        indexed.append(root)
        return index(root)

    monkeypatch.setattr(mapper, "_index_python", record)
    assert "def before()" in mapper.build_ranked_map("before")
    assert len(indexed) == 2
    assert mapper.build_ranked_map("caller") == expected_warm
    assert len(indexed) == 2

    timestamps = a.stat()
    a.write_text("def edited():\n    return 1\n", encoding="utf-8")
    os.utime(a, ns=(timestamps.st_atime_ns, timestamps.st_mtime_ns))
    assert a.stat().st_size == timestamps.st_size
    assert a.stat().st_mtime_ns == timestamps.st_mtime_ns
    edited = mapper.build_ranked_map("edited")
    assert edited == RepoMapper(runtime).build_ranked_map("edited")
    assert "def edited()" in edited and "def before()" not in edited
    assert len(indexed) == 3

    added = tmp_path / "z.py"
    added.write_text("class Added:\n    pass\n", encoding="utf-8")
    updated = mapper.build_ranked_map("Added")
    assert updated == RepoMapper(runtime).build_ranked_map("Added")
    assert "class Added" in updated
    assert len(indexed) == 4

    added.unlink()
    updated = mapper.build_ranked_map("Added")
    assert updated == RepoMapper(runtime).build_ranked_map("Added")
    assert "class Added" not in updated
    assert len(indexed) == 4


def make_event(step: int) -> Event:
    return Event("test-run", "synthetic", step, EventType.ACTION, payload={"text": "合成"})


def test_trajectory_reuses_append_handle_and_is_immediately_visible(tmp_path, monkeypatch):
    path = tmp_path / "nested" / "trajectory.jsonl"
    opens = []
    original_open = Path.open

    def record(self, mode="r", *args, **kwargs):
        file = original_open(self, mode, *args, **kwargs)
        if self == path and mode == "a":
            opens.append(file)
        return file

    monkeypatch.setattr(Path, "open", record)
    stream = EventStream()
    with JsonlTrajectoryLogger(path) as logger:
        stream.subscribe(logger)
        for step in range(1000):
            stream.publish(make_event(step))
            if step == 0:
                assert JsonlTrajectoryLogger.load(path) == [stream.events[0].to_dict()]
        assert len(opens) == 1 and not opens[0].closed
        assert JsonlTrajectoryLogger.load(path) == [event.to_dict() for event in stream.events]

    assert opens[0].closed
    logger.close()
    stream.publish(make_event(1000))
    assert len(opens) == 2
    assert JsonlTrajectoryLogger.load(path)[-1]["step"] == 1000
    logger.close()
    assert opens[1].closed


def test_trajectory_follows_path_replacement_and_recreation(tmp_path):
    path = tmp_path / "trajectory.jsonl"
    rotated = tmp_path / "rotated.jsonl"
    first, second, third, fourth = (make_event(i) for i in range(4))
    with JsonlTrajectoryLogger(path) as logger:
        logger(first)
        path.rename(rotated)
        path.write_text(json.dumps(second.to_dict()) + "\n", encoding="utf-8")
        logger(third)
        assert JsonlTrajectoryLogger.load(rotated) == [first.to_dict()]
        assert JsonlTrajectoryLogger.load(path) == [second.to_dict(), third.to_dict()]
        path.unlink()
        logger(fourth)
        assert JsonlTrajectoryLogger.load(path) == [fourth.to_dict()]


def test_benchmark_cli_generates_and_compares_reports(tmp_path):
    root = Path(__file__).resolve().parents[1]
    baseline = tmp_path / "baseline"
    optimized = tmp_path / "optimized"
    command = [
        sys.executable, str(root / "scripts" / "benchmark_large_repo.py"),
        "--num-files", "40", "--runs", "2",
    ]
    subprocess.run([*command, "--out-dir", str(baseline)], cwd=root, check=True, timeout=60)
    baseline_json = baseline / "benchmark_report.json"
    subprocess.run(
        [*command, "--out-dir", str(optimized), "--compare-baseline", str(baseline_json)],
        cwd=root, check=True, timeout=60,
    )

    before = json.loads(baseline_json.read_text(encoding="utf-8"))
    after = json.loads((optimized / "benchmark_report.json").read_text(encoding="utf-8"))
    assert (before["num_files"], before["runs"], before["seed"]) == (40, 2, 42)
    assert set(before["workloads"]) == {
        "workspace_list", "search_code", "repomap_ast", "repomap_ranked_cold",
        "repomap_ranked_warm", "event_stream_jsonl",
    }
    assert after["workloads"]["workspace_list"]["output"]["file_count"] == 41
    assert after["workloads"]["search_code"]["output"]["hit_count"] == 1
    assert after["workloads"]["event_stream_jsonl"]["output"]["line_count"] == 10_000
    for name, result in before["workloads"].items():
        assert 0 < result["min_ms"] <= result["p50_ms"] <= result["p95_ms"] <= result["max_ms"]
        assert len(result["samples_ms"]) == 2
        assert result["peak_memory_mb"] > 0
        assert len(result["output"]["sha256"]) == 64
        assert result["output"] == after["workloads"][name]["output"]
        comparison = after["comparison"][name]
        assert comparison["output_matches"]
        assert comparison["p50"]["speedup"] > 0
        assert comparison["p95"]["speedup"] > 0
    assert "Before/After" not in (baseline / "benchmark_report.md").read_text(encoding="utf-8")
    markdown = (optimized / "benchmark_report.md").read_text(encoding="utf-8")
    assert "Before/After" in markdown and markdown.count("| PASS |") == 6
