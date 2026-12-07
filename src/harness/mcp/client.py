"""Synchronous MCP clients for stdio and Streamable HTTP."""

from __future__ import annotations

import http.client
import os
import queue
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Self, TypeVar
from urllib.response import addinfourl

from harness import __version__
from harness.mcp.config import MCPServerConfig
from harness.mcp.protocol import (
    DEFAULT_MAX_MESSAGE_BYTES,
    SUPPORTED_PROTOCOL_VERSIONS,
    MCPProtocolError,
    MCPTransportError,
    Message,
    decode_packet,
    encode_message,
    extract_tool_result,
    make_notification,
    make_request,
)

T = TypeVar("T")
_STDIO_ENV = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "TMPDIR",
              "TEMP", "TMP", "SystemRoot", "COMSPEC", "PATHEXT", "USERPROFILE",
              "APPDATA", "LOCALAPPDATA", "SYSTEMDRIVE")


@dataclass(frozen=True, slots=True)
class MCPToolDefinition:
    name: str
    description: str
    input_schema: Message
    annotations: Message = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MCPCallResult:
    text: str
    is_error: bool
    raw_content: list[Message]


def _remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise MCPTransportError("MCP request timed out")
    return min(seconds, threading.TIMEOUT_MAX)


def _receive(inbox: queue.Queue[T | Exception], deadline: float) -> T:
    try:
        item = inbox.get(timeout=_remaining(deadline))
    except queue.Empty:
        raise MCPTransportError("MCP request timed out") from None
    if isinstance(item, Exception):
        raise item
    return item


def _reply(messages: list[Message], request_id: int) -> Message | None:
    for message in messages:
        method = message.get("method")
        if method is not None and method.startswith("notifications/") and "id" not in message:
            continue
        if method is not None or message["id"] != request_id:
            raise MCPProtocolError("Unexpected MCP message while waiting for a response")
        return message
    return None


