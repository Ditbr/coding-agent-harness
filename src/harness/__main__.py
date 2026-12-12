"""Full-featured CLI entry point for coding-agent-harness."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
from collections import Counter
from contextlib import nullcontext
from dataclasses import asdict, replace
from pathlib import Path

from harness.agent.controller import AgentController, AgentRunResult
from harness.ci import CIHealer, GitHubClient, HealReport, HealRequest, WebhookConfig, serve_webhook
from harness.ci.github_client import _validate_repo
from harness.config import HarnessConfig
from harness.dashboard import export_dashboard, serve_dashboard
from harness.desktop import DesktopStudioService, serve_desktop
from harness.desktop.server import LOOPBACK_HOSTS
from harness.eval.selector import source_candidate
from harness.events.stream import EventStream, JsonlTrajectoryLogger
from harness.llm.client import OpenAICompatibleClient
from harness.mcp import (
    HarnessMCPServer,
    MCPProtocolError,
    MCPToolManager,
    MCPTransportError,
    load_mcp_config,
)
from harness.mcp.config import render_client_config, render_codex_toml_config
from harness.repomap.mapper import RepoMapper
from harness.runtime.docker import DockerSandboxRuntime
from harness.runtime.health import TunnelHealthMonitor, ZombieReaper
from harness.runtime.local import LocalWorkspaceRuntime
from harness.runtime.pool import SandboxPool, SandboxPoolConfig, parse_memory_mb
from harness.tools.aci import build_default_tool_registry
from harness.tools.registry import ToolRegistry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="coding-harness", description="Repo-level Coding Agent Harness CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_map = sub.add_parser("repomap", help="Generate a ranked Tree-sitter + PageRank repository map")
    p_map.add_argument("--repo", type=Path, default=Path("."), help="Path to local repository")
    p_map.add_argument("--query", type=str, default="", help="Keywords or issue summary to personalize ranking")
    p_map.add_argument("--focus", action="append", default=[], help="Focus file path (repeatable)")
    p_map.add_argument("--max-tokens", type=int, default=1500)
    p_map.add_argument("--ast-only", action="store_true", help="Use lightweight stdlib AST fallback instead of PageRank")

    p_solve = sub.add_parser("solve", help="Run the agent against a local or Docker repository")
    p_solve.add_argument("--backend", choices=("local", "docker"), default="local")
    p_solve.add_argument("--repo", type=Path, help="Path to target Git repository (required for local backend)")
    p_solve.add_argument("--image", type=str, help="Docker image (required for docker backend)")
    p_solve.add_argument("--workdir", type=str, default="/testbed", help="Container working directory")
    p_solve.add_argument("--platform", type=str, default=None, help="Optional Docker platform (e.g. linux/amd64)")
    p_solve.add_argument("--base-commit", type=str, default=None, help="Optional expected Git base commit")
    p_solve.add_argument("--task", type=str, required=True, help="Issue description or CI failure prompt")
    p_solve.add_argument("--instance-id", type=str, default="local")
    p_solve.add_argument("--thinking", choices=("", "disabled", "enabled"), default=None)
    p_solve.add_argument("--max-steps", type=int, default=None)
    p_solve.add_argument("--max-cost", type=float, default=None)
    p_solve.add_argument("--pipefail", action=argparse.BooleanOptionalAction, default=True)
    p_solve.add_argument("--with-loop-recovery", action="store_true")
    p_solve.add_argument("--with-verification", action="store_true")
    p_solve.add_argument("--with-repomap", action="store_true", help="Attach static RepoMap to initial prompt")
    p_solve.add_argument("--with-repomap-tool", action="store_true", help="Register on-demand get_repo_map tool")
    p_solve.add_argument("--with-explorer", action="store_true", help="Enable on-demand read-only Explorer tool")
    p_solve.add_argument("--explorer-mode", choices=("preflight", "tool"), default=None)
    p_solve.add_argument("--with-compaction", action="store_true")
    p_solve.add_argument("--compaction-tokens", type=int, default=None)
    p_solve.add_argument("--best-of", type=int, default=1, help="Run K independent attempts and select the best patch")
    p_solve.add_argument("--output-patch", type=Path, default=None, help="Optional file path to write final git diff")
    p_solve.add_argument("--mcp-config", type=Path, help="Mount tools from an mcpServers JSON config")
    p_solve.add_argument("--mcp-strict", action="store_true", help="Abort if an enabled MCP server fails")

    mcp = sub.add_parser("mcp", help="Serve repository tools or discover external MCP tools")
    mcp_sub = mcp.add_subparsers(dest="mcp_command", required=True)
    p_mcp_serve = mcp_sub.add_parser("serve", help="Serve repository tools over stdio")
    p_mcp_serve.add_argument("--repo", type=Path, required=True)
    p_mcp_serve.add_argument("--allow-write", action="store_true", help="Expose edit_file")
    p_mcp_list = mcp_sub.add_parser("list", help="List mounted tools and connection errors")
    p_mcp_list.add_argument("--mcp-config", type=Path, required=True)
    p_mcp_list.add_argument("--strict", action="store_true", help="Abort if an enabled MCP server fails")
    p_mcp_list.add_argument("--json", action="store_true", help="Output JSON")
    p_mcp_example = mcp_sub.add_parser("config-example", help="Print a client configuration for this server")
    p_mcp_example.add_argument("--repo", type=Path, default=Path("."))
    p_mcp_example.add_argument("--allow-write", action="store_true", help="Expose edit_file")
    p_mcp_example.add_argument("--format", choices=("json", "codex-toml"), default="json")

    p_pool = sub.add_parser("pool", help="Inspect and clean up managed Docker sandboxes")
    pool_sub = p_pool.add_subparsers(dest="pool_command", required=True)
    p_status = pool_sub.add_parser("status", help="Check Docker connectivity and list managed sandboxes")
    p_status.add_argument("--json", action="store_true", help="Output JSON")
    p_gc = pool_sub.add_parser("gc", help="Remove stopped or expired managed sandboxes")
    p_gc.add_argument("--dry-run", action="store_true", help="List candidates without removing them")
    p_gc.add_argument("--max-age", type=int, default=1800, help="Maximum age in seconds (default: 1800)")
    p_gc.add_argument("--json", action="store_true", help="Output JSON")

    dashboard = sub.add_parser("dashboard", help="Serve or export the read-only run dashboard")
    dashboard_sub = dashboard.add_subparsers(dest="dashboard_command", required=True)
    p_serve = dashboard_sub.add_parser("serve", help="Start the local dashboard")
    p_serve.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--allow-remote", action="store_true", help="Allow binding outside loopback without authentication")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--open", dest="open_browser", action="store_true")
    p_export = dashboard_sub.add_parser("export", help="Write an offline dashboard bundle")
    p_export.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p_export.add_argument("--runs", nargs="+", metavar="ID_OR_PATH")
    p_export.add_argument(
        "--include-trajectories", choices=("none", "diffs", "top", "all"), default="diffs"
    )
    p_export.add_argument("--max-trajectories", type=int, default=30)
    p_export.add_argument("--out", type=Path, required=True)
    p_export.add_argument("--json", action="store_true", help="Output JSON")

    desktop = sub.add_parser("desktop", help="Serve the local desktop workbench")
    desktop_sub = desktop.add_subparsers(dest="desktop_command", required=True)
    p_desktop = desktop_sub.add_parser("serve", help="Start the local desktop backend")
    p_desktop.add_argument("--host", choices=LOOPBACK_HOSTS, default="127.0.0.1")
    p_desktop.add_argument("--port", type=int, default=0)
    p_desktop.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p_desktop.add_argument("--repo", type=Path, default=Path("."))
    p_desktop.add_argument("--settings-file", type=Path, help="Private JSON file for desktop settings")
    p_desktop.add_argument("--no-workspace-dotenv", action="store_true", help="Skip the workspace .env file")
    p_desktop.add_argument("--restricted", action="store_true", help="Disable workspace code execution and writes")
    p_desktop.add_argument("--token-env", default="HARNESS_DESKTOP_TOKEN")
    p_desktop.add_argument("--print-ready-json", action="store_true")
    p_desktop.add_argument("--parent-watch-stdin", action="store_true", help="Shut down when stdin reaches EOF")

    ci = sub.add_parser("ci", help="Heal failed CI runs or receive GitHub webhooks")
    ci_sub = ci.add_subparsers(dest="ci_command", required=True)
    p_heal = ci_sub.add_parser("heal", help="Heal a single failed CI run")
    p_heal.add_argument("--repo", help="GitHub repository in owner/name format")
    p_heal.add_argument("--run-id", default="local")
    p_heal.add_argument("--commit-sha", default="")
    p_heal.add_argument("--base-branch", default="main")
    p_heal.add_argument("--local-repo", type=Path)
    p_heal.add_argument("--log-file", type=Path)
    p_heal.add_argument("--repro-cmd")
    p_heal.add_argument("--max-steps", type=int, default=30)
    p_heal.add_argument("--max-cost", type=float, default=0.50)
    p_heal.add_argument("--explorer-mode", choices=("preflight", "tool", "none"), default="preflight")
    p_heal.add_argument("--json", action="store_true", help="Output JSON")
    p_webhook = ci_sub.add_parser("serve", help="Receive GitHub workflow failure webhooks")
    p_webhook.add_argument("--host", default="127.0.0.1")
    p_webhook.add_argument("--port", type=int, default=8780)
    p_webhook.add_argument("--allowed-repos", help="Comma-separated GitHub repository allowlist")
    p_webhook.add_argument("--workers", type=int, default=2)
    p_webhook.add_argument("--memory-budget")
    p_webhook.add_argument("--max-per-repo", type=int, default=1)
    p_webhook.add_argument("--max-queue-size", type=int, default=32)
    p_webhook.add_argument("--tunnel-recover", action="store_true")
    for command, out_dir in ((p_heal, None), (p_webhook, Path("runs/week6/webhook"))):
        command.add_argument("--image", default="python:3.12-slim")
        command.add_argument("--regression-cmd", default="pytest -q")
        command.add_argument("--out-dir", type=Path, default=out_dir)
        command.add_argument("--create-pr", action="store_true", help="Publish a Draft PR on success")
    return parser


def _make_runtime(args: argparse.Namespace, cfg: HarnessConfig) -> LocalWorkspaceRuntime | DockerSandboxRuntime:
    if args.backend == "docker":
        return DockerSandboxRuntime(
            image=args.image,
            workdir=args.workdir,
            config=cfg.sandbox,
            host_mount=str(args.repo.resolve()) if args.repo else None,
            platform=args.platform,
            base_commit=args.base_commit,
        )
    return LocalWorkspaceRuntime(args.repo, config=cfg.sandbox)


def _select_best_attempt(attempts: list[tuple[int, AgentRunResult, str]]) -> tuple[int, AgentRunResult, str]:
    """Select the strongest attempt from Best-of-K CLI runs using clean source patches & consensus."""
    valid = [(idx, res, patch) for idx, res, patch in attempts if patch.strip()]
    if not valid:
        return attempts[0]
    counts = Counter(patch for _, _, patch in valid)
    return min(
        valid,
        key=lambda item: (
            item[1].status != "finished",
            -counts[item[2]],
            len(item[2]),
            item[0],
        ),
    )


def _run_repomap(args: argparse.Namespace) -> int:
    with LocalWorkspaceRuntime(args.repo) as rt:
        mapper = RepoMapper(rt)
        if args.ast_only:
            print(mapper.build_map(focus_files=args.focus or None, max_tokens=args.max_tokens))
        else:
            try:
                print(mapper.build_ranked_map(
                    query=args.query, focus_files=args.focus or None, max_tokens=args.max_tokens,
                ))
            except RuntimeError:
                print(mapper.build_map(focus_files=args.focus or None, max_tokens=args.max_tokens))
    return 0


def _run_mcp(args: argparse.Namespace) -> int:
    if args.mcp_command == "serve":
        try:
            HarnessMCPServer(args.repo, allow_write=args.allow_write).serve_stdio()
        except (OSError, ValueError) as exc:
            print(f"MCP serve error: {exc}", file=sys.stderr)
            return 2
        return 0
    if args.mcp_command == "config-example":
        entry = Path(sys.argv[0])
        executable = "coding-harness"
        if entry.name in {"coding-harness", "coding-harness.exe"} and entry.is_file():
            executable = str(entry.absolute())
        if args.format == "codex-toml":
            print(render_codex_toml_config(args.repo, allow_write=args.allow_write, executable=executable), end="")
        else:
            config = render_client_config(args.repo, allow_write=args.allow_write, executable=executable)
            print(json.dumps(config, ensure_ascii=False, indent=2))
        return 0

    try:
        configs = load_mcp_config(args.mcp_config)
    except (OSError, ValueError, TypeError, MCPProtocolError, MCPTransportError) as exc:
        print(f"MCP config error: {exc}", file=sys.stderr)
        return 2
    registry = ToolRegistry()
    manager = MCPToolManager(registry, configs, strict=args.strict)
    exit_code = 0
    try:
        with manager:
            names = [schema["function"]["name"] for schema in registry.schemas()]
    except MCPTransportError:
        names = []
        exit_code = 2
    if args.json:
        print(json.dumps({"tools": names, "errors": manager.errors}, ensure_ascii=False, indent=2))
    else:
        for name in names:
            print(name)
        for server, error in manager.errors.items():
            print(f"MCP server {server}: {error}", file=sys.stderr)
    return exit_code


def _run_solve(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.backend == "local" and not args.repo:
        parser.error("--repo is required when --backend=local")
    if args.backend == "docker" and not args.image:
        parser.error("--image is required when --backend=docker")
    if args.best_of < 1:
        parser.error("--best-of must be at least 1")
    if args.max_steps is not None and args.max_steps < 1:
        parser.error("--max-steps must be positive")
    if args.max_cost is not None and args.max_cost <= 0:
        parser.error("--max-cost must be positive")
    try:
        configs = load_mcp_config(args.mcp_config) if args.mcp_config is not None else None
    except (OSError, ValueError, TypeError, MCPProtocolError, MCPTransportError) as exc:
        print(f"MCP config error: {exc}", file=sys.stderr)
        return 2

    cfg = HarnessConfig.from_env()
    if not cfg.llm.api_key:
        print("Error: LLM_API_KEY is not set. Copy .env.example and export LLM_API_KEY first.", file=sys.stderr)
        return 2

    cfg.sandbox.backend = args.backend
    cfg.sandbox.pipefail = args.pipefail
    if args.max_steps is not None:
        cfg.max_steps = args.max_steps
    if args.max_cost is not None:
        cfg.max_cost_usd = args.max_cost
    if args.thinking is not None:
        cfg.llm.thinking = args.thinking
    cfg.recover_tool_loops = args.with_loop_recovery
    cfg.context.auto_compact = args.with_compaction
    if args.compaction_tokens is not None:
        cfg.context.compaction_trigger_tokens = args.compaction_tokens
    explorer_mode = args.explorer_mode or ("tool" if args.with_explorer else None)

    attempts: list[tuple[int, AgentRunResult, str]] = []
    for attempt in range(1, args.best_of + 1):
        attempt_llm_cfg = replace(
            cfg.llm,
            temperature=0.0 if attempt == 1 else max(cfg.llm.temperature, 0.4),
        )
        attempt_cfg = replace(cfg, llm=attempt_llm_cfg)
        attempt_id = args.instance_id if args.best_of == 1 else f"{args.instance_id}-attempt-{attempt}"
        with _make_runtime(args, attempt_cfg) as rt:
            checkpoint_label = None
            if isinstance(rt, LocalWorkspaceRuntime) and args.best_of > 1:
                checkpoint_label = f"cli-best-of-{attempt}"
                rt.checkpoint(checkpoint_label, as_patch_base=True)
            try:
                stream = EventStream()
                traj_path = attempt_cfg.trajectories_dir / f"{attempt_id}.jsonl"
                stream.subscribe(JsonlTrajectoryLogger(traj_path))
                repo_name = args.repo.name if args.repo else (args.image or args.instance_id)
                tools = build_default_tool_registry(
                    rt,
                    enable_verification=args.with_verification,
                    repo=repo_name,
                    repo_map_query=args.task if args.with_repomap_tool else None,
                    repo_map_max_tokens=attempt_cfg.context.repo_map_max_tokens,
                )
                llm = OpenAICompatibleClient(attempt_cfg.llm)
                repo_map = ""
                if args.with_repomap:
                    mapper = RepoMapper(rt)
                    try:
                        repo_map = mapper.build_ranked_map(
                            query=args.task, max_tokens=attempt_cfg.context.repo_map_max_tokens,
                        )
                    except RuntimeError:
                        repo_map = mapper.build_map(max_tokens=attempt_cfg.context.repo_map_max_tokens)
                mcp: MCPToolManager | nullcontext[None] = (
                    MCPToolManager(
                        tools, configs, strict=args.mcp_strict,
                        max_output_chars=attempt_cfg.sandbox.max_output_chars,
                        secrets=attempt_cfg.llm.resolved_api_keys(),
                    ) if configs is not None else nullcontext()
                )
                with mcp:
                    controller = AgentController(
                        llm=llm,
                        runtime=rt,
                        tools=tools,
                        event_stream=stream,
                        config=attempt_cfg,
                        explorer_mode=explorer_mode,
                    )
                    result = controller.run(task_prompt=args.task, instance_id=attempt_id, repo_map=repo_map)
                cleaned_patch, _ = source_candidate(result.patch)
                attempts.append((attempt, result, cleaned_patch))
            except MCPTransportError as exc:
                if configs is None:
                    raise
                print(f"MCP error: {exc}", file=sys.stderr)
                return 2
            finally:
                if checkpoint_label is not None:
                    rt.rollback(checkpoint_label)

    best_idx, best_result, best_patch = _select_best_attempt(attempts)
    if args.backend == "local" and args.best_of > 1 and best_patch.strip():
        with _make_runtime(args, cfg) as rt:
            rt.apply_patch(best_patch)
    if args.output_patch is not None:
        args.output_patch.parent.mkdir(parents=True, exist_ok=True)
        args.output_patch.write_bytes(best_patch.encode("utf-8", "surrogateescape"))

    tag = f" best={best_idx}/{args.best_of}" if args.best_of > 1 else ""
    print(
        f"[{best_result.status}]{tag} steps={best_result.steps} "
        f"cost=${best_result.total_cost_usd:.4f} patch_chars={len(best_patch)}"
    )
    print(best_result.summary)
    if best_patch:
        print("\n--- Generated Git Diff ---\n" + best_patch)
    return 0


def _run_pool_status(args: argparse.Namespace) -> int:
    monitor = TunnelHealthMonitor(failure_threshold=1, recover_cmd=[])
    reachable = monitor.probe_once()
    health = monitor.snapshot()
    error = health["last_error"]
    containers = []
    if reachable:
        try:
            containers = [
                container for container in ZombieReaper().list_managed_containers()
                if container.labels.get("coding-harness.managed") == "true"
            ]
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            error = (getattr(exc, "stderr", None) or str(exc)).strip()
    counts = Counter(container.state.lower() for container in containers)
    summary = {state: counts[state] for state in ("running", "exited", "dead")}
    summary["total"] = len(containers)
    if args.json:
        print(json.dumps({
            "docker_reachable": reachable,
            "state": health["state"],
            "server_version": health["server_version"],
            "error": error,
            **summary,
            "containers": [asdict(container) for container in containers],
        }))
    else:
        print(f"Docker: {health['state']}" + (f" ({health['server_version']})" if reachable else ""))
        print("Managed containers: " + " ".join(f"{state}={count}" for state, count in summary.items()))
        for container in containers:
            print(f"  {container.id}  {container.name}  {container.state}  {container.status}")
        if error:
            print(f"Error: {error}", file=sys.stderr)
    return int(not reachable or error is not None)


def _run_pool_gc(args: argparse.Namespace) -> int:
    report = ZombieReaper().reap(max_age_seconds=args.max_age, dry_run=args.dry_run)
    if args.json:
        print(json.dumps(report.to_dict()))
    else:
        title = "Pool GC dry run" if report.dry_run else "Pool GC"
        print(
            f"{title}: scanned={report.scanned} matched={len(report.matched)} "
            f"removed={len(report.removed)} skipped_active={len(report.skipped_active)} "
            f"errors={len(report.errors)}"
        )
        for name in report.matched if report.dry_run else report.removed:
            print(f"  {name}")
        for error in report.errors:
            print(f"Error: {error}", file=sys.stderr)
    return int(bool(report.errors))


def _run_dashboard(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    try:
        if args.dashboard_command == "serve":
            if not 0 <= args.port <= 65535:
                parser.error("--port must be between 0 and 65535")
            serve_dashboard(
                args.runs_dir, host=args.host, port=args.port, open_browser=args.open_browser,
                allow_remote=args.allow_remote,
            )
            return 0
        if args.max_trajectories < 0:
            parser.error("--max-trajectories must be nonnegative")
        summary = export_dashboard(
            runs_dir=args.runs_dir,
            run_ids=args.runs,
            out_dir=args.out,
            include_trajectories=args.include_trajectories,
            max_trajectories=args.max_trajectories,
        )
    except (OSError, ValueError) as exc:
        print(f"Dashboard error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(summary.to_dict()))
    else:
        print(
            f"Exported {summary.runs_exported} runs, {summary.instances_exported} instance details"
            f" and {summary.trajectories_exported} trajectories to {summary.out_dir}"
        )
    return 0


def _run_ci_heal(args: argparse.Namespace, token: str) -> int:
    repo = args.repo
    if repo is None:
        if args.local_repo is None:
            raise ValueError("--repo is required unless --local-repo is provided")
        repo = "local/demo"
    _validate_repo(repo)
    if args.max_steps < 1:
        raise ValueError("--max-steps must be positive")
    if not math.isfinite(args.max_cost) or args.max_cost <= 0:
        raise ValueError("--max-cost must be finite and positive")
    needs_log = args.log_file is None
    needs_sha = args.local_repo is None and not args.commit_sha
    needs_run = needs_log or needs_sha
    raw_run_id: str = args.run_id
    run_id: str | int = int(raw_run_id) if raw_run_id.isascii() and raw_run_id.isdecimal() else raw_run_id
    if run_id == "local" and needs_run:
        raise ValueError("Use --run-id to fetch CI details or supply --log-file and a local repo or commit SHA")
    if needs_run and (not isinstance(run_id, int) or run_id < 1):
        raise ValueError("--run-id must be a positive integer when fetching CI details")
    uses_github = args.create_pr or needs_run
    if (args.create_pr or needs_log) and not token:
        raise ValueError("GITHUB_TOKEN is required to fetch CI logs or create a draft PR")
    cfg = HarnessConfig.from_env()
    if not cfg.llm.api_key:
        raise ValueError("LLM_API_KEY or LLM_API_KEYS is required")
    request = HealRequest(
        repo=repo, run_id=run_id, commit_sha=args.commit_sha, base_branch=args.base_branch,
        local_repo=args.local_repo, log_file=args.log_file, repro_cmd=args.repro_cmd,
        regression_cmd=args.regression_cmd, docker_image=args.image, out_dir=args.out_dir,
        dry_run=not args.create_pr, max_steps=args.max_steps, max_cost_usd=args.max_cost,
        explorer_mode=None if args.explorer_mode == "none" else args.explorer_mode,
    )
    pool = SandboxPool(SandboxPoolConfig(max_containers=1, max_per_repo=1))
    healer = CIHealer(
        pool, config=cfg, github_client=GitHubClient(token) if uses_github else None,
        github_token=token,
    )

    async def heal() -> HealReport:
        try:
            return await healer.heal(request)
        finally:
            await pool.close_all()

    report = asyncio.run(heal())
    if args.json:
        print(json.dumps(report.to_dict()))
    else:
        print(f"[{report.status}] {report.repo} run={report.run_id} branch={report.branch_name}")
        for detail in (report.root_cause, report.pr_url, *report.violations, *report.errors):
            if detail:
                print(detail)
    return int(report.status not in {"fixed_dry_run", "fixed_pr_created", "skipped_duplicate"})


def _run_ci_serve(args: argparse.Namespace, token: str) -> int:
    secret = os.getenv("GITHUB_WEBHOOK_SECRET", "")
    if not secret:
        raise ValueError("GITHUB_WEBHOOK_SECRET is required")
    repo_list = args.allowed_repos
    if repo_list is None:
        repo_list = os.getenv("CI_ALLOWED_REPOS", "")
    repos = frozenset(repo.strip() for repo in repo_list.split(",") if repo.strip())
    if not repos:
        raise ValueError("--allowed-repos or CI_ALLOWED_REPOS is required")
    config = WebhookConfig(
        secret=secret, allowed_repos=repos, host=args.host, port=args.port,
        max_queue_size=args.max_queue_size, worker_concurrency=args.workers,
        dry_run=not args.create_pr, docker_image=args.image, regression_cmd=args.regression_cmd,
        out_dir=args.out_dir,
    )
    if args.create_pr and not token:
        raise ValueError("GITHUB_TOKEN is required to create a draft PR")
    memory_mb = None
    if args.memory_budget is not None:
        memory_mb = parse_memory_mb(args.memory_budget)
        if memory_mb <= 0:
            raise ValueError("--memory-budget must be positive")
    monitor = TunnelHealthMonitor() if args.tunnel_recover else None
    pool = SandboxPool(
        SandboxPoolConfig(
            max_containers=args.workers, memory_budget_mb=memory_mb, max_per_repo=args.max_per_repo,
        ),
        health_monitor=monitor,
    )
    healer = CIHealer(pool, github_client=GitHubClient(token), github_token=token)
    serve_webhook(config, healer, sandbox_pool=pool, tunnel_monitor=monitor)
    return 0


def _run_ci(args: argparse.Namespace) -> int:
    token = os.getenv("GITHUB_TOKEN", "")
    try:
        if args.ci_command == "heal":
            return _run_ci_heal(args, token)
        return _run_ci_serve(args, token)
    except (OSError, ValueError) as exc:
        print(f"CI error: {exc}", file=sys.stderr)
        return 2


def _run_desktop(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if not args.token_env or "=" in args.token_env or "\0" in args.token_env:
        parser.error("--token-env must be a valid environment variable name")
    try:
        service = DesktopStudioService(
            args.repo, args.runs_dir, settings_path=args.settings_file,
            load_workspace_dotenv=not args.no_workspace_dotenv, restricted=args.restricted,
        )
        serve_desktop(
            args.runs_dir, repo=args.repo, host=args.host, port=args.port,
            auth_token=os.getenv(args.token_env), print_ready_json=args.print_ready_json, service=service,
            watch_parent_stdin=args.parent_watch_stdin,
        )
    except ValueError:
        print("Desktop error: invalid repository directory or configuration.", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Desktop error: could not start the server (errno {exc.errno}).", file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "repomap":
        return _run_repomap(args)
    if args.command == "solve":
        return _run_solve(args, parser)
    if args.command == "mcp":
        return _run_mcp(args)
    if args.command == "pool":
        if args.pool_command == "status":
            return _run_pool_status(args)
        if args.max_age < 0:
            parser.error("--max-age must be nonnegative")
        return _run_pool_gc(args)
    if args.command == "dashboard":
        return _run_dashboard(args, parser)
    if args.command == "desktop":
        return _run_desktop(args, parser)
    if args.command == "ci":
        return _run_ci(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
