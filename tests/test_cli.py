"""Tests for the coding-harness CLI."""

import json
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from harness import __main__ as cli
from harness.agent.controller import AgentRunResult
from harness.ci import HealReport
from harness.mcp import StdioMCPClient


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


@pytest.mark.parametrize("format_name", ["json", "codex-toml"])
@pytest.mark.parametrize("allow_write", [False, True])
def test_cli_mcp_config_example(tmp_path, monkeypatch, capsys, format_name, allow_write):
    monkeypatch.chdir(tmp_path)
    repo = Path('测试 repo "😀"') if allow_write else Path(".")
    args = ["mcp", "config-example"]
    if allow_write:
        args += ["--repo", str(repo), "--allow-write"]
    if format_name == "codex-toml":
        args += ["--format", format_name]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    if format_name == "json":
        entry = json.loads(out)["mcpServers"]["harness"]
    else:
        entry = tomllib.loads(out)["mcp_servers"]["coding_harness"]
    expected = ["mcp", "serve", "--repo", str(repo.resolve())]
    if allow_write:
        expected.append("--allow-write")
    assert entry == {"command": "coding-harness", "args": expected}


@pytest.fixture
def mcp_cli_config(tmp_path, monkeypatch):
    repo = _init_repo(tmp_path / "repo")
    executable = Path(sys.executable).with_name("coding-harness")
    if not executable.is_file():
        executable = executable.with_suffix(".exe")
    assert executable.is_file(), "Install the project in the test environment to exercise the console script"
    servers = {
        "coding_harness": {
            "command": str(executable),
            "args": ["mcp", "serve", "--repo", str(repo)],
        },
    }
    path = tmp_path / ".mcp.json"
    processes = []
    open_client = StdioMCPClient._open

    def record_process(client):
        open_client(client)
        processes.append(client._process)

    monkeypatch.setattr(StdioMCPClient, "_open", record_process)
    return repo, path, servers, processes


@pytest.mark.parametrize("strict", [False, True])
def test_cli_mcp_list_json(mcp_cli_config, tmp_path, capsys, strict):
    _, path, servers, processes = mcp_cli_config
    servers["off"] = {"command": str(tmp_path / "missing"), "enabled": False}
    servers["z_offline"] = {"command": str(tmp_path / "missing")}
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")

    args = ["mcp", "list", "--mcp-config", str(path), "--json"]
    if strict:
        args.append("--strict")
    assert cli.main(args) == (2 if strict else 0)
    payload = json.loads(capsys.readouterr().out)
    expected = ["get_repo_map", "git_status_diff", "list_files", "search_code", "view_file"]
    assert payload["tools"] == ([] if strict else [f"mcp__coding_harness__{name}" for name in expected])
    assert payload["errors"] == {"z_offline": "Could not launch MCP stdio server"}
    assert len(processes) == 1 and processes[0].poll() is not None


