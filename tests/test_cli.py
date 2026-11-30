"""Tests for full-featured coding-harness CLI (repomap + solve)."""

import subprocess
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
