"""Load and validate standard mcpServers configuration."""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from harness.mcp.protocol import DEFAULT_MAX_MESSAGE_BYTES, parse_json

_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}")
_ENV_REFERENCE = re.compile(r"\$\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9a-zA-Z-]+")


def _strings(value: Any, field_name: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or any(
        not isinstance(item, str) or "\0" in item for item in value
    ):
        raise ValueError(f"{field_name} must be an array of strings")
    return tuple(value)


def _validate_mapping(
    value: Any, field_name: str, secrets: set[str], *, expand_env: bool,
) -> dict[str, str]:
    if not isinstance(value, dict):
        raise TypeError(f"{field_name} must map names to strings")

    def expand(match: re.Match[str]) -> str:
        name = match[1]
        replacement = os.environ.get(name)
        if replacement is None:
            raise ValueError(f"Environment variable {name} is not set")
        if replacement:
            secrets.add(replacement)
        return replacement

    validated = {}
    for key, raw in value.items():
        if not isinstance(key, str) or not key or any(char in key for char in "\0="):
            raise ValueError(f"Invalid {field_name} name")
        if not isinstance(raw, str):
            raise TypeError(f"{field_name} values must be strings")
        rendered = _ENV_REFERENCE.sub(expand, raw) if expand_env else raw
        if "\0" in rendered or (field_name == "headers" and (
            not _HEADER_NAME.fullmatch(key)
            or any(char != "\t" and (ord(char) < 32 or ord(char) == 127 or ord(char) > 255)
                   for char in rendered)
        )):
            raise ValueError(f"Invalid {field_name} entry")
        validated[key] = rendered
    return validated


def _validate_url(url: str) -> None:
    try:
        if any(char.isspace() or ord(char) < 32 for char in url):
            raise ValueError
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.password is not None or parts.fragment
                or parts.port == 0):
            raise ValueError
    except ValueError:
        raise ValueError("url must be an http:// or https:// endpoint without credentials or a fragment") from None


@dataclass(frozen=True, slots=True)
class MCPServerConfig:
    name: str
    transport: Literal["stdio", "http"] | None = None
    command: str | None = None
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict, repr=False)
    cwd: str | None = None
    url: str | None = field(default=None, repr=False)
    headers: dict[str, str] = field(default_factory=dict, repr=False)
    timeout_seconds: float = 30
    enabled: bool = True
    allowed_tools: tuple[str, ...] | None = None
    denied_tools: tuple[str, ...] = ()
    _expanded_secrets: tuple[str, ...] = field(default=(), init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _NAME.fullmatch(self.name):
            raise ValueError("Invalid MCP server name")
        transport = self.transport if self.transport is not None else ("http" if self.url is not None else "stdio")
        if transport not in ("stdio", "http"):
            raise ValueError("transport must be 'stdio' or 'http'")
        for name in ("command", "cwd", "url"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip() or "\0" in value):
                raise ValueError(f"{name} must be a non-empty string")
        if transport == "stdio" and (not self.command or self.url is not None):
            raise ValueError("stdio requires command and accepts no url")
        if transport == "http":
            if self.url is None or self.command is not None:
                raise ValueError("http requires url and accepts no command")
            _validate_url(self.url)
        try:
            timeout_ok = (
                type(self.timeout_seconds) in (int, float)
                and math.isfinite(self.timeout_seconds) and self.timeout_seconds > 0
            )
        except OverflowError:
            timeout_ok = False
        if not timeout_ok or type(self.enabled) is not bool:
            raise ValueError("timeout_seconds must be finite and positive and enabled must be a boolean")

        secrets: set[str] = set()
        object.__setattr__(self, "transport", transport)
        object.__setattr__(self, "args", _strings(self.args, "args"))
        object.__setattr__(self, "denied_tools", _strings(self.denied_tools, "denied_tools"))
        if self.allowed_tools is not None:
            object.__setattr__(self, "allowed_tools", _strings(self.allowed_tools, "allowed_tools"))
        object.__setattr__(self, "env", _validate_mapping(self.env, "env", secrets, expand_env=self.enabled))
        object.__setattr__(self, "headers", _validate_mapping(self.headers, "headers", secrets, expand_env=self.enabled))
        object.__setattr__(self, "_expanded_secrets", tuple(sorted(secrets)))

    def secret_values(self) -> tuple[str, ...]:
        values = set(self._expanded_secrets) | set(self.env.values()) | set(self.headers.values())
        for name, value in self.headers.items():
            if name.lower() in {"authorization", "proxy-authorization"} and " " in value:
                parts = value.split(None, 1)
                if len(parts) == 2:
                    values.add(parts[1].strip())
        return tuple(sorted(values - {""}))


_CONFIG_FIELDS = frozenset(
    spec.name for spec in fields(MCPServerConfig) if spec.init
) - {"name"}


def parse_mcp_config(data: Any) -> dict[str, MCPServerConfig]:
    if not isinstance(data, dict) or not isinstance(servers := data.get("mcpServers"), dict):
        raise TypeError("MCP config must contain an mcpServers object")
    configs = {}
    for name, server in servers.items():
        if not isinstance(server, dict) or server.keys() - _CONFIG_FIELDS:
            raise ValueError("Invalid MCP server settings")
        configs[name] = MCPServerConfig(name=name, **server)
    return configs


def load_mcp_config(path: str | Path) -> dict[str, MCPServerConfig]:
    with Path(path).open("rb") as config_file:
        data = config_file.read(DEFAULT_MAX_MESSAGE_BYTES + 1)
    return parse_mcp_config(parse_json(data))


def render_client_config(
    repo: str | Path, *, allow_write: bool = False, executable: str = "coding-harness",
) -> dict[str, Any]:
    """Render the portable mcpServers entry for the Stage 2 CLI command."""
    args = ["mcp", "serve", "--repo", str(Path(repo).resolve())]
    if allow_write:
        args.append("--allow-write")
    return {"mcpServers": {"harness": {"command": executable, "args": args}}}


def render_codex_toml_config(
    repo: str | Path, *, allow_write: bool = False, executable: str = "coding-harness",
) -> str:
    entry = render_client_config(repo, allow_write=allow_write, executable=executable)["mcpServers"]["harness"]
    # JSON basic string and array syntax also works in TOML once DEL is escaped.
    command = json.dumps(entry["command"], ensure_ascii=False).replace("\x7f", r"\u007f")
    args = json.dumps(entry["args"], ensure_ascii=False).replace("\x7f", r"\u007f")
    return f"[mcp_servers.coding_harness]\ncommand = {command}\nargs = {args}\n"
