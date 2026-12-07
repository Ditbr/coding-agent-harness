"""Expose repository tools as an MCP server over newline-delimited stdio."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, BinaryIO

from harness import __version__
from harness.events.schema import Observation
from harness.mcp.protocol import (
    DEFAULT_MAX_MESSAGE_BYTES,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    MCPProtocolError,
    MCPTransportError,
    Message,
    RequestId,
    encode_message,
    make_error,
    make_result,
    negotiate_protocol_version,
    parse_json,
    validate_message,
)
from harness.repomap.mapper import RepoMapper
from harness.runtime.base import truncate_head_tail
from harness.runtime.local import LocalWorkspaceRuntime
from harness.tools.aci import build_default_tool_registry
from harness.tools.registry import ToolSpec

_JSON_TYPES = {"string": str, "integer": int, "boolean": bool, "array": list}


class HarnessMCPServer:
    def __init__(
        self, repo: str | Path, *, allow_write: bool = False,
        max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES,
    ) -> None:
        if type(max_message_bytes) is not int or max_message_bytes <= 0:
            raise ValueError("max_message_bytes must be a positive integer")
        self.runtime = LocalWorkspaceRuntime(repo)
        self.runtime.start()
        self.mapper = RepoMapper(self.runtime)
        self.max_message_bytes = max_message_bytes
        self._awaiting_initialized = False
        self._initialized = False
        names = ["view_file", "search_code"]
        if allow_write is True:
            names.append("edit_file")
        self._registry = build_default_tool_registry(self.runtime).select(*names)
        self._registry.register(ToolSpec(
            "list_files", "List files inside the repository.",
            {"type": "object", "properties": {"path": {"type": "string", "default": "."}}},
            self._list_files,
        ))
        self._registry.register(ToolSpec(
            "get_repo_map", "Return a compact map of Python symbols in the repository.",
            {"type": "object", "properties": {
                "focus_files": {"type": "array", "items": {"type": "string"}},
                "query": {"type": "string", "default": ""},
                "max_tokens": {"type": "integer", "minimum": 1, "default": 1500},
            }},
            self._get_repo_map,
        ))
        self._registry.register(ToolSpec(
            "git_status_diff", "Inspect Git status and staged and unstaged tracked changes.",
            {"type": "object", "properties": {"include_diff": {"type": "boolean", "default": True}}},
            self._git_status_diff,
        ))
        self._tools: dict[str, Message] = {}
        for schema in self._registry.schemas():
            spec = schema["function"]
            name = spec["name"]
            read_only = name != "edit_file"
            self._tools[name] = {
                "name": name, "description": spec["description"],
                "inputSchema": {**spec["parameters"], "additionalProperties": False},
                "annotations": {"readOnlyHint": read_only, "destructiveHint": not read_only},
            }

    def _list_files(self, path: str = ".") -> Observation:
        files = self.runtime.list_files(path)
        return Observation("list_files", "ok", "\n".join(files) or "(No repository files.)")

    def _get_repo_map(
        self, focus_files: list[str] | None = None, query: str = "", max_tokens: int = 1500,
    ) -> Observation:
        for path in focus_files or ():
            if Path(path) == Path(".") or ".." in Path(path).parts:
                return Observation("get_repo_map", "error", "Expected repository-relative focus files.")
            # Apply the same containment check as the file tools, including symlink targets.
            self.runtime.list_files(path)
        max_tokens = min(max_tokens, 1500)
        try:
            result = self.mapper.build_ranked_map(query, focus_files, max_tokens)
        except Exception:  # noqa: BLE001 - optional parsing and ranking can fail independently.
            result = self.mapper.build_map(focus_files, max_tokens)
        return Observation("get_repo_map", "ok", result)

    def _git_status_diff(self, include_diff: bool = True) -> Observation:
        # Patch export snapshots untracked files and writes Git objects. Inspect
        # tracked diffs directly and keep Git in the server's own process group.
        git = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false"]
        env = {name: value for name in ("PATH", "SystemRoot", "PATHEXT")
               if (value := os.environ.get(name)) is not None}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [*git, *args], cwd=self.runtime.workspace_root, env=env, timeout=20,
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )

        # Git can run repository-configured content filters during inspection.
        filters = run("config", "--null", "--name-only", "--get-regexp",
                      r"^filter\..*\.(clean|process|required)$")
        if filters.returncode not in (0, 1):
            return Observation("git_status_diff", "error", filters.stderr.strip())
        for key in dict.fromkeys(filters.stdout.rstrip("\0").split("\0")):
            if key:
                value = "false" if key.endswith(".required") else ""
                git.extend(["-c", f"{key}={value}"])

        status = run("status", "--short", "--ignore-submodules=all", "--", ".")
        if status.returncode != 0:
            return Observation("git_status_diff", "error", status.stderr.strip())
        parts = [f"git status:\n{status.stdout.strip() or '(clean working tree)'}"]
        if include_diff:
            for flags, label in ((("--cached",), "staged"), ((), "unstaged")):
                diff = run(
                    "diff", *flags, "--no-ext-diff", "--no-textconv", "--ignore-submodules=all", "--", ".",
                )
                if diff.returncode != 0:
                    return Observation("git_status_diff", "error", diff.stderr.strip())
                parts.append(f"git diff ({label}):\n{diff.stdout.strip() or '(no changes)'}")
        return Observation("git_status_diff", "ok", "\n\n".join(parts))

    @staticmethod
    def _validate_arguments(schema: Message, arguments: Message) -> None:
        properties = schema["properties"]
        if set(arguments) - properties.keys() or any(
            key not in arguments for key in schema.get("required", ())
        ):
            raise MCPProtocolError("Missing or unexpected tool arguments", INVALID_PARAMS)
        for key, value in arguments.items():
            spec = properties[key]
            if (type(value) is not _JSON_TYPES[spec["type"]]
                    or ("minimum" in spec and value < spec["minimum"])
                    or ("items" in spec and isinstance(value, list) and any(
                        type(item) is not _JSON_TYPES[spec["items"]["type"]] for item in value
                    ))):
                raise MCPProtocolError(f"Invalid tool argument: {key}", INVALID_PARAMS)

    def _call(self, params: Message) -> Message:
        name, arguments = params.get("name"), params.get("arguments", {})
        if not isinstance(name, str) or not isinstance(arguments, dict):
            raise MCPProtocolError("tools/call requires a tool name and object arguments", INVALID_PARAMS)
        if name not in self._tools:
            raise MCPProtocolError("Unknown MCP tool", INVALID_PARAMS)
        self._validate_arguments(self._tools[name]["inputSchema"], arguments)
        result = self._registry.execute(name, arguments)
        # Leave room for the envelope and for JSON escaping of Unicode and controls.
        content, _ = truncate_head_tail(result.content, max_chars=8000)
        return {"content": [{"type": "text", "text": content}], "isError": result.status != "ok"}

    def _dispatch(self, method: str, params: Message) -> Message:
        if method == "ping":
            return {}
        if method == "initialize":
            version = params.get("protocolVersion")
            if not isinstance(version, str) or not version:
                raise MCPProtocolError("initialize requires protocolVersion", INVALID_PARAMS)
            if self._awaiting_initialized or self._initialized:
                raise MCPProtocolError("MCP session already initialized")
            self._awaiting_initialized = True
            return {
                "protocolVersion": negotiate_protocol_version(version),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "coding-harness", "version": __version__},
            }
        if method not in {"tools/list", "tools/call"}:
            raise MCPProtocolError("Method not found", METHOD_NOT_FOUND)
        if not self._initialized:
            raise MCPProtocolError("MCP session is not initialized")
        if method == "tools/list":
            if "cursor" in params:
                raise MCPProtocolError("Unknown tools/list cursor", INVALID_PARAMS)
            return {"tools": list(self._tools.values())}
        return self._call(params)

    def handle_message(self, value: Any) -> Message | None:
        try:
            message = validate_message(value)
        except MCPProtocolError as exc:
            request_id = None
            if exc.code == INVALID_PARAMS:
                if "id" not in value:
                    return None
                request_id = value["id"]
            return make_error(request_id, exc.code, str(exc))
        if "method" not in message:
            return None
        method = message["method"]
        if "id" not in message:
            if method == "notifications/initialized" and self._awaiting_initialized:
                self._initialized = True
                self._awaiting_initialized = False
            return None
        request_id = message["id"]
        try:
            result = self._dispatch(method, message.get("params", {}))
        except MCPProtocolError as exc:
            return make_error(request_id, exc.code, str(exc))
        except Exception:  # noqa: BLE001 - isolate failures at the RPC boundary.
            return make_error(request_id, INTERNAL_ERROR, "Internal MCP server error")
        return make_result(request_id, result)

    def _frame(self, data: bytes) -> Message | list[Message] | None:
        try:
            value = parse_json(data, self.max_message_bytes)
        except MCPProtocolError as exc:
            return make_error(None, exc.code, str(exc))
        if isinstance(value, list):
            if not value:
                return make_error(None, INVALID_REQUEST, "Empty JSON-RPC batch")
            return [reply for item in value if (reply := self.handle_message(item)) is not None] or None
        return self.handle_message(value)

    def _send(self, output: BinaryIO, reply: Message | list[Message]) -> None:
        try:
            data = encode_message(reply, self.max_message_bytes)
        except (MCPProtocolError, MCPTransportError):
            request_id: RequestId | None = reply.get("id") if isinstance(reply, dict) else None
            try:
                data = encode_message(
                    make_error(request_id, INTERNAL_ERROR, "MCP response exceeds limits"),
                    self.max_message_bytes,
                )
            except MCPTransportError:
                return
        output.write(data + b"\n")
        output.flush()

    def serve_stdio(self, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> None:
        """Serve one session until EOF without owning the input or output streams."""
        source = sys.stdin.buffer if stdin is None else stdin
        output = sys.stdout.buffer if stdout is None else stdout
        self._initialized = self._awaiting_initialized = False
        while line := source.readline(self.max_message_bytes + 2):
            data = line.removesuffix(b"\n").removesuffix(b"\r")
            if len(data) > self.max_message_bytes or not line.endswith(b"\n"):
                self._send(output, make_error(None, INVALID_REQUEST, "Oversized or incomplete MCP frame"))
                while line and not line.endswith(b"\n"):
                    line = source.readline(self.max_message_bytes + 2)
                continue
            if (reply := self._frame(data)) is not None:
                self._send(output, reply)
