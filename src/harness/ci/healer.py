"""Reproduce, repair, and independently verify a failed CI run before delivery."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from time import monotonic
from typing import Any, Literal, TypeVar

from harness.agent.controller import AgentController
from harness.config import HarnessConfig, redact_api_keys, usd_to_cny_rate
from harness.events.schema import Event
from harness.events.stream import EventStream, JsonlTrajectoryLogger
from harness.llm.client import LLMClient, LLMResponse, OpenAICompatibleClient
from harness.runtime.base import SandboxRuntime
from harness.runtime.pool import SandboxLeaseOptions, SandboxPool
from harness.tools.aci import build_default_tool_registry

from .github_client import GitHubClient, _validate_repo
from .guardrails import PatchPolicy, PRReportData, render_pr_body, validate_ci_patch
from .log_parser import CIFailureContext, build_heal_prompt, parse_ci_failure

HealStatus = Literal[
    "fixed_pr_created", "fixed_dry_run", "not_reproduced", "agent_failed",
    "guardrail_rejected", "regression_failed", "skipped_duplicate", "error",
]

_BRANCH_PREFIX = "ci-autofix/"
_TOKEN_ENV = "CI_HEALER_GITHUB_TOKEN"
_T = TypeVar("_T")


@dataclass
class HealRequest:
    repo: str
    run_id: int | str = "local"
    commit_sha: str = ""
    base_branch: str = "main"
    run_url: str = ""
    commit_message: str = ""
    local_repo: Path | None = None
    log_file: Path | None = None
    raw_log: str | None = None
    repro_cmd: str | None = None
    regression_cmd: str = "pytest -q"
    docker_image: str = "python:3.12-slim"
    out_dir: Path | None = None
    dry_run: bool = True
    max_steps: int = 30
    max_cost_usd: float = 0.50
    explorer_mode: str | None = "preflight"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for name in ("local_repo", "log_file", "out_dir"):
            if data[name] is not None:
                data[name] = str(data[name])
        return data


@dataclass
class HealReport:
    status: HealStatus
    repo: str
    run_id: int | str
    commit_sha: str
    branch_name: str
    pr_url: str | None = None
    pr_number: int | None = None
    root_cause: str = ""
    changed_files: list[str] = field(default_factory=list)
    patch: str = ""
    repro_cmd: str = ""
    regression_cmd: str = ""
    repro_before_output: str = ""
    repro_after_output: str = ""
    regression_output: str = ""
    steps: int = 0
    seconds: float = 0.0
    cost_usd: float = 0.0
    cost_cny: float = 0.0
    model: str = ""
    violations: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    artifacts: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _safe_run_id(run_id: int | str) -> str:
    # Leave room for the branch namespace and the trajectory filename extension.
    name = re.sub(r"[^A-Za-z0-9._-]", "", str(run_id))[:200]
    name = re.sub(r"\.{2,}", ".", name).strip(".")
    while name.lower().endswith(".lock"):
        name = name[:-5].rstrip(".")
    return name or "local"


def _redact(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return redact_api_keys(value, secrets)
    if isinstance(value, dict):
        return {_redact(key, secrets): _redact(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact(item, secrets) for item in value]
    return value


class _RedactingLLM(LLMClient):
    """Keep credentials echoed by sandbox observations out of model requests."""

    def __init__(self, client: LLMClient, secrets: tuple[str, ...]) -> None:
        self._client = client
        self._secrets = secrets

    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> LLMResponse:
        return self._client.chat(messages=_redact(messages, self._secrets), tools=tools)


async def _in_worker(operation: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    # A cancelled await does not stop its thread. Keep its workspace and lease
    # alive until the thread has stopped using them.
    worker = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        with suppress(Exception):
            await worker
        raise


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(content)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


class CIHealer:
    def __init__(
        self,
        sandbox_pool: SandboxPool,
        llm_factory: Callable[[HarnessConfig], LLMClient] | None = None,
        github_client: GitHubClient | None = None,
        config: HarnessConfig | None = None,
        patch_policy: PatchPolicy | None = None,
        git_runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
        github_token: str = "",
    ) -> None:
        self._sandbox_pool = sandbox_pool
        self._llm_factory = llm_factory or (lambda cfg: OpenAICompatibleClient(cfg.llm))
        self._github_client = github_client
        self._config = config
        self._patch_policy = patch_policy
        self._git_runner = git_runner or subprocess.run
        self._github_token = github_token

    def heal_sync(self, request: HealRequest) -> HealReport:
        return asyncio.run(self.heal(request))

    async def heal(self, request: HealRequest) -> HealReport:
        start = monotonic()
        report = HealReport(
            "error", request.repo, request.run_id, request.commit_sha,
            f"{_BRANCH_PREFIX}{_safe_run_id(request.run_id)}",
            regression_cmd=request.regression_cmd,
        )
        secrets = tuple(filter(None, (self._github_token,)))
        try:
            cfg = self._config if self._config is not None else HarnessConfig.from_env()
            secrets += cfg.llm.resolved_api_keys()
            client = self._github_client
            _validate_repo(request.repo)
            if any(secret in request.repo or secret in report.branch_name for secret in secrets):
                raise ValueError("Repository or repair branch contains a configured credential")
            if not request.dry_run and client is not None:
                existing = await _in_worker(
                    client.find_existing_autofix_pr, request.repo, head_branch=report.branch_name,
                )
                if existing is not None:
                    report.status = "skipped_duplicate"
                    report.pr_url, report.pr_number = existing.get("html_url"), existing.get("number")
            if report.status != "skipped_duplicate":
                ctx, run_url, base_branch = await _in_worker(self._load_context, request, report, secrets)
                report.repro_cmd = request.repro_cmd or ctx.inferred_repro_cmd
                report.root_cause = ctx.error_summary
                with tempfile.TemporaryDirectory(prefix="ci-healer-") as temporary:
                    workspace = Path(temporary)
                    await _in_worker(self._prepare_base, request, report, workspace)
                    verified = await self._repair_and_verify(request, report, ctx, cfg, workspace, secrets)
                    if verified:
                        body = self._pr_body(report, run_url, secrets, monotonic() - start)
                        if request.out_dir is not None:
                            await _in_worker(self._write_review_files, request.out_dir, report, body, secrets)
                        if request.dry_run:
                            report.status = "fixed_dry_run"
                        else:
                            await _in_worker(self._publish, report, workspace, base_branch, body, secrets)
        except Exception as exc:  # noqa: BLE001 - injected services become a redacted report
            report.status = "error"
            report.errors.append(str(exc))

        report.seconds = monotonic() - start
        if request.out_dir is not None:
            report_path = request.out_dir / "report.json"
            report.artifacts["report"] = str(report_path)
            try:
                safe_report = self._redacted_report(report, secrets)
                await _in_worker(_atomic_write, report_path, json.dumps(safe_report, indent=2) + "\n")
            except OSError as exc:
                report.artifacts.pop("report")
                report.status = "error"
                report.errors.append(str(exc))
        return HealReport(**self._redacted_report(report, secrets))

    @staticmethod
    def _redacted_report(report: HealReport, secrets: tuple[str, ...]) -> dict[str, Any]:
        data = report.to_dict()
        for name, value in data.items():
            if name not in {"status", "artifacts"}:
                data[name] = _redact(value, secrets)
        data["artifacts"] = {key: _redact(path, secrets) for key, path in report.artifacts.items()}
        return data

    def _load_context(
        self, request: HealRequest, report: HealReport, secrets: tuple[str, ...],
    ) -> tuple[CIFailureContext, str, str]:
        raw_log = request.raw_log
        run_url = request.run_url
        base_branch = request.base_branch
        workflow_name = job_name = ""
        client = self._github_client
        if (raw_log is None or not raw_log.strip()) and request.log_file is not None:
            raw_log = request.log_file.read_text(encoding="utf-8", errors="replace")
        needs_log = raw_log is None or not raw_log.strip()
        needs_sha = request.local_repo is None and not report.commit_sha
        if (needs_log or needs_sha) and client is not None and request.run_id != "local":
            run_id = int(request.run_id)
            run = client.get_workflow_run(request.repo, run_id)
            if needs_log:
                logs = client.fetch_failed_job_logs(request.repo, run_id)
                raw_log = "\n\n".join(log.log_text for log in logs)
                job_name = ", ".join(log.name for log in logs)
            workflow_name = run.workflow_name
            report.commit_sha = report.commit_sha or run.head_sha
            run_url = run_url or run.html_url
        if not raw_log or not raw_log.strip():
            raise ValueError("No usable CI failure log was provided")
        if not base_branch and client is not None:
            base_branch = client.get_default_branch(request.repo)
        ctx = parse_ci_failure(
            _redact(raw_log, secrets), job_name=_redact(job_name, secrets),
            workflow_name=_redact(workflow_name, secrets),
        )
        if not ctx.excerpt.strip():
            raise ValueError("No usable CI failure log was provided")
        return ctx, run_url, base_branch or "main"

    def _git(
        self, *args: str, cwd: Path, input_text: str | None = None,
        auth_env: dict[str, str] | None = None,
    ) -> str:
        # Isolate host repo selection, hooks, credential helpers, and URL rewrites.
        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("GIT_") and key not in {_TOKEN_ENV, "SSH_ASKPASS"}
        }
        env.update(
            GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
            GIT_ALLOW_PROTOCOL="file:https",
        )
        env.update(auth_env or {})
        result = self._git_runner(
            ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "http.followRedirects=false", *args],
            cwd=cwd, env=env, input=input_text, text=True, capture_output=True, check=False,
        )
        if result.returncode:
            raise RuntimeError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()}")
        return result.stdout.strip()

    @contextmanager
    def _askpass(self, workspace: Path) -> Iterator[dict[str, str]]:
        if not self._github_token:
            yield {}
            return
        with tempfile.TemporaryDirectory(prefix="auth-", dir=workspace) as temporary:
            script = Path(temporary) / "askpass"
            script.write_text(
                '#!/bin/sh\n'
                'case "$1" in\n'
                '  *Username*github.com*) printf "%s\\n" x-access-token ;;\n'
                f'  *Password*github.com*) printf "%s\\n" "${_TOKEN_ENV}" ;;\n'
                '  *) exit 1 ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            script.chmod(0o700)
            yield {"GIT_ASKPASS": str(script), _TOKEN_ENV: self._github_token}

    def _clone(
        self, source: str, destination: Path, *, auth_env: dict[str, str] | None = None,
    ) -> None:
        self._git(
            "clone", "--no-hardlinks", "--no-local", "--template=", "--", source, str(destination),
            cwd=destination.parent, auth_env=auth_env,
        )

    def _prepare_base(self, request: HealRequest, report: HealReport, workspace: Path) -> None:
        base = workspace / "base"
        if request.local_repo is not None:
            self._clone(str(request.local_repo.resolve()), base)
        else:
            if not report.commit_sha:
                raise ValueError("Remote healing requires the failing commit SHA")
            with self._askpass(workspace) as auth_env:
                self._clone(f"https://github.com/{request.repo}.git", base, auth_env=auth_env)
        report.commit_sha = self._git(
            "rev-parse", "--verify", "--end-of-options", f"{report.commit_sha or 'HEAD'}^{{commit}}", cwd=base,
        )
        self._git("checkout", "--detach", report.commit_sha, cwd=base)

    async def _repair_and_verify(
        self, request: HealRequest, report: HealReport, ctx: CIFailureContext,
        cfg: HarnessConfig, workspace: Path, secrets: tuple[str, ...],
    ) -> bool:
        sandbox_cfg = replace(
            cfg.sandbox, backend="docker", network_disabled=True, docker_image=request.docker_image,
        )
        lease: SandboxLeaseOptions = {
            "image": request.docker_image, "config": sandbox_cfg, "repo": request.repo,
            "instance_id": report.branch_name.removeprefix(_BRANCH_PREFIX),
            "base_commit": report.commit_sha,
            # Keep dependencies installed in the image's default workspace available.
            "workdir": "/ci-workspace",
        }
        repair_dir = workspace / "repair"
        await _in_worker(self._clone, str(workspace / "base"), repair_dir)
        lease["workspace_src"] = str(repair_dir)
        async with self._sandbox_pool.acquire(**lease) as runtime:
            before = await _in_worker(runtime.run_command, report.repro_cmd)
            report.repro_before_output = before.combined_output
            if before.exit_code == 0:
                report.status = "not_reproduced"
                return False
            try:
                await _in_worker(self._run_agent, runtime, request, report, ctx, cfg, secrets)
            except Exception as exc:  # noqa: BLE001 - agent and tool failures share one status
                report.errors.append(str(exc))
                report.status = "agent_failed"
            if report.status == "agent_failed":
                return False

        validation = validate_ci_patch(report.patch, self._patch_policy)
        report.changed_files = validation.files
        report.violations = validation.violations
        if any(secret in report.patch for secret in secrets):
            report.violations.append("Patch contains a configured credential")
        if report.violations or not validation.ok:
            report.status = "guardrail_rejected"
            return False

        verify_dir = workspace / "verify"
        await _in_worker(self._clone, str(workspace / "base"), verify_dir)
        lease["workspace_src"] = str(verify_dir)
        async with self._sandbox_pool.acquire(**lease) as runtime:
            try:
                await _in_worker(runtime.apply_patch, report.patch)
            except (RuntimeError, OSError) as exc:
                report.status = "regression_failed"
                report.errors.append(str(exc))
                return False
            after = await _in_worker(runtime.run_command, report.repro_cmd)
            report.repro_after_output = after.combined_output
            if after.exit_code != 0 or after.timed_out:
                report.status = "regression_failed"
                return False
            if report.regression_cmd.strip():
                regression = await _in_worker(runtime.run_command, report.regression_cmd)
                report.regression_output = regression.combined_output
                if regression.exit_code != 0 or regression.timed_out:
                    report.status = "regression_failed"
                    return False
        return True

    def _run_agent(
        self, runtime: SandboxRuntime, request: HealRequest, report: HealReport,
        ctx: CIFailureContext, cfg: HarnessConfig, secrets: tuple[str, ...],
    ) -> None:
        agent_cfg = replace(cfg, max_steps=request.max_steps, max_cost_usd=request.max_cost_usd)
        cny_rate = usd_to_cny_rate()
        stream = EventStream()
        instance_id = report.branch_name.removeprefix(_BRANCH_PREFIX)
        if request.out_dir is not None:
            path = request.out_dir / "trajectories" / f"{instance_id}.jsonl"
            logger = JsonlTrajectoryLogger(path)

            def log_event(event: Event) -> None:
                logger(replace(event, payload=_redact(event.payload, secrets)))

            stream.subscribe(log_event)
            report.artifacts["trajectory"] = str(path)
        report.model = cfg.llm.model
        prompt = build_heal_prompt(
            ctx, repo=report.repo, commit_sha=report.commit_sha,
            commit_message=_redact(request.commit_message, secrets),
        )
        llm = _RedactingLLM(self._llm_factory(agent_cfg), secrets)
        controller = AgentController(
            llm=llm, runtime=runtime, tools=build_default_tool_registry(runtime, repo=request.repo),
            event_stream=stream, config=agent_cfg,
            enable_explorer=bool(request.explorer_mode), explorer_mode=request.explorer_mode,
        )
        try:
            result = controller.run(task_prompt=prompt, instance_id=instance_id)
        except Exception:
            report.steps = max((event.step for event in stream.events), default=0)
            report.cost_usd = sum(event.usage.cost_usd for event in stream.events if event.usage)
            report.cost_cny = report.cost_usd * cny_rate
            raise
        report.steps = result.steps
        report.cost_usd = result.total_cost_usd
        report.cost_cny = report.cost_usd * cny_rate
        report.root_cause = result.summary or report.root_cause
        report.errors.extend(result.errors)
        report.patch = result.patch
        if result.status != "finished" or not result.patch.strip():
            report.status = "agent_failed"
            report.errors.append(
                f"Agent ended with status {result.status}" if result.status != "finished"
                else "Agent produced an empty patch"
            )

    @staticmethod
    def _pr_body(report: HealReport, run_url: str, secrets: tuple[str, ...], seconds: float) -> str:
        data = PRReportData(
            repo=report.repo, run_id=report.run_id, run_url=run_url, commit_sha=report.commit_sha,
            branch_name=report.branch_name, root_cause=report.root_cause,
            changed_files=report.changed_files, repro_cmd=report.repro_cmd,
            repro_before_output=report.repro_before_output, repro_after_output=report.repro_after_output,
            regression_cmd=report.regression_cmd, regression_output=report.regression_output,
            steps=report.steps, seconds=seconds, cost_cny=report.cost_cny, model=report.model,
        )
        return render_pr_body(data, secrets=secrets)

    @staticmethod
    def _write_review_files(
        out_dir: Path, report: HealReport, body: str, secrets: tuple[str, ...],
    ) -> None:
        for key, filename, content in (
            ("pr_body", "pr_body.md", body), ("patch", "fix.patch", _redact(report.patch, secrets)),
        ):
            path = out_dir / filename
            _atomic_write(path, content)
            report.artifacts[key] = str(path)

    def _publish(
        self, report: HealReport, workspace: Path, base_branch: str, body: str, secrets: tuple[str, ...],
    ) -> None:
        client = self._github_client
        if client is None:
            raise ValueError("Publishing requires a GitHub client")
        branch = report.branch_name
        if not branch.startswith(_BRANCH_PREFIX) or branch == base_branch:
            raise ValueError("Publishing requires a ci-autofix/ branch distinct from the base branch")
        if any(secret in base_branch for secret in secrets):
            raise ValueError("Base branch contains a configured credential")

        delivery = workspace / "delivery"
        self._clone(str(workspace / "base"), delivery)
        self._git("check-ref-format", f"refs/heads/{base_branch}", cwd=delivery)
        self._git("remote", "set-url", "origin", f"https://github.com/{report.repo}.git", cwd=delivery)
        self._git("checkout", "-b", branch, cwd=delivery)
        self._git("apply", "--index", "--whitespace=nowarn", "-", cwd=delivery, input_text=report.patch)
        self._git("add", "-A", cwd=delivery)
        self._git(
            "-c", "user.name=CI Healer", "-c", "user.email=ci-healer@users.noreply.github.com",
            "commit", "-m", "Fix failing CI checks", cwd=delivery,
        )
        with self._askpass(workspace) as auth_env:
            self._git("push", "origin", f"HEAD:refs/heads/{branch}", cwd=delivery, auth_env=auth_env)
        pr = client.create_draft_pr(
            report.repo, title=_redact(f"CI autofix for run {report.run_id}", secrets),
            body=body, head=branch, base=base_branch, draft=True,
        )
        report.pr_url, report.pr_number = pr.get("html_url"), pr.get("number")
        report.status = "fixed_pr_created"
