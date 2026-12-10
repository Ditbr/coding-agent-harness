from __future__ import annotations

import json
import re
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from urllib.parse import quote, urlencode

import pytest

from harness.dashboard import DashboardStore, create_dashboard_server, export_dashboard

A = "week4/day3/a"
B = "week4/day6/b"
CONTROL = "week4/gold"
GAIN = "django__django-11"
FAIL = "django__django-12"
PASS = "psf__requests-21"
TRACKED = "psf__requests-22"
PAYLOAD = "<script>alert(1)</script><!--<ScRiPt></sCrIpT>"


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


@pytest.fixture
def runs(tmp_path):
    root = tmp_path / "runs"
    for run, gain in ((A, False), (B, True)):
        instances = [
            {"instance_id": GAIN, "resolved": gain},
            {"instance_id": FAIL, "resolved": False},
            {"instance_id": PASS, "resolved": True},
            {"instance_id": TRACKED, "resolved": True},
        ]
        write_json(root / run / "score/summary.json", {"mode": "predictions", "instances": instances})
        write_jsonl(root / run / "agent/results.jsonl", [
            {"instance_id": row["instance_id"], "steps": 2, "total_cost_usd": 0.04}
            for row in instances
        ])
        write_jsonl(root / run / "agent/predictions.jsonl", [
            {"instance_id": GAIN, "model_patch": "-old\n+" + PAYLOAD},
        ])
    write_json(root / B / "agent/decisions.json", [
        {"instance_id": GAIN, "selected": 1, "review": {"reason": PAYLOAD + r"\u003c/"}}
    ])
    for run, instance in ((A, GAIN), (B, GAIN), (B, TRACKED)):
        write_jsonl(root / run / f"agent/trajectories/{instance}.jsonl", [{
            "step": 1,
            "event_type": "llm_response",
            "payload": {"reasoning_content": PAYLOAD},
        }])
    write_json(root / CONTROL / "summary.json", {
        "mode": "gold", "instances": [{"instance_id": GAIN, "resolved": True}],
    })
    write_jsonl(root / CONTROL / "predictions.jsonl", [
        {"instance_id": GAIN, "model_patch": "synthetic control diff"},
    ])
    return root


@contextmanager
def running_server(runs):
    with create_dashboard_server(runs, port=0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join(timeout=5)


def request(port, target, method="GET"):
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, target)
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def test_remote_bind_requires_explicit_opt_in(tmp_path):
    runs_dir = tmp_path / "runs"
    with pytest.raises(ValueError, match="non-loopback host without allow_remote=True"):
        create_dashboard_server(runs_dir, host="0.0.0.0", port=0)
    with create_dashboard_server(runs_dir, host="0.0.0.0", port=0, allow_remote=True) as server:
        assert server.server_address == ("0.0.0.0", server.server_port)
        assert server.server_port > 0


def test_http_routes_are_read_only_and_lazy(runs, monkeypatch):
    calls = []
    original = DashboardStore.load_instance_detail

    def track_detail(store, run, instance):
        calls.append((run, instance))
        return original(store, run, instance)

    monkeypatch.setattr(DashboardStore, "load_instance_detail", track_detail)
    with running_server(runs) as port:
        code, headers, html = request(port, "/")
        assert code == 200
        assert request(port, "/index.html")[2] == html
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Content-Security-Policy"] == (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'"
            "; frame-ancestors 'none'"
        )
        assert b"Ablation Overview" in html
        assert not re.search(rb"(?:src|href)\s*=\s*['\"](?:https?:)?//", html)
        assert not re.search(rb"@import|url\(['\"]?(?:https?:)?//|\.innerHTML", html)
        assert b"node.textContent" in html
        head_code, head_headers, head_body = request(port, "/", "HEAD")
        assert head_code == 200 and head_body == b""
        assert head_headers["Content-Length"] == str(len(html))

        code, _, raw = request(port, "/api/runs")
        assert code == 200
        assert {run["run_id"] for run in json.loads(raw)["runs"]} == {A, B, CONTROL}
        code, headers, raw = request(port, "/api/compare?" + urlencode({"runs": f"{A},{B}"}))
        assert code == 200 and headers["Content-Type"] == "application/json; charset=utf-8"
        data = json.loads(raw)
        assert [run["run_id"] for run in data["runs"]] == [A, B]
        row = next(row for row in data["rows"] if row["instance_id"] == GAIN)
        assert [row["per_run"][run]["status"] for run in (A, B)] == ["FAIL", "PASS"]
        assert not calls

        targets = [
            f"/api/runs/{B}/instances/{GAIN}",
            f"/api/runs/{quote(B, safe='')}%2Finstances%2F{GAIN}",
            "/api/instance?" + urlencode({"run": B, "instance": GAIN}),
        ]
        for target in targets:
            code, _, raw = request(port, target)
            assert code == 200
            assert json.loads(raw)["trajectory"]["steps"][0]["reasoning"] == PAYLOAD
        assert calls == [(B, GAIN)] * len(targets)


