"""Mount MCP tools in the agent's ordered tool registry."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from types import TracebackType
from typing import Any, Self

from harness.config import redact_api_keys
from harness.events.schema import Observation
from harness.mcp.client import HttpMCPClient, MCPToolDefinition, StdioMCPClient
from harness.mcp.config import MCPServerConfig
from harness.mcp.protocol import MCPProtocolError, MCPTransportError
from harness.runtime.base import truncate_head_tail
from harness.tools.registry import ToolHandler, ToolRegistry, ToolSpec

_LOG = logging.getLogger(__name__)
_Client = StdioMCPClient | HttpMCPClient


def _normalized_name(server: str, tool: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", f"mcp__{server}__{tool}")


def _validate_name(name: str, tool: str) -> None:
    if not tool or len(name) > 64:
        raise ValueError("Namespaced MCP tool name must have a nonempty tool name and at most 64 characters")


def namespace_tool_name(server: str, tool: str) -> str:
    name = _normalized_name(server, tool)
    _validate_name(name, tool)
    return name


class MCPToolManager:
    """Discover and register tools in server-name, then original tool-name order."""

    def __init__(
        self, registry: ToolRegistry,
        configs: Mapping[str, MCPServerConfig] | Iterable[MCPServerConfig],
        *, strict: bool = False, max_output_chars: int = 8000,
        secrets: Iterable[str] = (),
    ) -> None:
        self.registry = registry
        self.configs = tuple(configs.values() if isinstance(configs, Mapping) else configs)
        self.strict = strict
        self.max_output_chars = max_output_chars
        self.errors: dict[str, str] = {}
        self._secrets = tuple(sorted(
            {value for value in secrets if value}
            | {value for config in self.configs for value in config.secret_values()},
        ))
        self._clients: list[_Client] = []
        self._started = False

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def start(self) -> None:
        if self._started:
            return
        specs: list[ToolSpec] = []
        names: set[str] = set()
        try:
            for config in sorted(self.configs, key=lambda config: config.name):
                if not config.enabled:
                    continue
                client = StdioMCPClient(config) if config.transport == "stdio" else HttpMCPClient(config)
                self._clients.append(client)
                try:
                    client.start()
                    server_specs = self._discover(client, names)
                except (MCPProtocolError, MCPTransportError, ValueError) as exc:
                    client.close()
                    self._clients.remove(client)
                    detail = redact_api_keys(str(exc), self._secrets)
                    self.errors[config.name] = detail
                    if self.strict:
                        raise MCPTransportError(f"MCP server {config.name} failed: {detail}") from None
                    _LOG.warning("MCP server %s skipped: %s", config.name, detail)
                    continue
                specs.extend(server_specs)
                names.update(spec.name for spec in server_specs)
            for spec in specs:
                self.registry.register(spec)
            self._started = True
        finally:
            if not self._started:
                self.close()

    def _discover(self, client: _Client, registered: set[str]) -> list[ToolSpec]:
        config = client.config
        specs = []
        names: set[str] = set()
        for tool in sorted(client.list_tools(), key=lambda tool: tool.name):
            name = _normalized_name(config.name, tool.name)
            aliases = {tool.name, name}
            if config.allowed_tools is not None and aliases.isdisjoint(config.allowed_tools):
                continue
            if not aliases.isdisjoint(config.denied_tools):
                continue
            _validate_name(name, tool.name)
            if name in names or name in registered or self.registry.has(name):
                raise ValueError(f"Duplicate tool registration: {name}")
            names.add(name)
            specs.append(ToolSpec(name, tool.description, tool.input_schema, self._handler(client, tool, name)))
        return specs

    def _handler(self, client: _Client, tool: MCPToolDefinition, name: str) -> ToolHandler:
        def execute(**arguments: Any) -> Observation:
            try:
                result = client.call_tool(tool.name, arguments)
                text, status = result.text, "error" if result.is_error else "ok"
            except (MCPProtocolError, MCPTransportError) as exc:
                text, status = str(exc), "error"
            text, truncated = truncate_head_tail(
                redact_api_keys(text, self._secrets), max_chars=self.max_output_chars,
            )
            return Observation(name, status, text, truncated=truncated)

        return execute

    def close(self) -> None:
        while self._clients:
            client = self._clients.pop()
            try:
                client.close()
            except (OSError, MCPTransportError) as exc:
                _LOG.warning("MCP client cleanup failed: %s", redact_api_keys(str(exc), self._secrets))
