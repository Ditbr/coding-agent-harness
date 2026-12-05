"""Tests for the coding-harness CLI."""

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from harness import __main__ as cli
from harness.agent.controller import AgentRunResult


def _init_repo(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=tmp_path, check=True)
    (tmp_path / "app.py").write_text("def greet(name: str) -> str:\n    return f'hi {name}'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=tmp_path, check=True)
    return tmp_path


def test_cli_repomap_uses_ranked_map_with_query_and_focus(tmp_path, capsys):
    repo = _init_repo(tmp_path)
    rc = cli.main(["repomap", "--repo", str(repo), "--query", "greet", "--focus", "app.py", "--max-tokens", "500"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "app.py" in out and "greet" in out


def test_cli_solve_wires_all_harness_flags_for_docker_backend(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    fake_rt = MagicMock()
    fake_rt.__enter__.return_value = fake_rt
    captured = {}

    def fake_make_runtime(args, cfg):
        captured["backend"] = args.backend
        captured["image"] = args.image
        captured["cfg"] = cfg
        return fake_rt

    def fake_controller_cls(**kwargs):
        captured["explorer_mode"] = kwargs["explorer_mode"]
        captured["tools"] = kwargs["tools"]
        ctrl = Mock()
        ctrl.run.return_value = AgentRunResult(
            run_id="r1", instance_id="inst", status="finished", summary="fixed",
            steps=3, total_cost_usd=0.01, total_prompt_tokens=100,
            total_cached_tokens=80, total_completion_tokens=20,
            patch="diff --git a/app.py b/app.py\n+ok\n",
        )
        return ctrl

    monkeypatch.setattr(cli, "_make_runtime", fake_make_runtime)
    monkeypatch.setattr(cli, "AgentController", fake_controller_cls)
    monkeypatch.setattr(cli, "OpenAICompatibleClient", Mock())
    patch_out = tmp_path / "out.diff"

    rc = cli.main([
        "solve", "--backend", "docker", "--image", "example:latest",
        "--task", "fix bug", "--instance-id", "demo-1",
        "--thinking", "enabled", "--max-steps", "32", "--max-cost", "0.4",
        "--with-loop-recovery", "--with-verification", "--with-repomap-tool",
        "--explorer-mode", "preflight", "--with-compaction", "--compaction-tokens", "50000",
        "--output-patch", str(patch_out),
    ])
    assert rc == 0
    assert captured["backend"] == "docker"
    assert captured["image"] == "example:latest"
    assert captured["explorer_mode"] == "preflight"
    assert captured["tools"].has("get_repo_map")
    assert captured["cfg"].max_steps == 32
    assert captured["cfg"].max_cost_usd == 0.4
    assert captured["cfg"].llm.thinking == "enabled"
    assert captured["cfg"].recover_tool_loops is True
    assert captured["cfg"].context.auto_compact is True
    assert captured["cfg"].context.compaction_trigger_tokens == 50000
    assert "+ok" in patch_out.read_text(encoding="utf-8")


def test_cli_solve_best_of_k_rolls_back_between_attempts_and_picks_consensus(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("HARNESS_TRAJECTORIES_DIR", str(tmp_path / "traj"))
    repo = _init_repo(tmp_path / "repo")
    patch_a = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n def greet(name: str) -> str:\n-    return f'hi {name}'\n+    return f'hello {name}'\n"
    patch_b = "diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1,2 +1,2 @@\n def greet(name: str) -> str:\n-    return f'hi {name}'\n+    return f'hey {name}'\n"
    responses = [
        AgentRunResult(
            run_id="r1", instance_id="id", status="max_steps", summary="partial",
            steps=5, total_cost_usd=0.01, total_prompt_tokens=100,
            total_cached_tokens=80, total_completion_tokens=20, patch=patch_b,
        ),
        AgentRunResult(
            run_id="r2", instance_id="id", status="finished", summary="good",
            steps=3, total_cost_usd=0.01, total_prompt_tokens=100,
            total_cached_tokens=80, total_completion_tokens=20, patch=patch_a,
        ),
        AgentRunResult(
            run_id="r3", instance_id="id", status="finished", summary="good2",
            steps=4, total_cost_usd=0.01, total_prompt_tokens=100,
            total_cached_tokens=80, total_completion_tokens=20, patch=patch_a,
        ),
    ]
    call_idx = {"n": 0}

    def fake_controller_cls(**kwargs):
        ctrl = Mock()
        idx = call_idx["n"]
        call_idx["n"] += 1
        ctrl.run.return_value = responses[idx]
        return ctrl

    monkeypatch.setattr(cli, "AgentController", fake_controller_cls)
    monkeypatch.setattr(cli, "OpenAICompatibleClient", Mock())
    patch_out = tmp_path / "best.diff"

    rc = cli.main([
        "solve", "--backend", "local", "--repo", str(repo), "--task", "say hello",
        "--best-of", "3", "--output-patch", str(patch_out),
    ])
    assert rc == 0
    assert "hello" in patch_out.read_text(encoding="utf-8")
    assert "hello" in (repo / "app.py").read_text(encoding="utf-8")


def test_cli_solve_requires_repo_or_image_per_backend():
    with pytest.raises(SystemExit):
        cli.main(["solve", "--backend", "local", "--task", "x"])
    with pytest.raises(SystemExit):
        cli.main(["solve", "--backend", "docker", "--task", "x"])


def test_local_best_of_preserves_user_changes_and_exports_new_source(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("HARNESS_TRAJECTORIES_DIR", str(tmp_path / "traj"))
    repo = _init_repo(tmp_path / "repo")
    original = (repo / "app.py").read_text(encoding="utf-8")
    (repo / "app.py").write_text(original + "# staged\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
    (repo / "app.py").write_text(original + "# staged\n# unstaged\n", encoding="utf-8")
    (repo / "draft.py").write_text("# user draft\n", encoding="utf-8")
    (repo / ".git" / "info" / "exclude").write_text("*.cache\n", encoding="utf-8")
    (repo / "user.cache").write_text("user cache\n", encoding="utf-8")
    staged_before = subprocess.check_output(["git", "diff", "--cached"], cwd=repo)
    unstaged_before = subprocess.check_output(["git", "diff"], cwd=repo)
    new_source = "VALUES = [\n" + "    'complete patch data',\n" * 500 + "]\n"
    attempts = []

    def fake_controller_cls(runtime, **kwargs):
        def run(**kwargs):
            assert runtime.read_file("draft.py") == "# user draft\n"
            assert runtime.read_file("app.py") == original + "# staged\n# unstaged\n"
            assert runtime.git_diff() == ""
            attempts.append(kwargs["instance_id"])
            if len(attempts) == 1:
                (repo / "draft.py").unlink()
                runtime.write_file("app.py", "# losing attempt\n")
                runtime.write_file("discard.py", "# losing attempt\n")
                subprocess.run(["git", "add", "app.py", "discard.py"], cwd=repo, check=True)
                status = "max_steps"
            else:
                assert not runtime.file_exists("discard.py")
                assert subprocess.check_output(["git", "diff", "--cached"], cwd=repo) == staged_before
                runtime.write_file("new_module.py", new_source)
                status = "finished"
            return AgentRunResult(
                run_id="test", instance_id=kwargs["instance_id"], status=status, summary="test",
                steps=1, total_cost_usd=0, total_prompt_tokens=0, total_cached_tokens=0,
                total_completion_tokens=0, patch=runtime.git_diff(),
            )

        return Mock(run=run)

    monkeypatch.setattr(cli, "AgentController", fake_controller_cls)
    monkeypatch.setattr(cli, "OpenAICompatibleClient", Mock())
    patch_out = tmp_path / "winner.diff"
    assert cli.main([
        "solve", "--repo", str(repo), "--task", "add a module",
        "--best-of", "2", "--output-patch", str(patch_out),
    ]) == 0

    patch = patch_out.read_text(encoding="utf-8")
    assert (repo / "new_module.py").read_text(encoding="utf-8") == new_source
    assert patch.count("+    'complete patch data',\n") == 500
    assert patch.count("diff --git ") == 1
    assert "new_module.py" in patch
    assert (repo / "draft.py").read_text(encoding="utf-8") == "# user draft\n"
    assert (repo / "user.cache").read_text(encoding="utf-8") == "user cache\n"
    assert not (repo / "discard.py").exists()
    assert subprocess.check_output(["git", "diff", "--cached"], cwd=repo) == staged_before
    assert subprocess.check_output(["git", "diff"], cwd=repo) == unstaged_before


def _pool_docker_runner(monkeypatch, *responses):
    runner = Mock(side_effect=[subprocess.CompletedProcess([], *response) for response in responses])
    monkeypatch.setattr("harness.runtime.health.subprocess.run", runner)
    return runner


def _pool_listing(created_at=None):
    working_label = "coding-harness.managed=true"
    if created_at is not None:
        working_label += f",coding-harness.created_at={created_at}"
    return "\n".join(
        json.dumps({
            "ID": f"id-{name}", "Names": name, "State": state, "Status": status, "Labels": label,
        })
        for name, state, status, label in [
            ("working", "running", "Up 1 minute", working_label),
            ("stopped", "exited", "Exited (0)", "coding-harness.managed=true"),
            ("external", "dead", "Dead", "coding-harness.managed=false"),
        ]
    )


def test_cli_pool_status(monkeypatch, capsys):
    runner = _pool_docker_runner(monkeypatch, (0, "27.0.3\n", ""), (0, _pool_listing(), ""))
    assert cli.main(["pool", "status"]) == 0
    output = capsys.readouterr().out
    assert "Docker: HEALTHY (27.0.3)" in output
    assert "running=1 exited=1 dead=0 total=2" in output
    assert "working" in output and "stopped" in output and "external" not in output
    assert [call.args[0][1] for call in runner.call_args_list] == ["info", "ps"]


def test_cli_pool_status_json(monkeypatch, capsys):
    _pool_docker_runner(monkeypatch, (0, "27.0.3\n", ""), (0, _pool_listing(), ""))
    assert cli.main(["pool", "status", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["docker_reachable"]
    assert result["server_version"] == "27.0.3"
    assert [result[name] for name in ("running", "exited", "dead", "total")] == [1, 1, 0, 2]
    assert [container["name"] for container in result["containers"]] == ["working", "stopped"]


def test_cli_pool_status_docker_unavailable_does_not_trigger_recovery(monkeypatch, capsys):
    monkeypatch.setenv("HARNESS_TUNNEL_RECOVER_CMD", "restart-tunnel")
    runner = _pool_docker_runner(monkeypatch, (1, "", "tunnel unavailable"))
    assert cli.main(["pool", "status", "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert not result["docker_reachable"]
    assert result["state"] == "DEGRADED"
    assert result["error"] == "tunnel unavailable"
    runner.assert_called_once()


def test_cli_pool_gc_dry_run(monkeypatch, capsys):
    runner = _pool_docker_runner(monkeypatch, (0, _pool_listing(), ""))
    assert cli.main(["pool", "gc", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "dry run" in output
    assert "matched=1 removed=0" in output
    assert "stopped" in output and "external" not in output
    runner.assert_called_once()


def test_cli_pool_gc_json_applies_max_age(monkeypatch, capsys):
    monkeypatch.setattr("harness.runtime.health.time.time", lambda: 160)
    runner = _pool_docker_runner(
        monkeypatch, (0, _pool_listing(created_at=100), ""), (0, "", ""), (0, "", ""),
    )
    assert cli.main(["pool", "gc", "--json", "--max-age", "60"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["matched"] == result["removed"] == ["working", "stopped"]
    assert result["dry_run"] is False
    assert [call.args[0] for call in runner.call_args_list[1:]] == [
        ["docker", "rm", "-f", "id-working"],
        ["docker", "rm", "-f", "id-stopped"],
    ]


def test_cli_dashboard_serve(monkeypatch, tmp_path):
    serve = Mock()
    monkeypatch.setattr(cli, "serve_dashboard", serve)
    assert cli.main(["dashboard", "serve"]) == 0
    serve.assert_called_once_with(Path("runs"), host="127.0.0.1", port=8765, open_browser=False)
    serve.reset_mock()

    assert cli.main([
        "dashboard", "serve", "--runs-dir", str(tmp_path), "--host", "::1", "--port", "0", "--open",
    ]) == 0
    serve.assert_called_once_with(tmp_path, host="::1", port=0, open_browser=True)


def test_cli_dashboard_export(monkeypatch, tmp_path, capsys):
    summary = Mock()
    summary.to_dict.return_value = {"runs_exported": 2}
    export = Mock(return_value=summary)
    monkeypatch.setattr(cli, "export_dashboard", export)
    destination = tmp_path / "export"
    assert cli.main([
        "dashboard", "export", "--runs-dir", str(tmp_path / "runs"), "--runs", "week4/a", "runs/week4/b",
        "--include-trajectories", "top", "--max-trajectories", "5", "--out", str(destination), "--json",
    ]) == 0
    export.assert_called_once_with(
        runs_dir=tmp_path / "runs", run_ids=["week4/a", "runs/week4/b"], out_dir=destination,
        include_trajectories="top", max_trajectories=5,
    )
    assert json.loads(capsys.readouterr().out) == {"runs_exported": 2}

    export.reset_mock()
    assert cli.main(["dashboard", "export", "--out", str(destination)]) == 0
    export.assert_called_once_with(
        runs_dir=Path("runs"), run_ids=None, out_dir=destination,
        include_trajectories="diffs", max_trajectories=30,
    )
    assert "Exported" in capsys.readouterr().out


@pytest.mark.parametrize("args", [
    ["serve", "--port", "-1"],
    ["export"],
    ["export", "--out", "export", "--max-trajectories", "-1"],
])
def test_cli_dashboard_rejects_invalid_args(args):
    with pytest.raises(SystemExit, match="2"):
        cli.main(["dashboard", *args])
