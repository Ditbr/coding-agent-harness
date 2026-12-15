"""Serve the local desktop API and the read-only Dashboard on one port."""

from __future__ import annotations

import hmac
import json
import os
import re
import select
import signal
import socket
import sys
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread, current_thread, main_thread
from types import FrameType
from typing import Any, cast
from urllib.parse import parse_qs, unquote

from harness.dashboard.loader import DashboardStore
from harness.dashboard.server import _BAD_ESCAPE, _CSP, _check_path, _parameter, _read_index
from harness.mcp.protocol import MCPProtocolError, parse_json

from .budget import BudgetReconciliationError
from .service import DesktopStudioService, SolveConflictError, _Redactor, classify_error_code

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
_MAX_BODY = 256 * 1024
_MAX_WRITE_BODY = 560 * 1024
_STUDIO = "/api/studio/"
_JOBS = _STUDIO + "solve/jobs"
_HISTORY_CLEAR = _STUDIO + "solve/history/clear"
_SETTINGS = _STUDIO + "settings"
_SETTINGS_TEST = _SETTINGS + "/test"
_FILES = _STUDIO + "files/"
_TERMINAL = _STUDIO + "terminal/"
_APPROVALS = _STUDIO + "approvals"
_CREDENTIALS = _STUDIO + "credentials"
_FILE_WRITE = _FILES + "write"
_HEARTBEAT = 10.0
_DESKTOP_DASHBOARD_CSP = _CSP.replace("frame-ancestors 'none'", "frame-ancestors harness-studio://workbench")


class _RequestError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _target(requestline: str) -> tuple[str, dict[str, list[str]]]:
    parts = requestline.split()
    if len(parts) not in (2, 3):
        raise ValueError("Invalid request target")
    target = parts[1]
    if (not target.startswith("/") or target.startswith("//")
            or "#" in target or _BAD_ESCAPE.search(target)):
        raise ValueError("Expected a valid local request path")
    raw_path, _, raw_query = target.partition("?")
    _check_path(raw_path)
    path = unquote(raw_path, errors="strict")
    _check_path(path)
    if path.startswith("//"):
        raise ValueError("Invalid request path")
    if not path.startswith(_FILES):
        _check_path(raw_query)
        _check_path(unquote(raw_query, errors="strict"))
    return path, parse_qs(raw_query, keep_blank_values=True, errors="strict")


def _file_query(query: dict[str, list[str]], key: str, *, required: bool = False) -> str:
    values = query.get(key, [] if required else [""])
    if len(values) != 1 or (required and not values[0]):
        raise ValueError(f"Expected one {key} parameter")
    return values[0]


def _query_bool(query: dict[str, list[str]], key: str) -> bool:
    if key not in query:
        return False
    value = _parameter(query, key)
    if value not in ("true", "false"):
        raise ValueError(f"{key} must be true or false")
    return value == "true"


def _json_bytes(value: object) -> bytes:
    return json.dumps(value, allow_nan=False).encode("utf-8")


class _DesktopServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(
        self, host: str, port: int, handler: type[BaseHTTPRequestHandler],
        service: DesktopStudioService,
    ) -> None:
        self.address_family = socket.AF_INET6 if host == "::1" else socket.AF_INET
        self.service = service
        # Pin the actual address even if the system's localhost resolution has been changed.
        super().__init__(("127.0.0.1" if host == "localhost" else host, port), handler)

    def server_close(self) -> None:
        try:
            self.service.shutdown()
        finally:
            super().server_close()

    def handle_error(self, request: object, client_address: object) -> None:
        # The default traceback can include request data and configured secrets.
        pass