def test_dashboard_is_bilingual_and_self_contained(runs):
    with running_server(runs) as port:
        code, _, body = request(port, "/?lang=zh-CN&theme=dark")
    assert code == 200
    html = body.decode("utf-8")
    dictionaries = re.search(r'const I18N = \{\s*"zh-CN": \{(.*?)\},\s*en: \{(.*?)\n  \}', html, re.DOTALL)
    assert dictionaries is not None
    chinese, english = dictionaries.groups()
    for language, labels in (
        (chinese, ("消融实验总览", "实例差异与判定矩阵", "轨迹回放")),
        (english, ("Ablation Overview", "Instance Diff & Verdict Matrix", "Trajectory Replay")),
    ):
        for label in labels:
            assert label in language
    keys = [re.findall(r"^    (\w+):", dictionary, re.MULTILINE) for dictionary in (chinese, english)]
    assert len(keys[0]) == len(set(keys[0]))
    assert sorted(keys[0]) == sorted(keys[1])
    assert all(key in keys[0] for key in re.findall(r'data-i18n(?:-[a-z-]+)?="(\w+)"', html))
    assert "innerHTML" not in html
    assert not re.search(r"\b(?:src|href)\s*=|@import|\burl\s*\(", html, re.IGNORECASE)


def test_dashboard_theme_queries_serve_self_contained_palettes(runs):
    themes = {
        "obsidian": ("#0d0f12", "#d97757"),
        "dark": ("#0d0f12", "#d97757"),
        "slate": ("#0b0f17", "#5b9cff"),
        "forest": ("#0a100e", "#34d399"),
        "violet": ("#0e0c15", "#a78bfa"),
        "paper": ("#f6f4ef", "#c85e3a"),
    }
    with running_server(runs) as port:
        code, _, default = request(port, "/")
        assert code == 200
        for theme, (canvas, accent) in themes.items():
            code, _, body = request(port, "/?" + urlencode({"lang": "en", "theme": theme}))
            assert code == 200
            assert body == default
            selector = rf':root\[data-theme="{theme}"\]'
            if theme in {"obsidian", "dark"}:
                selector = rf':root:is\([^)]*\[data-theme="{theme}"\][^)]*\)'
            palette = re.search(selector + r"\s*\{([^}]+)\}", body.decode())
            assert palette is not None
            for token, color in (("canvas", canvas), ("accent", accent)):
                assert f"--{token}: {color}" in palette[1]
            for token in ("heatmap-low", "heatmap-high", "frontier", "replay-cache"):
                assert f"--{token}:" in palette[1]
    html = default.decode()
    assert re.search(r":root\s*\{\s*color-scheme: light;", html)
    assert "<html lang=\"en\">" in html
    assert 'const requestedTheme = params.get("theme");' in html
    assert 'event.data?.type === "harness:set-theme"' in html


def test_dashboard_message_listener_checks_parent_and_allowed_origins(runs):
    with running_server(runs) as port:
        code, _, body = request(port, "/")
    assert code == 200
    listener = re.search(
        r'window\.addEventListener\("message", event => \{(.*?)\n\}\);', body.decode(), re.DOTALL,
    )
    assert listener is not None
    source_check, origin_check, language, theme = listener[1].strip().splitlines()
    assert "event.source !== window.parent) return;" in source_check
    assert origin_check.strip() == (
        'if (event.origin !== "harness-studio://workbench" && event.origin !== window.location.origin) return;'
    )
    assert "setLanguage(event.data.lang)" in language
    assert "setTheme(event.data.theme)" in theme


def test_http_rejects_unsafe_routes_and_non_read_methods(runs):
    cases = {
        "/api/runs/../instances/i": 400,
        "/api/runs/%2e%2e/instances/i": 400,
        "/api/runs/%2F..%2Foutside/instances/i": 400,
        "/api/runs/week4\\x/instances/i": 400,
        "/api/runs/week4%5cx/instances/i": 400,
        "/api/runs/week4%00x/instances/i": 400,
        "/api/runs/week4%7Fx/instances/i": 400,
        "/api/runs/%GG/instances/i": 400,
        "//api/runs": 400,
        f"/api/runs/{A}/instances/invalid%2Fi": 400,
        f"/api/runs/{A}/instances/": 400,
        f"/api/runs/{A}/instances/missing": 404,
        "/api/runs/unregistered/instances/i": 404,
        "/api/instance?run=%2e%2e%2Fx&instance=i": 400,
        f"/api/instance?run={A}&instance=%C3%A9": 400,
        f"/api/instance?run={A}&instance=i%0a": 400,
        f"/api/instance?run={A}&instance=i&instance=j": 400,
        "/api/compare": 400,
        f"/api/compare?runs={A},": 400,
        f"/api/compare?runs={A},missing": 404,
        "/arbitrary.json": 404,
    }
    with running_server(runs) as port:
        for target, expected in cases.items():
            status, headers, body = request(port, target)
            assert status == expected, target
            assert headers["X-Content-Type-Options"] == "nosniff"
            assert "error" in json.loads(body)
        for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CUSTOM"):
            code, headers, _ = request(port, "/api/runs", method)
            assert code == 405 and headers["Allow"] == "GET, HEAD"
        assert request(port, "/missing", "HEAD")[2] == b""


