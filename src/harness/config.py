"""Typed configuration dataclasses for the Coding Agent Harness."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


def _unique_api_keys(keys: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(key for value in keys if (key := value.strip())))


def parse_api_keys(raw: str) -> tuple[str, ...]:
    return _unique_api_keys(tuple(re.split(r"[,;\n]", raw)))


def redact_api_keys(message: str, keys: tuple[str, ...]) -> str:
    if not keys:
        return message
    pattern = "|".join(re.escape(key) for key in sorted(keys, key=len, reverse=True))
    return re.sub(pattern, "[redacted]", message)


_DIAGNOSTIC_URL = re.compile(r"\b[a-z][a-z\d+.-]*://[^\s\"'<>]+", re.IGNORECASE)
_DIAGNOSTIC_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bbearer\s+[^\s,;\"']+",
    (r"\b[\w-]*(?:key|token|secret|password)[\"']?\s*[:=]\s*"
     r"(?:\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'|[^\s,;]+)"),
    r"\b(?:sk-|ghp_|gho_|AIza|xox[a-z]*-)[\w-]+\b",
    r"[a-f0-9]{32,}",
    r"\?[^\s\"'<>]*",
    r"\b[\w.!#$%&'*+/=?^`{|}~-]+@[\w.-]+\.[a-z]{2,}\b",
    r"(?<![\w.])(?!127\.0\.0\.1(?!\w|\.\d))(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)",
    r'''["'](?:[a-z]:[\\/]|\\\\|/)[^"'\r\n]+["']''',
    r"(?<!\w)(?:[a-z]:[\\/]|\\\\)[^\s\"'<>]+",
    r"(?<![:/])/(?!/)[^\s\"'<>]+|(?<!:)//[^\s\"'<>]+",
))


def _diagnostic_url(match: re.Match[str]) -> str:
    try:
        url = urlsplit(match[0])
        if url.hostname in {"127.0.0.1", "::1", "localhost"}:
            host = "[::1]" if url.hostname == "::1" else url.hostname
            port = f":{url.port}" if url.port is not None else ""
            return f"{url.scheme}://{host}{port}"
    except ValueError:
        pass
    return "[redacted]"


def redact_diagnostic_text(message: str, keys: tuple[str, ...] = ()) -> str:
    message = redact_api_keys(message, _unique_api_keys(keys))
    message = _DIAGNOSTIC_URL.sub(_diagnostic_url, message)
    for pattern in _DIAGNOSTIC_PATTERNS:
        message = pattern.sub("[redacted]", message)
    return message


def usd_to_cny_rate() -> float:
    return float(os.getenv("LLM_USD_TO_CNY", "7.2"))


@dataclass(slots=True)
class LLMConfig:
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "deepseek-chat"
    temperature: float = 0.0
    max_tokens: int = 8192
    timeout_seconds: int = 120
    max_retries: int = 3
    input_cost_per_1m_usd: float = 0.27
    cached_input_cost_per_1m_usd: float = 0.07
    output_cost_per_1m_usd: float = 1.10
    thinking: str = ""
    api_keys: tuple[str, ...] = ()

    def resolved_api_keys(self) -> tuple[str, ...]:
        return _unique_api_keys((self.api_key, *self.api_keys))

    @classmethod
    def from_env(cls) -> LLMConfig:
        defaults = cls()
        usd_to_cny = usd_to_cny_rate()
        api_keys = _unique_api_keys((
            os.getenv("LLM_API_KEY", ""), *parse_api_keys(os.getenv("LLM_API_KEYS", "")),
        ))

        def _rate(usd_var: str, cny_var: str, default: float) -> float:
            if usd_val := os.getenv(usd_var):
                return float(usd_val)
            if cny_val := os.getenv(cny_var):
                return float(cny_val) / usd_to_cny
            return default

        return cls(
            base_url=os.getenv("LLM_BASE_URL", defaults.base_url),
            api_key=api_keys[0] if api_keys else "",
            api_keys=api_keys,
            model=os.getenv("LLM_MODEL", defaults.model),
            temperature=float(os.getenv("LLM_TEMPERATURE", str(defaults.temperature))),
            max_tokens=int(os.getenv("LLM_MAX_TOKENS", str(defaults.max_tokens))),
            timeout_seconds=int(os.getenv("LLM_TIMEOUT_SECONDS", str(defaults.timeout_seconds))),
            input_cost_per_1m_usd=_rate(
                "LLM_INPUT_COST_PER_1M_USD", "LLM_INPUT_COST_PER_1M_CNY", defaults.input_cost_per_1m_usd,
            ),
            cached_input_cost_per_1m_usd=_rate(
                "LLM_CACHED_INPUT_COST_PER_1M_USD",
                "LLM_CACHED_INPUT_COST_PER_1M_CNY",
                defaults.cached_input_cost_per_1m_usd,
            ),
            output_cost_per_1m_usd=_rate(
                "LLM_OUTPUT_COST_PER_1M_USD", "LLM_OUTPUT_COST_PER_1M_CNY", defaults.output_cost_per_1m_usd,
            ),
            thinking=os.getenv("LLM_THINKING", defaults.thinking),
        )


@dataclass(slots=True)
class SandboxConfig:
    backend: str = "local"  # "local" | "docker"
    docker_image: str = "python:3.11-slim"
    memory_limit: str = "2g"
    cpu_cores: float = 2.0
    pids_limit: int = 256
    network_disabled: bool = True
    cmd_timeout_seconds: int = 60
    max_output_chars: int = 8000
    pipefail: bool = True


@dataclass(slots=True)
class ContextConfig:
    keep_recent_observations: int = 0
    mask_threshold_chars: int = 3000
    compaction_trigger_tokens: int = 65_000
    repo_map_max_tokens: int = 1500
    auto_compact: bool = False


@dataclass(slots=True)
class HarnessConfig:
    llm: LLMConfig = field(default_factory=LLMConfig)
    sandbox: SandboxConfig = field(default_factory=SandboxConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    max_steps: int = 40
    max_cost_usd: float = 0.50
    daily_max_cost_usd: float | None = None
    monthly_max_cost_usd: float | None = None
    require_command_approval: bool = False
    max_consecutive_duplicates: int = 3
    recover_tool_loops: bool = False
    trajectories_dir: Path = field(default_factory=lambda: Path("trajectories"))

    @classmethod
    def from_env(cls) -> HarnessConfig:
        daily_limit = os.getenv("HARNESS_DAILY_MAX_COST_USD")
        monthly_limit = os.getenv("HARNESS_MONTHLY_MAX_COST_USD")
        return cls(
            llm=LLMConfig.from_env(),
            sandbox=SandboxConfig(
                backend=os.getenv("SANDBOX_BACKEND", "local"),
                docker_image=os.getenv("SANDBOX_DOCKER_IMAGE", "python:3.11-slim"),
                memory_limit=os.getenv("SANDBOX_MEMORY_LIMIT", "2g"),
                cpu_cores=float(os.getenv("SANDBOX_CPU_CORES", "2.0")),
                pids_limit=int(os.getenv("SANDBOX_PIDS_LIMIT", "256")),
                cmd_timeout_seconds=int(os.getenv("SANDBOX_CMD_TIMEOUT", "60")),
            ),
            context=ContextConfig(
                keep_recent_observations=int(os.getenv("HARNESS_KEEP_RECENT_OBSERVATIONS", "0")),
                mask_threshold_chars=int(os.getenv("HARNESS_MASK_THRESHOLD_CHARS", "3000")),
            ),
            max_steps=int(os.getenv("HARNESS_MAX_STEPS", "40")),
            max_cost_usd=float(os.getenv("HARNESS_MAX_COST_USD", "0.50")),
            daily_max_cost_usd=float(daily_limit) if daily_limit else None,
            monthly_max_cost_usd=float(monthly_limit) if monthly_limit else None,
            require_command_approval=os.getenv("HARNESS_REQUIRE_COMMAND_APPROVAL", "").lower() in ("1", "true"),
            trajectories_dir=Path(os.getenv("HARNESS_TRAJECTORIES_DIR", "trajectories")),
        )
