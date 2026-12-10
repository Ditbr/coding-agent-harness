"""Serve indexed dashboard data over a local, read-only HTTP interface."""

from __future__ import annotations

import json
import re
import socket
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, unquote

from .loader import DashboardStore

_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
)
_BAD_ESCAPE = re.compile(r"%(?![0-9a-fA-F]{2})")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _read_index() -> str:
    return files(__package__).joinpath("assets", "index.html").read_text(encoding="utf-8")


def _check_path(value: str) -> None:
    if ".." in value or "\\" in value or _CONTROL.search(value):
        raise ValueError("Invalid request path or identifier")


def _parameter(query: dict[str, list[str]], key: str) -> str:
    values = query.get(key, [])
    if len(values) != 1 or not values[0]:
        raise ValueError(f"Expected one {key} parameter")
    _check_path(values[0])
    return values[0]


def create_dashboard_server(
    runs_dir: Path, *, host: str = "127.0.0.1", port: int = 8765, allow_remote: bool = False,
) -> ThreadingHTTPServer:
    """Bind a server with an indexed registry and lazily loaded instance details."""
    if host not in ("127.0.0.1", "localhost", "::1") and not allow_remote:
        raise ValueError("Refusing to bind unauthenticated dashboard to a non-loopback host without allow_remote=True")
    store = DashboardStore(runs_dir)
    html = _read_index().encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def _respond(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if content_type == "text/html":
                self.send_header("Content-Security-Policy", _CSP)
            if code == 405:
                self.send_header("Allow", "GET, HEAD")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, value: object) -> None:
            self._respond(code, json.dumps(value, allow_nan=False).encode(), "application/json")

        def send_error(
            self, code: int, message: str | None = None, explain: str | None = None
        ) -> None:
            self.close_connection = True
            self._json(code, {"error": self.responses.get(code, ("Request failed",))[0]})

        def _reject_method(self) -> None:
            self.send_error(405)

        def __getattr__(self, name: str) -> Callable[[], None]:
            # BaseHTTPRequestHandler dispatches even extension methods through do_*.
            if name.startswith("do_"):
                return self._reject_method
            raise AttributeError(name)

        def do_GET(self) -> None:
            try:
                # Use the original target. The base handler normalizes leading //.
                parts = self.requestline.split(" ")
                if len(parts) not in {2, 3} or not parts[1]:
                    raise ValueError("Invalid request target")
                target = parts[1]
                _check_path(target)
                if not target.startswith("/") or target.startswith("//") or "#" in target:
                    raise ValueError("Expected a local request path")
                if _BAD_ESCAPE.search(target):
                    raise ValueError("Invalid URL encoding")
                raw_path, _, raw_query = target.partition("?")
                path = unquote(raw_path, errors="strict")
                _check_path(path)
                if path.startswith("//"):
                    raise ValueError("Invalid request path")
                _check_path(unquote(raw_query, errors="strict"))
                query = parse_qs(raw_query, keep_blank_values=True, errors="strict")
                if path in {"/", "/index.html"}:
                    self._respond(200, html, "text/html")
                elif path == "/api/runs":
                    self._json(200, {"runs": [run.to_dict() for run in store.list_runs()]})
                elif path == "/api/compare":
                    run_ids = list(dict.fromkeys(_parameter(query, "runs").split(",")))
                    if "" in run_ids:
                        raise ValueError("Expected nonempty run IDs")
                    runs = [store.get_run(run_id).to_dict() for run_id in run_ids]
                    rows = [row.to_dict() for row in store.compare_runs(run_ids)]
                    self._json(200, {"runs": runs, "rows": rows})
                elif path == "/api/instance":
                    run_id = _parameter(query, "run")
                    instance_id = _parameter(query, "instance")
                    self._detail(run_id, instance_id)
                elif path.startswith("/api/runs/") and "/instances/" in path[10:]:
                    run_id, _, instance_id = path.removeprefix("/api/runs/").rpartition(
                        "/instances/"
                    )
                    self._detail(run_id, instance_id)
                else:
                    self.send_error(404)
            except ValueError:
                self.send_error(400)
            except KeyError:
                self.send_error(404)
            except OSError:
                self.send_error(500)

        def _detail(self, run_id: str, instance_id: str) -> None:
            if not run_id:
                raise ValueError("Expected a run ID")
            detail = store.load_instance_detail(run_id, instance_id)
            self._json(200, detail.to_dict())

        do_HEAD = do_GET

    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ":" in host else socket.AF_INET

    return Server((host, port), Handler)


def serve_dashboard(
    runs_dir: Path, *, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False,
    allow_remote: bool = False,
) -> None:
    """Serve until interrupted, optionally opening the bound address in a browser."""
    with create_dashboard_server(runs_dir, host=host, port=port, allow_remote=allow_remote) as server:
        url_host = f"[{host}]" if ":" in host else host
        url = f"http://{url_host}:{server.server_port}/"
        print(f"Dashboard {url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