class _MCPClient(ABC):
    def __init__(self, config: MCPServerConfig, *, max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES):
        if type(max_message_bytes) is not int or max_message_bytes <= 0:
            raise ValueError("max_message_bytes must be a positive integer")
        self.config = config
        self.max_message_bytes = max_message_bytes
        self.protocol_version: str | None = None
        self._lock = threading.RLock()
        self._next_id = 0

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def start(self) -> None:
        with self._lock:
            if self.protocol_version is not None:
                return
            try:
                self._open()
                result = self._request("initialize", {
                    "protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[0],
                    "capabilities": {},
                    "clientInfo": {"name": "coding-harness", "version": __version__},
                })
                version = result.get("protocolVersion")
                if version not in SUPPORTED_PROTOCOL_VERSIONS:
                    raise MCPProtocolError("Server selected an unsupported MCP protocol version")
                self.protocol_version = version
                self._exchange(make_notification("notifications/initialized"), None)
            except BaseException:
                self.close()
                raise

    @abstractmethod
    def _open(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def _exchange(self, message: Message, request_id: int | None) -> Message | None: ...

    def _request(self, method: str, params: Message | None = None) -> Message:
        with self._lock:
            if method != "initialize" and self.protocol_version is None:
                raise MCPTransportError("MCP client is not connected")
            self._next_id += 1
            reply = self._exchange(make_request(method, self._next_id, params), self._next_id)
            if reply is None:
                raise MCPProtocolError("Missing MCP response")
            if "error" in reply:
                error = reply["error"]
                raise MCPProtocolError(error["message"], error["code"])
            result = reply["result"]
            if not isinstance(result, dict):
                raise MCPProtocolError("MCP result must be an object")
            return result

    def ping(self) -> None:
        self._request("ping")

    def list_tools(self) -> list[MCPToolDefinition]:
        tools = []
        seen_cursors: set[str] = set()
        params = None
        while True:
            result = self._request("tools/list", params)
            definitions = result.get("tools")
            if not isinstance(definitions, list):
                raise MCPProtocolError("Invalid tools/list result")
            for tool in definitions:
                if not isinstance(tool, dict):
                    raise MCPProtocolError("Invalid MCP tool definition")
                name, description = tool.get("name"), tool.get("description", "")
                schema, annotations = tool.get("inputSchema"), tool.get("annotations", {})
                if (not isinstance(name, str) or not name or not isinstance(description, str)
                        or not isinstance(schema, dict) or schema.get("type") != "object"
                        or not isinstance(annotations, dict)):
                    raise MCPProtocolError("Invalid MCP tool definition")
                tools.append(MCPToolDefinition(name, description, schema, annotations))
            if "nextCursor" not in result:
                return tools
            cursor = result["nextCursor"]
            if not isinstance(cursor, str) or cursor in seen_cursors:
                raise MCPProtocolError("Invalid or repeated tools/list cursor")
            seen_cursors.add(cursor)
            params = {"cursor": cursor}

    def call_tool(self, name: str, arguments: Message) -> MCPCallResult:
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        return MCPCallResult(*extract_tool_result(result))


class StdioMCPClient(_MCPClient):
    """Run a child with separate pipe workers for bounded reads and writes."""

    def __init__(self, config: MCPServerConfig, *, max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES):
        super().__init__(config, max_message_bytes=max_message_bytes)
        if config.transport != "stdio":
            raise ValueError("StdioMCPClient requires a stdio config")
        self._process: subprocess.Popen[bytes] | None = None
        self._incoming: queue.Queue[bytes | Exception]
        self._outgoing: queue.Queue[bytes | None]
        self._written: queue.Queue[bool | Exception]
        self._stop = threading.Event()
        self._workers: tuple[threading.Thread, ...] = ()

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process is not None else None

    def _open(self) -> None:
        assert self.config.command is not None
        env = {name: value for name in _STDIO_ENV if (value := os.environ.get(name)) is not None}
        try:
            process = subprocess.Popen(
                [self.config.command, *self.config.args], cwd=self.config.cwd,
                env={**env, **self.config.env}, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=os.name != "nt",
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        except (OSError, ValueError):
            raise MCPTransportError("Could not launch MCP stdio server") from None
        self._process = process
        self._incoming = queue.Queue(maxsize=32)
        self._outgoing = queue.Queue()
        self._written = queue.Queue()
        self._stop = threading.Event()
        self._workers = (
            threading.Thread(target=self._read, args=(process,), daemon=True),
            threading.Thread(target=self._write, args=(process,), daemon=True),
        )
        for worker in self._workers:
            worker.start()

    def _publish(self, item: bytes | Exception) -> None:
        while not self._stop.is_set():
            try:
                self._incoming.put(item, timeout=0.05)
                return
            except queue.Full:
                continue

    def _read(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stdout is not None
        try:
            while not self._stop.is_set():
                line = process.stdout.readline(self.max_message_bytes + 2)
                if not line:
                    raise MCPTransportError("MCP stdio server closed stdout")
                if len(line.removesuffix(b"\n").removesuffix(b"\r")) > self.max_message_bytes:
                    raise MCPTransportError("MCP stdio frame exceeds the byte limit")
                if not line.endswith(b"\n"):
                    raise MCPTransportError("Incomplete MCP stdio frame")
                self._publish(line.removesuffix(b"\n").removesuffix(b"\r"))
        except OSError:
            self._publish(MCPTransportError("Could not read MCP stdout"))
        except MCPTransportError as exc:
            self._publish(exc)
        finally:
            process.stdout.close()

    def _write(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stdin is not None
        try:
            while (data := self._outgoing.get()) is not None:
                process.stdin.write(data)
                process.stdin.flush()
                self._written.put(True)
        except OSError:
            self._written.put(MCPTransportError("Could not write to MCP stdin"))
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass

    def _exchange(self, message: Message, request_id: int | None) -> Message | None:
        data = encode_message(message, self.max_message_bytes)
        deadline = time.monotonic() + self.config.timeout_seconds
        try:
            self._outgoing.put(data + b"\n")
            _receive(self._written, deadline)
            if request_id is None:
                return None
            while True:
                frame = _receive(self._incoming, deadline)
                reply = _reply(decode_packet(frame, self.max_message_bytes), request_id)
                if reply is not None:
                    return reply
        except (MCPTransportError, MCPProtocolError):
            self.close()
            raise

    def close(self) -> None:
        with self._lock:
            process = self._process
            self.protocol_version = None
            if process is None:
                return
            self._stop.set()
            self._outgoing.put(None)
            try:
                if os.name == "nt":
                    self._terminate_windows(process)
                else:
                    self._terminate_group(process)
            finally:
                for worker in self._workers:
                    if worker.ident is not None:
                        worker.join(timeout=0.2)
                self._process = None

    @staticmethod
    def _terminate_group(process: subprocess.Popen[bytes]) -> None:
        # A descendant can keep the group and its pipes alive after the leader exits.
        try:
            os.killpg(process.pid, signal.SIGTERM)
            deadline = time.monotonic() + 0.25
            while time.monotonic() < deadline:
                process.poll()
                os.killpg(process.pid, 0)
                time.sleep(0.01)
        except ProcessLookupError:
            process.wait()
            return
        except PermissionError:
            # Some systems report EPERM while a disappearing group is being reaped.
            try:
                process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (PermissionError, ProcessLookupError):
            if process.poll() is None:
                process.kill()
        process.wait()

    @staticmethod
    def _terminate_windows(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is None:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
            process.kill()
        process.wait()


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str,
        headers: Any, newurl: str,
    ) -> None:
        return None


class HttpMCPClient(_MCPClient):
    """MCP Streamable HTTP using a POST per JSON-RPC message."""

    def __init__(self, config: MCPServerConfig, *, max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES):
        super().__init__(config, max_message_bytes=max_message_bytes)
        if config.transport != "http":
            raise ValueError("HttpMCPClient requires an http config")
        self.session_id: str | None = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _RejectRedirects())
        self._pending: threading.Event | None = None

    def _open(self) -> None:
        self.session_id = None

    def close(self) -> None:
        with self._lock:
            try:
                if self.session_id is not None:
                    self._run_http(lambda deadline: self._send("DELETE", None, None, deadline), 1)
            except (MCPTransportError, MCPProtocolError):
                pass
            finally:
                self.session_id = None
                self.protocol_version = None

    def _run_http(self, operation: Callable[[float], T], timeout_cap: float | None = None) -> T:
        if self._pending is not None and not self._pending.is_set():
            raise MCPTransportError("Previous MCP HTTP request is still closing")
        timeout = self.config.timeout_seconds
        if timeout_cap is not None:
            timeout = min(timeout, timeout_cap)
        deadline = time.monotonic() + timeout
        result: queue.Queue[T | Exception] = queue.Queue(maxsize=1)
        completed = self._pending = threading.Event()

        def run() -> None:
            try:
                outcome: T | Exception = operation(deadline)
            except Exception as exc:  # noqa: BLE001 - propagate worker exceptions to the caller
                outcome = exc
            completed.set()
            result.put(outcome)

        # urllib socket timeouts protect individual I/O operations. The worker
        # also bounds the caller's wait across DNS, headers and slow-drip bodies.
        threading.Thread(target=run, daemon=True).start()
        return _receive(result, deadline)

    def _exchange(self, message: Message, request_id: int | None) -> Message | None:
        data = encode_message(message, self.max_message_bytes)
        reply, session = self._run_http(
            lambda deadline: self._send("POST", data, request_id, deadline),
        )
        if session is not None:
            self.session_id = session
        return reply

    def _send(
        self, method: str, data: bytes | None, request_id: int | None, deadline: float,
    ) -> tuple[Message | None, str | None]:
        assert self.config.url is not None
        managed = {"content-type", "accept", "mcp-session-id", "mcp-protocol-version"}
        headers = {key: val for key, val in self.config.headers.items() if key.lower() not in managed}
        headers["Accept"] = "application/json, text/event-stream"
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self.session_id is not None:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version is not None:
            headers["MCP-Protocol-Version"] = self.protocol_version
        try:
            request = urllib.request.Request(self.config.url, data, headers, method=method)
            with self._opener.open(request, timeout=_remaining(deadline)) as response:
                session = response.headers.get("Mcp-Session-Id") if method == "POST" else None
                if session is not None and (not session or any(not 33 <= ord(c) <= 126 for c in session)):
                    raise MCPProtocolError("Invalid MCP session identifier")
                if request_id is None:
                    if method == "POST":
                        for _ in self._chunks(response, deadline):
                            pass
                    return None, session
                return self._read_response(response, request_id, deadline), session
        except urllib.error.HTTPError as exc:
            exc.close()
            raise MCPTransportError(f"MCP HTTP request failed with status {exc.code}") from None
        except (OSError, http.client.HTTPException, ValueError, OverflowError):
            raise MCPTransportError("MCP HTTP connection or response failed") from None

    def _chunks(self, response: Any, deadline: float) -> Iterator[bytes]:
        remaining = self.max_message_bytes
        while True:
            _remaining(deadline)
            chunk: bytes = response.read1(min(16384, remaining + 1))
            if not chunk:
                return
            remaining -= len(chunk)
            if remaining < 0:
                raise MCPTransportError("MCP HTTP response exceeds the byte limit")
            yield chunk

    def _read_response(self, response: addinfourl, request_id: int, deadline: float) -> Message:
        length = response.headers.get("Content-Length")
        if length is not None and int(length) > self.max_message_bytes:
            raise MCPTransportError("MCP HTTP response exceeds the byte limit")
        chunks = self._chunks(response, deadline)
        content_type = response.headers.get_content_type()
        if content_type == "application/json":
            body = b"".join(chunks)
            if length is not None and len(body) != int(length):
                raise MCPTransportError("Incomplete MCP HTTP response")
            reply = _reply(decode_packet(body, self.max_message_bytes), request_id)
            if reply is not None:
                return reply
        elif content_type == "text/event-stream":
            for event in self._events(chunks):
                reply = _reply(decode_packet(event, self.max_message_bytes), request_id)
                if reply is not None:
                    return reply
        else:
            raise MCPTransportError("Unexpected MCP HTTP response Content-Type")
        raise MCPTransportError("MCP HTTP response ended before the requested reply")

    @staticmethod
    def _events(chunks: Iterator[bytes]) -> Iterator[bytes]:
        line = bytearray()
        event: list[bytes] = []
        skip_lf = False
        first_line = True
        for chunk in chunks:
            for byte in chunk:
                if skip_lf:
                    skip_lf = False
                    if byte == 10:
                        continue
                if byte not in (10, 13):
                    line.append(byte)
                    continue
                skip_lf = byte == 13
                field = bytes(line)
                line.clear()
                if first_line:
                    field = field.removeprefix(b"\xef\xbb\xbf")
                    first_line = False
                if not field and event:
                    yield b"\n".join(event)
                    event.clear()
                elif field == b"data" or field.startswith(b"data:"):
                    event.append(field.partition(b":")[2].removeprefix(b" "))