@pytest.mark.parametrize(
    ("mode", "limit", "count", "trajectories"),
    [("none", 30, 0, 0), ("diffs", 0, 2, 2), ("top", 1, 1, 1), ("top", 0, 0, 0),
     ("top", 5, 5, 3), ("all", 0, 8, 3)],
)
def test_export_modes(runs, tmp_path, mode, limit, count, trajectories):
    destination = tmp_path / "export"
    summary = export_dashboard(
        runs_dir=runs, out_dir=destination, include_trajectories=mode, max_trajectories=limit,
    )
    assert summary.to_dict() == {
        "out_dir": str(destination), "runs_exported": 2, "instances_exported": count,
        "trajectories_exported": trajectories, "include_trajectories": mode, "files": summary.files,
    }
    files = {path.relative_to(destination).as_posix() for path in destination.rglob("*") if path.is_file()}
    assert set(summary.files) == files
    assert len(files) == count + 4
    payloads = {name: json.loads((destination / name).read_bytes()) for name in files if name.endswith(".json")}
    assert [run["run_id"] for run in payloads["data/overview.json"]["runs"]] == [A, B]
    assert len(payloads["data/compare.json"]["rows"]) == 4
    manifest = payloads["data/manifest.json"]
    assert set(manifest["run_slugs"]) == {A, B}
    for run_id, by_instance in manifest["instances"].items():
        slug = manifest["run_slugs"][run_id]
        assert re.fullmatch(r"[a-z0-9_-]+", slug)
        for iid, filename in by_instance.items():
            assert filename == f"data/instances/{slug}/{iid}.json"
            assert payloads[filename]["instance_id"] == iid
    if mode == "diffs":
        assert [list(mapping) for mapping in manifest["instances"].values()] == [[GAIN], [GAIN]]
    if mode == "top" and limit == 1:
        assert list(manifest["instances"][A]) == [GAIN]
    if mode == "top" and limit == 5:
        assert set(manifest["instances"][B]) == {GAIN, FAIL, TRACKED}


def test_export_path_matching_static_bootstrap_and_clean_replacement(runs, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    destination = tmp_path / "export"
    ids = [str(runs / B), "runs/" + A, "./" + A]
    summary = export_dashboard(
        runs_dir=runs, run_ids=ids, out_dir=destination, include_trajectories="all",
    )
    assert summary.runs_exported == 2
    html = (destination / "index.html").read_text(encoding="utf-8")
    bootstrap = re.search(r'<script id="dashboard-static-data" type="application/json">(.*?)</script>', html)
    assert bootstrap
    data = bootstrap[1]
    assert r"<\/script>" in data and "</script" not in data.lower()
    assert "<script" not in data.lower() and "<!--" not in data
    embedded = json.loads(data)
    assert [run["run_id"] for run in embedded["overview"]["runs"]] == [B, A]
    assert any(row["per_run"][B]["review_reason"] == PAYLOAD + r"\u003c/" for row in embedded["compare"]["rows"])
    detail = embedded["manifest"]["instances"][B][GAIN]
    assert json.loads((destination / detail).read_bytes())["trajectory"]["steps"][0]["reasoning"] == PAYLOAD
    with pytest.raises(ValueError, match="Unknown run"):
        export_dashboard(runs_dir=runs, run_ids=["missing"], out_dir=destination)
    assert (destination / detail).is_file()
    export_dashboard(runs_dir=runs, out_dir=destination, include_trajectories="none")
    assert not (destination / detail).exists()
    assert not (destination / "data/instances").exists()
    with pytest.raises(ValueError, match="outside the runs directory"):
        export_dashboard(runs_dir=runs, out_dir=runs / "export")


def test_gold_only_fallback_never_opens_reference_predictions(runs, tmp_path, monkeypatch):
    gold_root = tmp_path / "gold-runs"
    gold_root.mkdir()
    (runs / CONTROL).rename(gold_root / "gold")

    original = Path.open

    def safe_open(path, *args, **kwargs):
        assert path != gold_root / "gold/predictions.jsonl"
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", safe_open)
    summary = export_dashboard(runs_dir=gold_root, out_dir=tmp_path / "export", include_trajectories="all")
    assert summary.runs_exported == summary.instances_exported == 1
    with running_server(gold_root) as port:
        code, _, raw = request(port, f"/api/runs/gold/instances/{GAIN}")
        assert code == 200 and json.loads(raw)["model_patch"] == ""
