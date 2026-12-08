"""Local desktop operations and the lifecycle of an interactive Solve."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, suppress
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from threading import Condition, Thread
from threading import Event as StopEvent
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urlsplit
from uuid import uuid4

from harness import __version__
from harness.agent.controller import AgentController
from harness.agent.explorer import READ_TOOLS
from harness.config import HarnessConfig, LLMConfig, parse_api_keys, usd_to_cny_rate
from harness.events.schema import Event, EventType, Observation, utc_now_iso
from harness.events.stream import EventStream, JsonlTrajectoryLogger
from harness.llm.client import LLMClient, LLMResponse, OpenAICompatibleClient
from harness.mcp import MCPProtocolError, MCPToolManager, MCPTransportError, load_mcp_config
from harness.mcp.config import MCPServerConfig, render_client_config, render_codex_toml_config
from harness.runtime.health import TunnelHealthMonitor, ZombieReaper
from harness.runtime.local import LocalWorkspaceRuntime
from harness.tools.aci import build_default_tool_registry
from harness.tools.registry import ToolRegistry, ToolSpec


class SolveConflictError(RuntimeError):
    """The service already has a Solve with exclusive access to the workspace."""


class _SolveCancelled(BaseException):
    """Unwind through Agent and Explorer tool handlers that catch Exception."""


def _check_cancelled(stop: StopEvent) -> None:
    if stop.is_set():
        raise _SolveCancelled


class _CancellableLLM(LLMClient):
    def __init__(self, llm: LLMClient, stop: StopEvent) -> None:
        self.llm = llm
        self.stop = stop

    def chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        _check_cancelled(self.stop)
        return self.llm.chat(messages, tools)

    def chat_report(self, messages: list[dict[str, Any]]) -> LLMResponse:
        _check_cancelled(self.stop)
        return self.llm.chat_report(messages)


class _CancellableTools(ToolRegistry):
    def __init__(self, registry: ToolRegistry, stop: StopEvent) -> None:
        super().__init__()
        self.registry = registry
        self.stop = stop

    def has(self, name: str) -> bool:
        return self.registry.has(name)

    def schemas(self) -> list[dict[str, Any]]:
        return self.registry.schemas()

    def with_tool(self, spec: ToolSpec) -> ToolRegistry:
        return _CancellableTools(self.registry.with_tool(spec), self.stop)

    def execute(self, name: str, arguments: dict[str, Any], call_id: str = "") -> Observation:
        _check_cancelled(self.stop)
        return self.registry.execute(name, arguments, call_id)


def _url_secrets(url: str) -> Iterator[str]:
    with suppress(ValueError):
        parts = urlsplit(url)
        for credential in (parts.username, parts.password):
            if credential:
                yield credential
                yield unquote(credential)
        yield from (value for _, value in parse_qsl(parts.query))


def _mcp_secrets(configs: Iterable[MCPServerConfig]) -> Iterator[str]:
    for config in configs:
        yield from config.secret_values()
        if config.url:
            yield from _url_secrets(config.url)
        for idx, argument in enumerate(config.args):
            name, equals, value = argument.partition("=")
            if re.search(r"(?:key|token|secret|password|auth)(?:$|-)", name, re.IGNORECASE):
                if equals:
                    yield value
                elif name.startswith("-") and idx + 1 < len(config.args):
                    yield config.args[idx + 1]


class _Redactor:
    def __init__(self, secrets: Iterable[str]) -> None:
        variants = {
            variant for secret in secrets if secret
            for variant in (secret, quote(secret, safe="", errors="surrogatepass"),
                            quote_plus(secret, errors="surrogatepass"), *(
                json.dumps(secret, ensure_ascii=ascii_only)[1:-1] for ascii_only in (True, False)
            ))
        }
        self.pattern = re.compile("|".join(
            re.escape(value) for value in sorted(variants, key=len, reverse=True)
        )) if variants else None

    def text(self, value: str) -> str:
        return self.pattern.sub("[redacted]", value) if self.pattern else value

    def clean(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return self.mapping(value)
        if isinstance(value, (list, tuple)):
            return [self.clean(item) for item in value]
        return value

    def mapping(self, value: dict[str, Any]) -> dict[str, Any]:
        return {self.text(key): self.clean(item) for key, item in value.items()}


@dataclass(slots=True)
class _Job:
    id: str
    repo: Path
    task: str
    rate: float
    redactor: _Redactor
    stop: StopEvent = field(default_factory=StopEvent)
    events: list[dict[str, Any]] = field(default_factory=list)
    status: str = "running"
    created_at: str = field(default_factory=utc_now_iso)
    finished_at: str | None = None
    steps: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    patch: str = ""
    summary: str = ""
    errors: list[str] = field(default_factory=list)

    def snapshot(self, *, brief: bool = False) -> dict[str, Any]:
        data = {
            "job_id": self.id,
            "repo": self.redactor.text(str(self.repo)),
            "task": self.redactor.text(self.task),
            "status": self.status,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "steps": self.steps,
            "prompt_tokens": self.prompt_tokens,
            "cached_tokens": self.cached_tokens,
            "completion_tokens": self.completion_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "cost_cny": round(self.cost_usd * self.rate, 6),
            "cache_hit_rate": self.cached_tokens / self.prompt_tokens if self.prompt_tokens else None,
            "summary": self.summary,
            "errors": self.errors.copy(),
        }
        if not brief:
            data["patch"] = self.patch
        return data


def _local_repo(repo: str | Path) -> Path:
    if not isinstance(repo, (str, Path)) or not str(repo).strip() or "\0" in str(repo):
        raise ValueError("repo must be an existing local directory")
    try:
        path = Path(repo).expanduser().resolve()
        if path.is_dir():
            return path
    except (OSError, RuntimeError):
        pass
    raise ValueError("repo must be an existing local directory")


def _load_mcp(path: str | Path) -> dict[str, MCPServerConfig]:
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ValueError("MCP config must be a local file path")
    try:
        config_file = Path(path).expanduser()
        if not config_file.is_file():
            raise ValueError
        return load_mcp_config(config_file)
    except (OSError, ValueError, TypeError, RuntimeError, MCPProtocolError, MCPTransportError):
        # A malformed config can contain credentials even before secret extraction succeeds.
        raise ValueError("Unable to load MCP config. Check its path, settings, and environment.") from None


def _default_llm(config: HarnessConfig) -> LLMClient:
    return OpenAICompatibleClient(config.llm)


class DesktopStudioService:
    """Manage local Solve jobs, MCP discovery, and Docker maintenance."""

    def __init__(
        self, repo: str | Path = ".", runs_dir: str | Path = "runs", *,
        llm_factory: Callable[[HarnessConfig], LLMClient] | None = None,
    ) -> None:
        self.repo = _local_repo(repo)
        self.runs_dir = Path(runs_dir).expanduser().resolve()
        self._llm_factory = llm_factory
        self._changed = Condition()
        self._jobs: dict[str, _Job] = {}
        self._active: _Job | None = None
        self._worker: Thread | None = None
        self._closing = False
        self._auth_token = ""

    def _secrets(self) -> tuple[str, ...]:
        return (
            self._auth_token,
            *parse_api_keys(os.getenv("LLM_API_KEY", "")),
            *parse_api_keys(os.getenv("LLM_API_KEYS", "")),
            *_url_secrets(os.getenv("LLM_BASE_URL", "")),
        )

    def status(self) -> dict[str, Any]:
        llm = LLMConfig.from_env()
        config_path = next((
            self.repo / name for name in (".mcp.json", ".mcp.json.example")
            if (self.repo / name).is_file()
        ), None)
        with self._changed:
            active = self._active.snapshot(brief=True) if self._active else None
        return _Redactor(self._secrets()).mapping({
            "version": __version__,
            "default_repo": str(self.repo),
            "default_runs_dir": str(self.runs_dir),
            "default_mcp_config": str(config_path) if config_path else None,
            "llm_configured": bool(llm.resolved_api_keys()),
            "llm_model": llm.model,
            "llm_base_url": llm.base_url,
            "usd_to_cny": usd_to_cny_rate(),
            "active_job": active,
        })

    def start_solve(
        self, task: str, *, repo: str | Path | None = None, max_steps: int | None = None,
        max_cost_usd: float | None = None, explorer_mode: str | None = None,
        thinking: str = "", with_repomap_tool: bool = False, with_verification: bool = False,
        with_compaction: bool = False, with_loop_recovery: bool = False,
        mcp_config: str | Path | None = None, mcp_strict: bool = False,
    ) -> dict[str, Any]:
        workspace = _local_repo(self.repo if repo is None else repo)
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task must be nonempty")
        if explorer_mode not in (None, "preflight", "tool"):
            raise ValueError("explorer_mode must be null, preflight, or tool")
        if thinking not in ("", "disabled", "enabled"):
            raise ValueError("thinking must be empty, disabled, or enabled")
        if any(type(flag) is not bool for flag in (
            with_repomap_tool, with_verification, with_compaction, with_loop_recovery, mcp_strict,
        )):
            raise ValueError("Solve flags must be booleans")

        with self._changed:
            if self._closing or self._active is not None:
                raise SolveConflictError("Desktop service is shutting down" if self._closing
                                         else "A Solve job is already active")
            cfg = HarnessConfig.from_env()
            if self._llm_factory is None and not cfg.llm.resolved_api_keys():
                raise ValueError("LLM_API_KEY is not configured")
            cfg.max_steps = cfg.max_steps if max_steps is None else max_steps
            cfg.max_cost_usd = cfg.max_cost_usd if max_cost_usd is None else max_cost_usd
            if type(cfg.max_steps) is not int or not 1 <= cfg.max_steps <= 100:
                raise ValueError("max_steps must be an integer between 1 and 100")
            try:
                valid_cost = (
                    type(cfg.max_cost_usd) in (int, float)
                    and math.isfinite(cfg.max_cost_usd) and cfg.max_cost_usd > 0
                )
            except OverflowError:
                valid_cost = False
            if not valid_cost:
                raise ValueError("max_cost_usd must be finite and positive")

            cfg.llm.thinking = thinking
            cfg.sandbox.backend = "local"
            cfg.context.auto_compact = with_compaction
            cfg.recover_tool_loops = with_loop_recovery
            configs = _load_mcp(mcp_config) if mcp_config is not None else {}
            redactor = _Redactor((*self._secrets(), *cfg.llm.resolved_api_keys(),
                                  *_mcp_secrets(configs.values())))
            job = _Job(uuid4().hex, workspace, task, usd_to_cny_rate(), redactor)
            worker = Thread(
                name=f"desktop-solve-{job.id}", target=self._run_solve, args=(
                    job, cfg, configs, mcp_strict, explorer_mode, with_repomap_tool, with_verification,
                ),
            )
            worker.start()
            self._worker = worker
            self._active = self._jobs[job.id] = job
            return job.snapshot()

    def _record(self, job: _Job, event: Event) -> Event:
        payload = job.redactor.mapping(event.payload)
        if event.event_type == EventType.TASK_STARTED:
            payload["task_preview"] = job.redactor.text(job.task)[:300]
        clean = replace(event, payload=payload)
        job.steps = max(job.steps, event.step)
        if event.usage:
            job.prompt_tokens += event.usage.prompt_tokens
            job.cached_tokens += event.usage.cached_tokens
            job.completion_tokens += event.usage.completion_tokens
            job.cost_usd += event.usage.cost_usd
        if event.event_type == EventType.ERROR or (
            event.event_type == EventType.OBSERVATION and event.payload.get("status") == "error"
        ):
            message = event.payload.get("message", event.payload.get("content", "Solve error"))
            job.errors.append(job.redactor.text(str(message)))
        if event.event_type == EventType.OBSERVATION:
            metadata = event.payload.get("metadata", {})
            if metadata.get("finished"):
                job.summary = job.redactor.text(str(metadata.get("summary", "")))
        job.events.append(clean.to_dict())
        self._changed.notify_all()
        return clean

    def _run_solve(
        self, job: _Job, cfg: HarnessConfig, configs: dict[str, MCPServerConfig],
        mcp_strict: bool, explorer_mode: str | None, with_repomap_tool: bool,
        with_verification: bool,
    ) -> None:
        status, summary = "error", "Solve failed"
        runtime: LocalWorkspaceRuntime | None = None
        logger: JsonlTrajectoryLogger | None = None

        def record(event: Event) -> None:
            if event.event_type == EventType.TASK_FINISHED:
                return  # Publish the terminal event after resource cleanup.
            patch = None
            if (runtime is not None and event.event_type == EventType.OBSERVATION
                    and event.payload.get("tool") not in (*READ_TOOLS, "git_status_diff", "finish")):
                with suppress(OSError, RuntimeError, subprocess.SubprocessError):
                    patch = runtime.git_diff()
            with self._changed:
                if patch is not None:
                    job.patch = job.redactor.text(patch)
                clean = self._record(job, event)
            if logger is not None:
                logger(clean)
            _check_cancelled(job.stop)

        def error(message: str) -> None:
            with self._changed:
                clean = self._record(job, Event(
                    job.id, "local", job.steps, EventType.ERROR, {"message": message},
                ))
            if logger is not None:
                with suppress(OSError):
                    logger(clean)

        try:
            runtime = LocalWorkspaceRuntime(job.repo, cfg.sandbox)
            logger = JsonlTrajectoryLogger(cfg.trajectories_dir / "desktop" / f"{job.id}.jsonl")
            with ExitStack() as resources:
                resources.enter_context(runtime)
                _check_cancelled(job.stop)
                tools = build_default_tool_registry(
                    runtime, enable_verification=with_verification, repo=job.repo.name,
                    repo_map_query=job.task if with_repomap_tool else None,
                    repo_map_max_tokens=cfg.context.repo_map_max_tokens,
                )
                if configs:
                    manager = MCPToolManager(
                        tools, configs, strict=mcp_strict, secrets=(
                            *self._secrets(), *cfg.llm.resolved_api_keys(), *_mcp_secrets(configs.values()),
                        ),
                        max_output_chars=cfg.sandbox.max_output_chars,
                    )
                    resources.callback(manager.close)
                    manager.start()
                    for message in manager.errors.values():
                        error(message)
                _check_cancelled(job.stop)
                llm = (self._llm_factory or _default_llm)(cfg)
                stream = EventStream()
                stream.subscribe(record)
                result = AgentController(
                    _CancellableLLM(llm, job.stop), runtime, _CancellableTools(tools, job.stop),
                    event_stream=stream, config=cfg, explorer_mode=explorer_mode,
                ).run(job.task, run_id=job.id)
                with self._changed:
                    job.patch = job.redactor.text(result.patch)
                status, summary = result.status, result.summary
        except _SolveCancelled:
            pass  # A cancellation is finalized with the latest worktree diff below.
        except Exception as exc:  # noqa: BLE001 - worker failures are reported in the job.
            error(str(exc))
        finally:
            if runtime is not None and (job.stop.is_set() or status == "error"):
                try:
                    patch = runtime.git_diff()
                except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                    error(str(exc))
                else:
                    with self._changed:
                        job.patch = job.redactor.text(patch)
            with self._changed:
                if job.stop.is_set():
                    status, summary = "cancelled", "Solve cancelled"
                clean = self._record(job, Event(job.id, "local", job.steps, EventType.TASK_FINISHED, {
                    "status": status, "summary": summary, "patch_chars": len(job.patch),
                }))
                if logger is not None:
                    try:
                        try:
                            logger(clean)
                        finally:
                            logger.close()
                    except OSError as exc:
                        job.errors.append(job.redactor.text(str(exc)))
                job.status, job.summary = status, job.redactor.text(summary)
                job.finished_at = utc_now_iso()
                self._active = None
                self._changed.notify_all()

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._changed:
            return [job.snapshot(brief=True) for job in reversed(self._jobs.values())]

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._changed:
            return self._jobs[job_id].snapshot()

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._changed:
            job = self._jobs[job_id]
            if job is self._active:
                job.stop.set()
                job.status = "cancelling"
            return job.snapshot()

    def subscribe_events(
        self, job_id: str, *, after: int = 0, heartbeat: float = 10.0,
    ) -> Iterator[tuple[int, dict[str, Any] | None]]:
        """Yield one-based event IDs and heartbeat ticks until the job terminates."""
        if after < 0 or not math.isfinite(heartbeat) or heartbeat <= 0:
            raise ValueError("Event cursor must be nonnegative and heartbeat finite and positive")
        with self._changed:
            job = self._jobs[job_id]
        return self._events(job, after, heartbeat)

    def _events(
        self, job: _Job, cursor: int, heartbeat: float,
    ) -> Iterator[tuple[int, dict[str, Any] | None]]:
        def available() -> bool:
            return cursor < len(job.events) or job.finished_at is not None

        while True:
            with self._changed:
                self._changed.wait_for(available, timeout=heartbeat)
                pending = job.events[cursor:]
                finished = job.finished_at is not None
            for event in pending:
                cursor += 1
                yield cursor, deepcopy(event)
            if finished:
                return
            if not pending:
                yield cursor, None

    def discover_mcp(self, config_path: str | Path, *, strict: bool = False) -> dict[str, Any]:
        if type(strict) is not bool:
            raise ValueError("strict must be a boolean")
        configs = _load_mcp(config_path)
        secrets = (*self._secrets(), *_mcp_secrets(configs.values()))
        registry = ToolRegistry()
        try:
            with MCPToolManager(registry, configs, strict=strict, secrets=secrets) as manager:
                result = {
                    "tools": registry.schemas(), "errors": manager.errors,
                    "server_count": len(configs),
                }
        except (MCPProtocolError, MCPTransportError, ValueError) as exc:
            raise ValueError(_Redactor(secrets).text(str(exc))) from None
        return _Redactor(secrets).mapping(result)

    def mcp_config_example(
        self, repo: str | Path | None = None, *, allow_write: bool = False, fmt: str = "json",
    ) -> dict[str, Any] | str:
        workspace = _local_repo(self.repo if repo is None else repo)
        if type(allow_write) is not bool:
            raise ValueError("allow_write must be a boolean")
        redactor = _Redactor(self._secrets())
        if fmt == "json":
            return redactor.mapping(render_client_config(workspace, allow_write=allow_write))
        if fmt == "codex-toml":
            return redactor.text(render_codex_toml_config(workspace, allow_write=allow_write))
        raise ValueError("format must be json or codex-toml")

    def pool_status(self) -> dict[str, Any]:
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
        return _Redactor(self._secrets()).mapping({
            "docker_reachable": reachable, "state": health["state"],
            "server_version": health["server_version"], "error": error,
            **{state: counts[state] for state in ("running", "exited", "dead")},
            "total": len(containers), "containers": [asdict(container) for container in containers],
        })

    def pool_gc(self, *, dry_run: bool = True, max_age: int = 1800) -> dict[str, Any]:
        if type(dry_run) is not bool or type(max_age) is not int or max_age < 0:
            raise ValueError("dry_run must be a boolean and max_age a nonnegative integer")
        report = ZombieReaper().reap(max_age_seconds=max_age, dry_run=dry_run)
        return _Redactor(self._secrets()).mapping(report.to_dict())

    def shutdown(self) -> None:
        with self._changed:
            self._closing = True
            if self._active is not None:
                self._active.stop.set()
                self._active.status = "cancelling"
            worker = self._worker
        if worker is not None:
            worker.join()
