"""Receive signed GitHub workflow failures and dispatch them to async CI workers."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import threading
from collections.abc import Coroutine
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol, Self, TypeVar, cast
from urllib.parse import urlsplit

from harness.runtime.health import GracefulStopController, TunnelHealthMonitor
from harness.runtime.pool import SandboxPool

from .github_client import _validate_repo
from .healer import _BRANCH_PREFIX, HealRequest, _safe_run_id

_LOG = logging.getLogger(__name__)
_T = TypeVar("_T")
_Response = tuple[int, dict[str, Any]]


def verify_github_signature(secret: str, body: bytes, signature_header: str | None) -> bool:
    if not secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest.encode("ascii"), signature_header[7:].encode("utf-8"))


@dataclass(frozen=True)
class WebhookConfig:
    secret: str = field(repr=False)
    allowed_repos: frozenset[str]
    host: str = "127.0.0.1"
    port: int = 8780
    max_body_bytes: int = 1_048_576
    max_queue_size: int = 32
    worker_concurrency: int = 2
    dry_run: bool = True
    docker_image: str = "python:3.12-slim"
    regression_cmd: str = "pytest -q"
    out_dir: Path | None = None
    max_steps: int = 30
    max_cost_usd: float = 0.50
    explorer_mode: str | None = "preflight"
    dedupe_capacity: int = 1000

    def __post_init__(self) -> None:
        if not self.secret:
            raise ValueError("Webhook secret must be nonempty")
        if not self.allowed_repos:
            raise ValueError("Webhook repository allowlist must be nonempty")
        for repo in self.allowed_repos:
            _validate_repo(repo)
        object.__setattr__(self, "allowed_repos", frozenset(self.allowed_repos))
        for name in ("max_body_bytes", "max_queue_size", "worker_concurrency", "dedupe_capacity"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if not 0 <= self.port <= 65535:
            raise ValueError("port must be between 0 and 65535")


class _Healer(Protocol):
    async def heal(self, request: HealRequest) -> object: ...


class _WebhookHTTPServer(ThreadingHTTPServer):
    def __init__(self, service: CIWebhookService):
        self.service = service
        super().__init__((service.config.host, service.config.port), _WebhookHandler)


class _WebhookHandler(BaseHTTPRequestHandler):
    server: _WebhookHTTPServer
    timeout = 10

    def log_message(self, format: str, *args: object) -> None:
        # Request lines and headers can carry credentials.
        pass

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        super().end_headers()

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        # The stdlib dispatches only implemented methods and otherwise emits 501.
        # Route here so all methods share the same 404/405 behavior.
        try:
            path = urlsplit(self.path).path
        except ValueError:
            self._respond(400, {"error": "invalid path"})
            return False
        routes = {"/healthz": "GET", "/webhook/github": "POST"}
        method = routes.get(path)
        if method is None:
            self._respond(404, {"error": "not found"})
        elif self.command != method:
            self._respond(405, {"error": "method not allowed"}, allow=method)
        else:
            return True
        return False

    def do_GET(self) -> None:
        service = self.server.service
        health = service._dispatch(service._health())
        if health is None:
            self._respond(503, {"status": "stopping"})
        else:
            self._respond(200, health)

    def do_POST(self) -> None:
        service = self.server.service
        lengths = self.headers.get_all("Content-Length", [])
        raw_length = lengths[0].strip(" \t") if len(lengths) == 1 else ""
        if (
            not raw_length.isascii() or not raw_length.isdigit()
            or "Transfer-Encoding" in self.headers
        ):
            self._reject(400, "invalid Content-Length")
            return
        length = raw_length.lstrip("0") or "0"
        limit = str(service.config.max_body_bytes)
        if (len(length), length) > (len(limit), limit):
            self._reject(413, "request body too large")
            return
        size = int(length)
        try:
            body = self.rfile.read(size)
        except OSError:
            self._reject(400, "incomplete request body")
            return
        if len(body) != size:
            self._reject(400, "incomplete request body")
            return
        if not verify_github_signature(
            service.config.secret, body, self.headers.get("X-Hub-Signature-256"),
        ):
            self._reject(401, "invalid signature")
            return
        try:
            payload = json.loads(body, parse_constant=_invalid_json_constant)
        except (ValueError, RecursionError):
            self._reject(400, "invalid JSON")
            return
        response = service._dispatch(service._receive(
            payload, self.headers.get("X-GitHub-Event"), self.headers.get("X-GitHub-Delivery"),
        ))
        self._respond(*(response or (503, {"status": "stopping"})))

    def _reject(self, status: int, error: str) -> None:
        self.server.service._dispatch(self.server.service._reject(status, error))
        self._respond(status, {"error": error})

    def _respond(self, status: int, data: dict[str, Any], *, allow: str | None = None) -> None:
        body = json.dumps(data).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        if allow is not None:
            self.send_header("Allow", allow)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


class CIWebhookService:
    """Own an HTTP listener and a dedicated event loop for the healer and its pool."""

    def __init__(
        self,
        config: WebhookConfig,
        healer: _Healer,
        *,
        sandbox_pool: SandboxPool | None = None,
        tunnel_monitor: TunnelHealthMonitor | None = None,
    ) -> None:
        self.config = config
        self._healer = healer
        self._pool = sandbox_pool
        self._monitor = tunnel_monitor
        self._server: _WebhookHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        self._loop_thread: threading.Thread | None = None
        self._ready: Future[asyncio.AbstractEventLoop] = Future()
        self._finished: Future[None] = Future()
        self._dispatch_lock = threading.RLock()
        self._accepting = False
        self._stop_requested = False
        self._abort_requested = False
        self._in_flight = 0
        self._totals = dict.fromkeys((
            "accepted_total", "processed_total", "ignored_total", "duplicate_total",
            "rejected_total", "queue_full_total",
        ), 0)
        # Insertion-ordered runs and a delivery index share one FIFO capacity.
        self._runs: dict[tuple[str, int], str | None] = {}
        self._deliveries: set[str] = set()

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"

    @property
    def server_address(self) -> tuple[str, int]:
        if self._server is None:
            raise RuntimeError("Webhook service has not started")
        return cast(tuple[str, int], self._server.server_address)

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start(self) -> Self:
        if self._stop_requested:
            raise RuntimeError("A shut-down webhook service cannot be restarted")
        if self._loop_thread is not None:
            return self
        self._server = _WebhookHTTPServer(self)
        try:
            self._loop_thread = threading.Thread(target=self._run_loop, name="ci-webhook-workers")
            self._loop_thread.start()
            self._ready.result()
            if self._monitor is not None:
                self._monitor.start_background()
            self._http_thread = threading.Thread(
                target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
                name="ci-webhook-http",
            )
            with self._dispatch_lock:
                self._accepting = not self._stop_requested
            self._http_thread.start()
        except BaseException:
            self.shutdown()
            raise
        return self

    def shutdown(self) -> None:
        self._request_stop()
        if self._http_thread is not None and self._http_thread.ident is not None:
            cast(_WebhookHTTPServer, self._server).shutdown()
            self._http_thread.join()
        if self._server is not None:
            self._server.server_close()
        try:
            if self._loop_thread is not None and self._loop_thread.ident is not None:
                self._loop_thread.join()
                self._finished.result()
        finally:
            if self._monitor is not None:
                self._monitor.stop_background()

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.shutdown()

    def _dispatch(self, operation: Coroutine[Any, Any, _T]) -> _T | None:
        with self._dispatch_lock:
            if not self._accepting:
                operation.close()
                return None
            pending = asyncio.run_coroutine_threadsafe(operation, self._ready.result())
        return pending.result()

    def _request_stop(self, *, abort: bool = False) -> None:
        with self._dispatch_lock:
            self._accepting = False
            self._abort_requested |= abort
            if self._finished.done() or not self._ready.done() or self._ready.exception():
                self._stop_requested = True
                return
            if self._stop_requested and not abort:
                return
            self._stop_requested = True
            loop = self._ready.result()
            with suppress(RuntimeError):  # The loop may have closed while the service exits.
                loop.call_soon_threadsafe(self._stop_on_loop, abort)

    def _stop_on_loop(self, abort: bool) -> None:
        self._stopping.set()
        if abort and self._drain is not None:
            self._drain.cancel()

    def _run_loop(self) -> None:
        try:
            asyncio.run(self._run_workers())
        except BaseException as exc:  # noqa: BLE001 - relay loop startup and teardown errors
            if not self._ready.done():
                self._ready.set_exception(exc)
            self._finished.set_exception(exc)
        else:
            self._finished.set_result(None)

    async def _run_workers(self) -> None:
        self._queue: asyncio.Queue[HealRequest] = asyncio.Queue(self.config.max_queue_size)
        self._stopping = asyncio.Event()
        self._drain: asyncio.Task[None] | None = None
        workers = [asyncio.create_task(self._work()) for _ in range(self.config.worker_concurrency)]
        with self._dispatch_lock:
            self._ready.set_result(asyncio.get_running_loop())
            if self._stop_requested:
                self._stopping.set()
        try:
            await self._stopping.wait()
            if not self._abort_requested:
                self._drain = asyncio.create_task(self._queue.join())
                await asyncio.gather(self._drain, return_exceptions=True)
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            if self._pool is not None:
                await self._pool.close_all()

    async def _work(self) -> None:
        while True:
            request = await self._queue.get()
            self._in_flight += 1
            try:
                await self._healer.heal(request)
            except Exception:  # noqa: BLE001 - isolate failed jobs and keep the worker alive
                _LOG.error("CI webhook healer raised an unexpected error")
            finally:
                self._in_flight -= 1
                self._totals["processed_total"] += 1
                self._queue.task_done()

    async def _health(self) -> dict[str, Any]:
        tunnel = None
        if self._monitor is not None:
            snapshot = self._monitor.snapshot()
            # Diagnostics can include subprocess stderr. Expose only status and counters.
            tunnel = {key: snapshot[key] for key in (
                "state", "consecutive_failures", "recover_attempts", "last_probe_at", "last_recover_at",
            )}
        return {
            "status": "ok",
            "queue_depth": self._queue.qsize(),
            "in_flight": self._in_flight,
            **self._totals,
            "pool_metrics": asdict(self._pool.metrics()) if self._pool is not None else None,
            "tunnel_health": tunnel,
        }

    async def _reject(self, status: int, error: str) -> _Response:
        self._totals["rejected_total"] += 1
        return status, {"error": error}

    def _ignore(self, reason: str) -> _Response:
        self._totals["ignored_total"] += 1
        return 202, {"status": "ignored", "reason": reason}

    async def _receive(self, payload: Any, event: str | None, delivery: str | None) -> _Response:
        if event != "workflow_run":
            return self._ignore("unsupported_event")
        if not isinstance(payload, dict):
            return await self._reject(400, "invalid workflow payload")
        run = payload.get("workflow_run")
        if (
            payload.get("action") != "completed"
            or not isinstance(run, dict) or run.get("conclusion") != "failure"
        ):
            return self._ignore("not_failed_completion")
        repository = payload.get("repository")
        repo = repository.get("full_name") if isinstance(repository, dict) else None
        if not isinstance(repo, str) or repo not in self.config.allowed_repos:
            return await self._reject(403, "repository not allowed")
        head = run.get("head_repository")
        if ("head_repository" in run or run.get("event") in ("pull_request", "pull_request_target")) and (
            not isinstance(head, dict) or head.get("full_name") != repo
        ):
            return self._ignore("fork_repository")
        head_branch = run.get("head_branch")
        if isinstance(head_branch, str) and head_branch.startswith(_BRANCH_PREFIX):
            return self._ignore("autofix_branch")
        run_id = run.get("id")
        if type(run_id) is not int or run_id <= 0:
            return await self._reject(400, "invalid workflow run ID")
        key = (repo, run_id)
        if key in self._runs or delivery in self._deliveries:
            self._totals["duplicate_total"] += 1
            return 202, {"status": "duplicate"}
        branch_name = f"{_BRANCH_PREFIX}{_safe_run_id(run_id)}"
        out_dir = self.config.out_dir
        head_commit = run.get("head_commit")
        request = HealRequest(
            repo=repo,
            run_id=run_id,
            commit_sha=_string(run.get("head_sha")),
            base_branch=_string(head_branch) or _string(cast(dict[str, Any], repository).get("default_branch")) or "main",
            run_url=_string(run.get("html_url")),
            commit_message=_string(head_commit.get("message")) if isinstance(head_commit, dict) else "",
            dry_run=self.config.dry_run,
            docker_image=self.config.docker_image,
            regression_cmd=self.config.regression_cmd,
            out_dir=out_dir / repo / str(run_id) if out_dir is not None else None,
            max_steps=self.config.max_steps,
            max_cost_usd=self.config.max_cost_usd,
            explorer_mode=self.config.explorer_mode,
        )
        try:
            self._queue.put_nowait(request)
        except asyncio.QueueFull:
            # Commit the dedupe keys only after successful admission.
            self._totals["queue_full_total"] += 1
            return 503, {"status": "queue_full"}
        if len(self._runs) >= self.config.dedupe_capacity:
            old_delivery = self._runs.pop(next(iter(self._runs)))
            if old_delivery:
                self._deliveries.remove(old_delivery)
        self._runs[key] = delivery
        if delivery:
            self._deliveries.add(delivery)
        self._totals["accepted_total"] += 1
        return 202, {"status": "queued", "repo": repo, "run_id": run_id, "branch_name": branch_name}


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _invalid_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def serve_webhook(
    config: WebhookConfig,
    healer: _Healer,
    *,
    sandbox_pool: SandboxPool | None = None,
    tunnel_monitor: TunnelHealthMonitor | None = None,
) -> None:
    """Listen until signaled, then drain admitted work and release the pool."""
    service = CIWebhookService(
        config, healer, sandbox_pool=sandbox_pool, tunnel_monitor=tunnel_monitor,
    )
    stopping = threading.Event()
    controller = GracefulStopController(on_first_signal=stopping.set)
    controller.register_emergency_cleanup(lambda: service._request_stop(abort=True))
    with controller:
        try:
            service.start()
            stopping.wait()
        except KeyboardInterrupt:
            pass
        finally:
            try:
                service.shutdown()
            except KeyboardInterrupt:
                # The second signal also cancels the drain on the workers' loop.
                service.shutdown()