def test_cli_mcp_list_text_with_write_access(mcp_cli_config, capsys):
    _, path, servers, processes = mcp_cli_config
    servers["coding_harness"]["args"].append("--allow-write")
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")

    assert cli.main(["mcp", "list", "--mcp-config", str(path)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "mcp__coding_harness__edit_file" in captured.out.splitlines()
    assert len(captured.out.splitlines()) == 6
    assert len(processes) == 1 and processes[0].poll() is not None


@pytest.mark.parametrize("failure", [None, "controller", "connection"])
def test_cli_solve_mounts_and_closes_external_mcp_tools(mcp_cli_config, monkeypatch, tmp_path, capsys, failure):
    repo, path, servers, processes = mcp_cli_config
    servers["coding_harness"]["allowed_tools"] = ["view_file", "list_files"]
    servers["coding_harness"]["denied_tools"] = ["mcp__coding_harness__list_files"]
    if failure == "connection":
        servers["z_offline"] = {"command": str(tmp_path / "missing")}
    path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    monkeypatch.setenv("LLM_API_KEY", "synthetic-cli-test-key")
    monkeypatch.setenv("LLM_API_KEYS", "")
    monkeypatch.setenv("HARNESS_TRAJECTORIES_DIR", str(tmp_path / "traj"))
    monkeypatch.setattr(cli, "OpenAICompatibleClient", Mock())

    def fake_controller(tools, **kwargs):
        names = [schema["function"]["name"] for schema in tools.schemas()]
        assert names[0] == "view_file"
        assert [name for name in names if name.startswith("mcp__")] == ["mcp__coding_harness__view_file"]
        assert len(processes) == 1 and processes[0].poll() is None
        obs = tools.execute("mcp__coding_harness__view_file", {"path": "app.py"})
        assert obs.status == "ok" and "def greet" in obs.content
        if failure == "controller":
            return Mock(run=Mock(side_effect=RuntimeError("test controller failure")))
        return Mock(run=Mock(return_value=AgentRunResult(
            run_id="test", instance_id="local", status="finished", summary="test",
            steps=1, total_cost_usd=0, total_prompt_tokens=0, total_cached_tokens=0,
            total_completion_tokens=0, patch="",
        )))

    controller = Mock(side_effect=fake_controller)
    monkeypatch.setattr(cli, "AgentController", controller)
    args = ["solve", "--repo", str(repo), "--task", "read a file", "--mcp-config", str(path), "--mcp-strict"]
    if failure == "controller":
        with pytest.raises(RuntimeError, match="test controller failure"):
            cli.main(args)
    elif failure == "connection":
        assert cli.main(args) == 2
        assert "MCP server z_offline failed" in capsys.readouterr().err
        controller.assert_not_called()
    else:
        assert cli.main(args) == 0
        controller.assert_called_once()
    assert len(processes) == 1 and processes[0].poll() is not None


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


@pytest.mark.parametrize(("flags", "load_dotenv", "restricted", "watch_stdin"), [
    ([], True, False, False), (["--no-workspace-dotenv"], False, False, False),
    (["--restricted", "--parent-watch-stdin"], True, True, True),
])
def test_cli_desktop_serve_flags(monkeypatch, tmp_path, flags, load_dotenv, restricted, watch_stdin):
    service = Mock()
    serve = Mock()
    monkeypatch.setattr(cli, "DesktopStudioService", service)
    monkeypatch.setattr(cli, "serve_desktop", serve)
    assert cli.main(["desktop", "serve", "--repo", str(tmp_path), *flags]) == 0
    service.assert_called_once_with(
        tmp_path, Path("runs"), settings_path=None, load_workspace_dotenv=load_dotenv, restricted=restricted,
    )
    assert serve.call_args.kwargs["service"] is service.return_value
    assert serve.call_args.kwargs["watch_parent_stdin"] is watch_stdin


def test_cli_dashboard_serve(monkeypatch, tmp_path):
    serve = Mock()
    monkeypatch.setattr(cli, "serve_dashboard", serve)
    assert cli.main(["dashboard", "serve"]) == 0
    serve.assert_called_once_with(Path("runs"), host="127.0.0.1", port=8765, open_browser=False, allow_remote=False)
    serve.reset_mock()

    assert cli.main([
        "dashboard", "serve", "--runs-dir", str(tmp_path), "--host", "::1", "--port", "0", "--open",
    ]) == 0
    serve.assert_called_once_with(tmp_path, host="::1", port=0, open_browser=True, allow_remote=False)


def test_cli_dashboard_requires_opt_in_for_remote_bind(monkeypatch, tmp_path, capsys):
    from harness.dashboard.server import ThreadingHTTPServer

    serve_forever = Mock()
    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", serve_forever)
    args = ["dashboard", "serve", "--runs-dir", str(tmp_path), "--host", "0.0.0.0", "--port", "0"]
    assert cli.main(args) == 2
    assert "non-loopback host without allow_remote=True" in capsys.readouterr().err
    serve_forever.assert_not_called()
    assert cli.main([*args, "--allow-remote"]) == 0
    serve_forever.assert_called_once_with()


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


@pytest.fixture
def ci_healer(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-llm-key")
    monkeypatch.delenv("LLM_API_KEYS", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    healer = AsyncMock()
    healer.heal.return_value = HealReport("fixed_dry_run", "local/demo", "local", "", "ci-autofix/local")
    factory = Mock(return_value=healer)
    monkeypatch.setattr(cli, "CIHealer", factory)
    return factory, healer


def test_cli_ci_heal_local_defaults(ci_healer, tmp_path, capsys):
    factory, healer = ci_healer
    log = tmp_path / "failure.log"
    assert cli.main(["ci", "heal", "--local-repo", str(tmp_path), "--log-file", str(log)]) == 0
    request, = healer.heal.await_args.args
    assert request.repo == "local/demo" and request.run_id == "local"
    assert request.commit_sha == "" and request.base_branch == "main"
    assert request.local_repo == tmp_path and request.log_file == log
    assert request.dry_run and request.docker_image == "python:3.12-slim"
    assert request.regression_cmd == "pytest -q" and request.out_dir is None
    assert request.max_steps == 30 and request.max_cost_usd == 0.50
    assert request.explorer_mode == "preflight"
    assert factory.call_args.kwargs["github_client"] is None
    assert factory.call_args.args[0]._closed
    assert "[fixed_dry_run]" in capsys.readouterr().out


def test_cli_ci_heal_create_pr_and_json(ci_healer, monkeypatch, tmp_path, capsys):
    factory, healer = ci_healer
    monkeypatch.setenv("GITHUB_TOKEN", "test-github-token")
    github = Mock()
    monkeypatch.setattr(cli, "GitHubClient", github)
    report = HealReport("fixed_pr_created", "example/demo", 42, "a" * 40, "ci-autofix/42")
    healer.heal.return_value = report
    assert cli.main([
        "ci", "heal", "--repo", "example/demo", "--run-id", "42", "--commit-sha", "a" * 40,
        "--base-branch", "release", "--image", "fixture:latest", "--repro-cmd", "pytest target",
        "--regression-cmd", "pytest unit", "--out-dir", str(tmp_path), "--max-steps", "10",
        "--max-cost", "0.25", "--explorer-mode", "none", "--create-pr", "--json",
    ]) == 0
    request, = healer.heal.await_args.args
    assert request.repo == "example/demo" and request.run_id == 42
    assert request.commit_sha == "a" * 40 and request.base_branch == "release"
    assert request.dry_run is False and request.explorer_mode is None
    assert request.docker_image == "fixture:latest" and request.out_dir == tmp_path
    assert request.repro_cmd == "pytest target" and request.regression_cmd == "pytest unit"
    assert request.max_steps == 10 and request.max_cost_usd == 0.25
    github.assert_called_once_with("test-github-token")
    assert factory.call_args.kwargs["github_client"] is github.return_value
    assert factory.call_args.kwargs["github_token"] == "test-github-token"
    assert json.loads(capsys.readouterr().out) == report.to_dict()


def test_cli_ci_heal_accepts_custom_local_run_id(ci_healer, tmp_path):
    _, healer = ci_healer
    assert cli.main([
        "ci", "heal", "--local-repo", str(tmp_path), "--log-file", "failure.log",
        "--run-id", "manual-smoke",
    ]) == 0
    assert healer.heal.await_args.args[0].run_id == "manual-smoke"


@pytest.mark.parametrize(("status", "exit_code"), [
    ("fixed_dry_run", 0), ("fixed_pr_created", 0), ("skipped_duplicate", 0),
    ("not_reproduced", 1), ("agent_failed", 1), ("guardrail_rejected", 1),
    ("regression_failed", 1), ("error", 1),
])
def test_cli_ci_heal_status_exit_code(ci_healer, status, exit_code):
    _, healer = ci_healer
    healer.heal.return_value.status = status
    assert cli.main(["ci", "heal", "--local-repo", ".", "--log-file", "failure.log"]) == exit_code


@pytest.mark.parametrize(("arguments", "message"), [
    (["--log-file", "failure.log"], "--repo"),
    (["--repo", "invalid", "--run-id", "42"], "owner/name"),
    (["--repo", "example/demo", "--run-id", "bad"], "--run-id"),
    (["--repo", "example/demo"], "--log-file"),
    (["--repo", "example/demo", "--run-id", "42"], "GITHUB_TOKEN"),
    (["--local-repo", ".", "--log-file", "failure.log", "--create-pr"], "GITHUB_TOKEN"),
    (["--local-repo", ".", "--log-file", "failure.log", "--max-cost", "nan"], "--max-cost"),
])
def test_cli_ci_heal_missing_or_invalid_arguments(ci_healer, arguments, message, capsys):
    _, healer = ci_healer
    assert cli.main(["ci", "heal", *arguments]) == 2
    assert message in capsys.readouterr().err
    healer.heal.assert_not_awaited()


def test_cli_ci_heal_requires_llm_credentials(ci_healer, monkeypatch, capsys):
    _, healer = ci_healer
    monkeypatch.delenv("LLM_API_KEY")
    assert cli.main(["ci", "heal", "--local-repo", ".", "--log-file", "failure.log"]) == 2
    assert "LLM_API_KEY" in capsys.readouterr().err
    healer.heal.assert_not_awaited()


@pytest.fixture
def ci_server(monkeypatch):
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("CI_ALLOWED_REPOS", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    serve = Mock()
    monkeypatch.setattr(cli, "serve_webhook", serve)
    return serve


def test_cli_ci_serve_requires_secret(ci_server, capsys):
    assert cli.main(["ci", "serve", "--allowed-repos", "example/demo"]) == 2
    assert "GITHUB_WEBHOOK_SECRET" in capsys.readouterr().err
    ci_server.assert_not_called()


def test_cli_ci_serve_requires_allowlist(ci_server, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "test-hook-secret")
    assert cli.main(["ci", "serve"]) == 2
    error = capsys.readouterr().err
    assert "CI_ALLOWED_REPOS" in error
    assert "test-hook-secret" not in error
    ci_server.assert_not_called()


def test_cli_ci_serve_uses_environment_allowlist_and_defaults(ci_server, monkeypatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "test-hook-secret")
    monkeypatch.setenv("CI_ALLOWED_REPOS", "example/demo, example/other")
    assert cli.main(["ci", "serve"]) == 0
    ci_server.assert_called_once()
    config, healer = ci_server.call_args.args
    pool = ci_server.call_args.kwargs["sandbox_pool"]
    assert config.secret == "test-hook-secret"
    assert config.allowed_repos == frozenset({"example/demo", "example/other"})
    assert (config.host, config.port) == ("127.0.0.1", 8780)
    assert config.worker_concurrency == pool.config.max_containers == 2
    assert config.max_queue_size == 32 and pool.config.max_per_repo == 1
    assert config.out_dir == Path("runs/week6/webhook")
    assert config.dry_run and config.docker_image == "python:3.12-slim"
    assert config.regression_cmd == "pytest -q"
    assert healer._sandbox_pool is pool
    assert ci_server.call_args.kwargs["tunnel_monitor"] is None


def test_cli_ci_serve_wires_flags_and_token(ci_server, monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "test-hook-secret")
    monkeypatch.setenv("GITHUB_TOKEN", "test-github-token")
    monkeypatch.setenv("CI_ALLOWED_REPOS", "example/ignored")
    github = Mock()
    monkeypatch.setattr(cli, "GitHubClient", github)
    assert cli.main([
        "ci", "serve", "--allowed-repos", "example/demo, example/other", "--host", "0.0.0.0",
        "--port", "0", "--workers", "3", "--max-queue-size", "4", "--max-per-repo", "2",
        "--memory-budget", "8g", "--image", "fixture:latest", "--regression-cmd", "pytest unit",
        "--out-dir", str(tmp_path), "--create-pr", "--tunnel-recover",
    ]) == 0
    config, healer = ci_server.call_args.args
    pool = ci_server.call_args.kwargs["sandbox_pool"]
    monitor = ci_server.call_args.kwargs["tunnel_monitor"]
    assert config.allowed_repos == frozenset({"example/demo", "example/other"})
    assert (config.host, config.port) == ("0.0.0.0", 0)
    assert config.worker_concurrency == pool.config.max_containers == 3
    assert config.max_queue_size == 4 and pool.config.max_per_repo == 2
    assert pool.config.memory_budget_mb == 8192
    assert config.out_dir == tmp_path and config.docker_image == "fixture:latest"
    assert config.regression_cmd == "pytest unit" and config.dry_run is False
    assert isinstance(monitor, cli.TunnelHealthMonitor) and pool._health_monitor is monitor
    github.assert_called_once_with("test-github-token")
    assert healer._github_client is github.return_value
    assert healer._github_token == "test-github-token"


def test_cli_ci_serve_create_pr_requires_token(ci_server, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "test-hook-secret")
    assert cli.main(["ci", "serve", "--allowed-repos", "example/demo", "--create-pr"]) == 2
    assert "GITHUB_TOKEN" in capsys.readouterr().err
    ci_server.assert_not_called()