def create_desktop_server(
    runs_dir: str | Path = "runs", *, repo: str | Path = ".", host: str = "127.0.0.1",
    port: int = 0, auth_token: str | None = None, service: DesktopStudioService | None = None,
) -> ThreadingHTTPServer:
    """Bind Studio and Dashboard to a loopback socket, with optional Studio authentication."""
    if host not in LOOPBACK_HOSTS:
        raise ValueError("Desktop host must be 127.0.0.1, localhost, or ::1")
    if not 0 <= port <= 65535:
        raise ValueError("Desktop port must be between 0 and 65535")
    studio = service if service is not None else DesktopStudioService(repo, runs_dir)
    store = DashboardStore(studio.runs_dir)
    html = _read_index().encode("utf-8")
    token = auth_token.encode("utf-8") if auth_token else b""

    class Handler(BaseHTTPRequestHandler):
        _response_status: int | None = None
        _response_error: str | None = None

        def setup(self) -> None:
            self.request.settimeout(15)
            super().setup()

        def log_message(self, format: str, *args: object) -> None:
            pass

        def _respond(self, code: int, body: bytes, content_type: str) -> None:
            self._response_status = code
            self.send_response(code)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if content_type == "text/html":
                self.send_header("Content-Security-Policy", _DESKTOP_DASHBOARD_CSP)
            else:
                self.send_header("Cache-Control", "no-store")
            if code == 405:
                self.send_header("Allow", "GET, HEAD, POST")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, value: object) -> None:
            self._respond(code, _json_bytes(value), "application/json")

        def send_error(
            self, code: int, message: str | None = None, explain: str | None = None,
        ) -> None:
            self._error(code, self.responses[code][0])

        def _error(self, code: int, message: str, *, error_code: str | None = None) -> None:
            self.close_connection = True
            result = {"error": message}
            self._response_error = error_code or classify_error_code(code, message, local_auth=True)
            if self._response_error:
                result["error_code"] = self._response_error
            self._json(code, result)

        def __getattr__(self, name: str) -> Callable[[], None]:
            if name.startswith("do_"):
                return self._dispatch
            raise AttributeError(name)

        def _check_host(self, *, required: bool = False) -> None:
            port = cast(_DesktopServer, self.server).server_port
            names = ("127.0.0.1", "localhost", "[::1]")
            valid_hosts = {*names, *(f"{name}:{port}" for name in names)}
            hosts = self.headers.get_all("Host", [])
            if hosts and (len(hosts) != 1 or hosts[0].lower() not in valid_hosts):
                raise _RequestError(403, "Expected a loopback Host header")
            if not hosts and (required or self.request_version == "HTTP/1.1"):
                raise _RequestError(400, "Host header is required")
            if self.command == "POST" and not token:
                origins = self.headers.get_all("Origin", [])
                local_origins = {f"http://{name}:{port}" for name in names}
                if origins and (len(origins) != 1 or origins[0] not in local_origins):
                    raise _RequestError(403, "Expected a local request origin")

        def _authenticate(self, *, required: bool) -> None:
            if token or required:
                headers = self.headers.get_all("X-Harness-Token", [])
                candidate = headers[0].encode("utf-8") if len(headers) == 1 else b""
                if not token or not hmac.compare_digest(candidate, token):
                    raise _RequestError(401, "Invalid or missing X-Harness-Token")

        def _body(self, limit: int = _MAX_BODY) -> dict[str, Any]:
            if "Transfer-Encoding" in self.headers:
                raise _RequestError(400, "Transfer-Encoding is not supported")
            if self.headers.defects:
                raise _RequestError(400, "Invalid request headers")
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
                raise _RequestError(400, "Expected one valid Content-Length")
            digits = lengths[0].lstrip("0") or "0"
            if len(digits) > len(str(limit)) or int(digits) > limit:
                raise _RequestError(413, f"Request body exceeds {limit // 1024} KiB")
            length = int(digits)
            try:
                data = self.rfile.read(length)
            except TimeoutError:
                raise _RequestError(408, "Request body timed out") from None
            if len(data) != length:
                raise _RequestError(400, "Incomplete request body")
            if not data:
                return {}
            try:
                payload = parse_json(data, limit)
            except MCPProtocolError:
                raise _RequestError(400, "Invalid JSON body") from None
            if not isinstance(payload, dict):
                raise _RequestError(400, "Expected a JSON object")
            return payload

        def _dispatch(self) -> None:
            started = time.monotonic()
            record = False
            self._response_status = None
            self._response_error = None
            try:
                path, query = _target(self.requestline)
                sensitive = (path in (
                                 _CREDENTIALS, _APPROVALS, _HISTORY_CLEAR, _STUDIO + "diagnostics",
                                 _STUDIO + "solve/start", _STUDIO + "mcp/discover", _STUDIO + "pool/gc",
                             )
                             or path.startswith(_APPROVALS + "/")
                             or (path.startswith(_JOBS + "/") and path.endswith("/rollback")))
                self._check_host(required=sensitive)
                is_studio = path.startswith(_STUDIO)
                is_workbench = path.startswith((_FILES, _TERMINAL))
                if is_studio:
                    self._authenticate(required=sensitive or is_workbench or path in (_SETTINGS, _SETTINGS_TEST))
                    record = path != _STUDIO + "diagnostics"
                has_body = self.command == "POST" or (
                    is_workbench and ("Content-Length" in self.headers or "Transfer-Encoding" in self.headers)
                )
                limit = _MAX_WRITE_BODY if path == _FILE_WRITE and self.command == "POST" else _MAX_BODY
                body = self._body(limit) if has_body else {}
                if is_workbench:
                    self._workbench(path, query, body)
                elif is_studio:
                    self._studio(path, query, body)
                elif self.command in ("GET", "HEAD"):
                    self._dashboard(path, query)
                else:
                    self.send_error(405)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True
            except _RequestError as exc:
                self._error(exc.status, str(exc))
            except SolveConflictError as exc:
                self._error(409, str(exc))
            except BudgetReconciliationError as exc:
                self._error(409, str(exc), error_code="budget_reconciliation_required")
            except PermissionError as exc:
                self._error(403, _Redactor(studio._secrets()).text(str(exc)))
            except KeyError:
                self.send_error(404)
            except TypeError:
                self._error(400, "Invalid or missing request parameters")
            except ValueError as exc:
                # Built-in parsers may include their input in an exception.
                self._error(400, _Redactor(studio._secrets()).text(str(exc)))
            except Exception:  # noqa: BLE001 - exclude server internals from HTTP responses.
                self.send_error(500)
            finally:
                if record and self._response_status is not None:
                    studio.record_diagnostic_stage(
                        "http", started, self._response_status, ok=self._response_status < 400,
                        error_code=self._response_error,
                    )

        do_GET = do_HEAD = do_POST = _dispatch

        def _disconnected(self) -> bool:
            try:
                ready, _, _ = select.select([self.connection], [], [], 0)
                return bool(ready) and self.connection.recv(1, socket.MSG_PEEK) == b""
            except (OSError, ValueError):
                return True

        def _workbench(self, path: str, query: dict[str, list[str]], body: dict[str, Any]) -> None:
            if self.command in ("GET", "HEAD"):
                if path == _FILES + "list":
                    self._json(200, studio.list_files(
                        _file_query(query, "path"), query=_file_query(query, "query"),
                    ))
                elif path == _FILES + "read":
                    self._json(200, studio.read_file(_file_query(query, "path", required=True)))
                elif path == _TERMINAL + "status":
                    self._json(200, studio.terminal_status())
                else:
                    self.send_error(404)
            elif self.command == "POST":
                if path.startswith(_FILES) and "path" in body and "rel_path" not in body:
                    body["rel_path"] = body.pop("path")
                actions: dict[str, Callable[..., dict[str, Any]]] = {
                    _FILE_WRITE: studio.write_file,
                    _FILES + "mkdir": studio.create_directory,
                    _FILES + "rename": studio.rename_path,
                    _FILES + "delete": studio.delete_path,
                    _TERMINAL + "cancel": studio.cancel_terminal,
                }
                action = actions.get(path)
                if path == _TERMINAL + "exec":
                    self._json(200, studio._exec_terminal(**body, disconnected=self._disconnected))
                elif action is None:
                    self.send_error(404)
                else:
                    self._json(200, action(**body))
            else:
                self.send_error(405)

        def _dashboard(self, path: str, query: dict[str, list[str]]) -> None:
            if path in {"/", "/index.html", "/dashboard", "/dashboard/"}:
                self._respond(200, html, "text/html")
            elif path == "/api/runs":
                self._json(200, {"runs": [run.to_dict() for run in store.list_runs()]})
            elif path == "/api/compare":
                run_ids = list(dict.fromkeys(_parameter(query, "runs").split(",")))
                if "" in run_ids:
                    raise ValueError("Expected nonempty run IDs")
                runs = [store.get_run(run_id).to_dict() for run_id in run_ids]
                self._json(200, {
                    "runs": runs, "rows": [row.to_dict() for row in store.compare_runs(run_ids)],
                })
            elif path == "/api/instance":
                detail = store.load_instance_detail(
                    _parameter(query, "run"), _parameter(query, "instance"),
                )
                self._json(200, detail.to_dict())
            elif path.startswith("/api/runs/"):
                self._run_data(path.removeprefix("/api/runs/"))
            else:
                self.send_error(404)

        def _run_data(self, route: str) -> None:
            if route.endswith("/instances"):
                run_id = route.removesuffix("/instances")
                try:
                    store.get_run(run_id)
                except KeyError:
                    pass  # The final segment can also be an instance ID.
                else:
                    rows = store.compare_runs([run_id])
                    self._json(200, {"instances": [
                        {"instance_id": row.instance_id, "repo": row.repo, **row.per_run[run_id]}
                        for row in rows
                    ]})
                    return
            # Run IDs can contain slashes, including directories named "instances".
            separator = max(("/instances/", "/trajectories/"), key=route.rfind)
            run_id, matched, iid = route.rpartition(separator)
            if not matched:
                self.send_error(404)
                return
            if not run_id:
                raise ValueError("Expected a run ID")
            if separator == "/instances/":
                self._json(200, store.load_instance_detail(run_id, iid).to_dict())
            elif store.has_instance_trajectory(run_id, iid):
                detail = store.load_instance_detail(run_id, iid)
                if detail.trajectory is None:
                    self.send_error(404)
                else:
                    self._json(200, detail.trajectory.to_dict())
            else:
                self.send_error(404)

        def _studio(self, path: str, query: dict[str, list[str]], body: dict[str, Any]) -> None:
            if self.command in ("GET", "HEAD"):
                if path == _STUDIO + "status":
                    self._json(200, studio.status())
                elif path == _STUDIO + "diagnostics":
                    self._json(200, studio.diagnostics())
                elif path == _STUDIO + "git/check":
                    self._json(200, studio.check_git())
                elif path == _SETTINGS:
                    self._json(200, studio.get_settings())
                elif path == _APPROVALS:
                    self._json(200, {"approvals": studio.pending_approvals()})
                elif path == _JOBS:
                    self._json(200, {"jobs": studio.list_jobs()})
                elif path == _STUDIO + "pool/status":
                    self._json(200, studio.pool_status())
                elif path == _STUDIO + "mcp/config-example":
                    config = studio.mcp_config_example(
                        _parameter(query, "repo") if "repo" in query else None,
                        allow_write=_query_bool(query, "allow_write"),
                        fmt=_parameter(query, "format") if "format" in query else "json",
                    )
                    if isinstance(config, str):
                        self._respond(200, config.encode("utf-8"), "application/toml")
                    else:
                        self._json(200, config)
                else:
                    self._solve_job(path, body)
            elif self.command == "POST":
                if path == _HISTORY_CLEAR:
                    if body:
                        raise ValueError("Clear history does not accept parameters")
                    self._json(200, studio.clear_history())
                elif path == _STUDIO + "solve/start":
                    if any(key in body and body[key] is None for key in (
                        "repo", "max_steps", "max_cost_usd", "thinking", "with_compaction",
                        "with_loop_recovery", "daily_max_cost_usd", "monthly_max_cost_usd",
                    )):
                        raise ValueError("Solve parameters must be omitted or have a value")
                    self._json(202, studio.start_solve(**body))
                elif path == _SETTINGS:
                    self._json(200, studio.update_settings(body))
                elif path == _SETTINGS_TEST:
                    self._json(200, studio.test_llm_connection(body))
                elif path == _CREDENTIALS:
                    self._json(200, studio.set_credentials(**body))
                elif path.startswith(_APPROVALS + "/"):
                    match = re.fullmatch(re.escape(_APPROVALS) + r"/([^/]+)/decision", path)
                    if match is None:
                        self.send_error(404)
                    else:
                        self._json(200, studio.decide_approval(match[1], **body))
                elif path == _STUDIO + "mcp/discover":
                    self._json(200, studio.discover_mcp(**body))
                elif path == _STUDIO + "pool/gc":
                    self._json(200, studio.pool_gc(**body))
                else:
                    self._solve_job(path, body)
            else:
                self.send_error(405)

        def _solve_job(self, path: str, body: dict[str, Any]) -> None:
            match = re.fullmatch(re.escape(_JOBS) + r"/([^/]+)(?:/(events|cancel|rollback))?", path)
            if match is None:
                self.send_error(404)
                return
            job_id, action = match.groups()
            if self.command == "POST" and action == "cancel":
                if body:
                    raise ValueError("Cancel does not accept parameters")
                self._json(200, studio.cancel_job(job_id))
            elif self.command == "POST" and action == "rollback":
                if body:
                    raise ValueError("Rollback does not accept parameters")
                self._json(200, studio.rollback_job(job_id))
            elif self.command in ("GET", "HEAD") and action is None:
                self._json(200, studio.get_job(job_id))
            elif self.command in ("GET", "HEAD") and action == "events":
                self._sse(job_id)
            else:
                self.send_error(405)

        def _sse(self, job_id: str) -> None:
            cursor = self.headers.get("Last-Event-ID", "0")
            if not re.fullmatch(r"[0-9]{1,18}", cursor):
                raise ValueError("Invalid Last-Event-ID")
            if self.command == "HEAD":
                self._write_sse(job_id, int(cursor))
            else:
                with studio.watch_job_stream(job_id, self._disconnected):
                    self._write_sse(job_id, int(cursor))

        def _write_sse(self, job_id: str, cursor: int) -> None:
            events, snapshot = studio._subscribe_job(job_id, after=cursor, heartbeat=_HEARTBEAT)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command == "HEAD":
                return
            for sequence, event in events:
                if event is None:
                    self.wfile.write(b": heartbeat\n\n")
                else:
                    self.wfile.write(f"id: {sequence}\ndata: ".encode() + _json_bytes(event) + b"\n\n")
                self.wfile.flush()
            self.wfile.write(b"event: done\ndata: " + _json_bytes(snapshot()) + b"\n\n")
            self.wfile.flush()

    server = _DesktopServer(host, port, Handler, studio)
    studio._auth_token = auth_token or ""
    return server


def serve_desktop(
    runs_dir: str | Path = "runs", *, repo: str | Path = ".", host: str = "127.0.0.1",
    port: int = 0, auth_token: str | None = None, print_ready_json: bool = False,
    service: DesktopStudioService | None = None, watch_parent_stdin: bool = False,
) -> None:
    """Run the desktop HTTP server until interrupted."""
    server = create_desktop_server(
        runs_dir, repo=repo, host=host, port=port, auth_token=auth_token, service=service,
    )
    previous: dict[signal.Signals, Any] = {}
    stopper: Thread | None = None

    def stop(signum: int, frame: FrameType | None) -> None:
        nonlocal stopper
        if stopper is None:
            stopper = Thread(target=server.shutdown, name="desktop-http-shutdown")
            stopper.start()

    def watch_stdin() -> None:
        try:
            if sys.stdin is not None:
                # A blocked read on sys.stdin.buffer can hold its lock during interpreter shutdown.
                with os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0) as pipe:
                    while pipe.read(1) != b"":
                        pass
        except (OSError, ValueError):
            # A failed pipe is no longer a reliable indication that the parent is alive.
            pass
        server.shutdown()

    try:
        if current_thread() is main_thread():
            for signum in (signal.SIGTERM, signal.SIGINT):
                previous[signum] = signal.signal(signum, stop)
        url_host = "[::1]" if host == "::1" else "127.0.0.1"
        url = f"http://{url_host}:{server.server_port}"
        if print_ready_json:
            print(json.dumps({
                "url": url, "host": host, "port": server.server_port, "pid": os.getpid(),
            }), flush=True)
        else:
            print(f"Desktop {url}", flush=True)
        if watch_parent_stdin:
            Thread(target=watch_stdin, name="desktop-parent-watch", daemon=True).start()
        server.serve_forever(poll_interval=0.1)
    finally:
        # Keep signal handlers installed through cancellation and resource cleanup.
        try:
            server.server_close()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
