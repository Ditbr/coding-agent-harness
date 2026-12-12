"""OpenAI-compatible LLM gateway client with retry, caching metrics, and cost tracking."""

from __future__ import annotations

import http.client
import json
import os
import random
import socket
import threading
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

from harness.config import LLMConfig, redact_api_keys
from harness.events.schema import TokenUsage, ToolCallRequest

_BUDGET_EXHAUSTED_MARKERS = (
    "budget has been exceeded", "exceededbudget", "insufficient_quota", "quota exceeded", "max budget",
)


def is_loopback_url(url: str) -> bool:
    parts = urlsplit(url)
    return (parts.scheme in ("http", "https") and parts.username is None
            and parts.hostname in ("127.0.0.1", "localhost", "::1"))


class RequestBudget(Protocol):
    def reserve(self, estimated_usd: float) -> str: ...
    def settle(self, request_id: str, actual_usd: float) -> None: ...
    def release(self, request_id: str) -> None: ...


def estimate_request_cost(
    config: LLMConfig, body: bytes, message_count: int, tool_count: int, max_tokens: int,
) -> float:
    # Allow a token per serialized byte plus space for provider chat/tool framing.
    prompt_tokens = len(body) + 64 * (1 + message_count + tool_count)
    input_rate = max(config.input_cost_per_1m_usd, config.cached_input_cost_per_1m_usd)
    return (prompt_tokens * input_rate + max_tokens * config.output_cost_per_1m_usd) / 1_000_000


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str,
    ) -> None:
        return None


@dataclass(slots=True)
class LLMResponse:
    content: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    usage: TokenUsage = field(default_factory=TokenUsage)
    finish_reason: str = "stop"
    raw_message: dict[str, Any] = field(default_factory=dict)


class LLMClient(ABC):
    @abstractmethod
    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        """Send chat messages + optional tool schemas and return parsed LLMResponse."""

    def chat_report(self, messages: list[dict[str, Any]]) -> LLMResponse:
        """Format a report using existing evidence."""
        return self.chat(messages)

    def bind_key(self) -> AbstractContextManager[LLMClient]:
        """Open a task scope for clients with no key selection."""
        return nullcontext(self)


@dataclass(slots=True)
class _KeySlot:
    api_key: str = field(repr=False)
    rpm_limit: int
    max_parallel: int | None = None
    request_timestamps: deque[float] = field(default_factory=deque)
    cooldown_until: float = 0.0
    in_flight: int = 0
    active_tasks: int = 0
    total_assigned: int = 0
    disabled_reason: str | None = None

    def prune_requests(self, now: float) -> None:
        window = 60.0
        while self.request_timestamps and now - self.request_timestamps[0] >= window:
            self.request_timestamps.popleft()

    def wait_seconds(self, now: float) -> float:
        if self.max_parallel is not None and self.in_flight >= self.max_parallel:
            return float("inf")
        self.prune_requests(now)
        return max(0.0, self.cooldown_until - now, self.rpm_wait(now))

    def rpm_wait(self, now: float) -> float:
        if not self.rpm_limit:
            return 0.0
        window = 60.0
        if len(self.request_timestamps) >= self.rpm_limit:
            return self.request_timestamps[-self.rpm_limit] + window - now
        if self.request_timestamps:
            return max(0.0, self.request_timestamps[-1] + window / self.rpm_limit - now)
        return 0.0


class _PinnedLLMClient(LLMClient):
    def __init__(self, client: OpenAICompatibleClient, key_index: int) -> None:
        self._client = client
        self.config = client.config
        self._key_index = key_index
        self._active = True

    @property
    def key_index(self) -> int:
        return self._key_index

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        return self._client._chat(messages, tools, self.config.thinking, self.config.max_tokens, self)

    def chat_report(self, messages: list[dict[str, Any]]) -> LLMResponse:
        return self._client._chat_report(messages, self)


class OpenAICompatibleClient(LLMClient):
    """Zero-dependency client targeting OpenAI, DeepSeek, Qwen, or a custom LLM Gateway."""

    def __init__(
        self, config: LLMConfig, rpm_limit: int | None = None, *, budget: RequestBudget | None = None,
    ) -> None:
        self.config = config
        if rpm_limit is None:
            rpm_limit = int(os.getenv("LLM_RPM_LIMIT", "0") or "0")
        initial_rpm = max(0, rpm_limit)
        self._api_keys = config.resolved_api_keys()
        self._budget = budget
        self._key_states = [_KeySlot(key, initial_rpm) for key in self._api_keys or ("",)]
        self._rate_condition = threading.Condition()

    def _healthy_indices(self) -> list[int]:
        indices = [index for index, slot in enumerate(self._key_states) if slot.disabled_reason is None]
        if not indices:
            details = "; ".join(
                f"slot {index + 1}: {slot.disabled_reason}" for index, slot in enumerate(self._key_states)
            )
            raise RuntimeError(redact_api_keys(f"All LLM API keys are disabled ({details})", self._api_keys))
        return indices

    def _assign_task(self) -> int:
        index = min(self._healthy_indices(), key=lambda i: (
            self._key_states[i].active_tasks, self._key_states[i].in_flight, self._key_states[i].total_assigned,
        ))
        slot = self._key_states[index]
        slot.active_tasks += 1
        slot.total_assigned += 1
        return index

    @contextmanager
    def bind_key(self) -> Iterator[_PinnedLLMClient]:
        """Keep a task on one key until its context exits or that key is disabled."""
        with self._rate_condition:
            pinned = _PinnedLLMClient(self, self._assign_task())
        try:
            yield pinned
        finally:
            with self._rate_condition:
                self._key_states[pinned.key_index].active_tasks -= 1
                pinned._active = False
                self._rate_condition.notify_all()

    def _pinned_index(self, pinned: _PinnedLLMClient) -> int:
        if not pinned._active:
            raise RuntimeError("The LLM key binding has already exited")
        current = self._key_states[pinned.key_index]
        if current.disabled_reason is not None:
            pinned._key_index = self._assign_task()
            current.active_tasks -= 1
        return pinned.key_index

    def _wait_for_rate_slot(self, pinned: _PinnedLLMClient | None) -> _KeySlot:
        """Select a key and reserve its RPM and concurrency capacity atomically."""
        with self._rate_condition:
            while True:
                now = time.monotonic()
                indices = [self._pinned_index(pinned)] if pinned is not None else self._healthy_indices()
                candidates = ((index, self._key_states[index]) for index in indices)
                wait_seconds, _, _, index = min(
                    (slot.wait_seconds(now), slot.in_flight, slot.total_assigned, index)
                    for index, slot in candidates
                )
                if wait_seconds == 0:
                    slot = self._key_states[index]
                    slot.request_timestamps.append(now)
                    slot.in_flight += 1
                    if pinned is None:
                        slot.total_assigned += 1
                    return slot
                self._rate_condition.wait(None if wait_seconds == float("inf") else wait_seconds)

    def _note_response_rate_limit(self, slot: _KeySlot, headers: Any) -> None:
        """Learn limits from this key's response headers."""
        if not headers:
            return
        with self._rate_condition:
            parallel = str(headers.get("x-ratelimit-api_key-limit-max_parallel_requests", "")).strip()
            if parallel.isascii() and parallel.isdigit() and int(parallel) > 0:
                slot.max_parallel = int(parallel)
            if slot.rpm_limit == 0:
                for key in (
                    "x-ratelimit-api_key-limit-requests",
                    "x-litellm-key-rpm-limit",
                    "x-ratelimit-limit-requests",
                ):
                    raw = str(headers.get(key, "")).strip()
                    if raw.isascii() and raw.isdigit() and int(raw) > 0:
                        slot.rpm_limit = max(1, int(raw) * 9 // 10)
                        break

    @staticmethod
    def _parse_retry_after(exc: urllib.error.HTTPError) -> float | None:
        if not exc.headers:
            return None
        raw = exc.headers.get("Retry-After")
        if not raw:
            return None
        try:
            return max(1.0, min(float(raw.strip()), 90.0))
        except ValueError:
            return None

    def _estimate_cost(self, prompt_tokens: int, cached_tokens: int, completion_tokens: int) -> float:
        uncached_prompt = max(0, prompt_tokens - cached_tokens)
        cost = (
            (uncached_prompt / 1_000_000) * self.config.input_cost_per_1m_usd
            + (cached_tokens / 1_000_000) * self.config.cached_input_cost_per_1m_usd
            + (completion_tokens / 1_000_000) * self.config.output_cost_per_1m_usd
        )
        return cost

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        return self._chat(messages, tools, self.config.thinking, self.config.max_tokens)

    def chat_report(self, messages: list[dict[str, Any]]) -> LLMResponse:
        return self._chat_report(messages)

    def _chat_report(
        self, messages: list[dict[str, Any]], pinned: _PinnedLLMClient | None = None,
    ) -> LLMResponse:
        # The gateway rejects disabled thinking for GLM-5.3-Flash.
        thinking = "disabled" if self.config.thinking and self.config.model != "glm-5.3-flash" else ""
        return self._chat(messages, None, thinking, min(self.config.max_tokens, 4096), pinned)

    def _http_error_detail(self, exc: urllib.error.HTTPError, response_body: str) -> str:
        reason = redact_api_keys(str(exc.reason), self._api_keys)
        summary = " ".join(redact_api_keys(response_body, self._api_keys).split())[:400]
        detail = f"{reason}: {summary}" if summary else reason
        return f"LLM gateway returned HTTP {exc.code}: {detail}"

    def _chat(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
        thinking: str, max_tokens: int, pinned: _PinnedLLMClient | None = None,
    ) -> LLMResponse:
        loopback = is_loopback_url(self.config.base_url)
        if not self._api_keys and not loopback:
            raise ValueError("LLM_API_KEY is required for a non-loopback LLM endpoint")
        parts = urlsplit(self.config.base_url)
        url = parts._replace(path=parts.path.rstrip("/") + "/chat/completions").geturl()
        budget = self._budget
        send = (urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect()).open
                if loopback or budget is not None else urllib.request.urlopen)
        if thinking == "enabled":
            max_tokens = max(max_tokens, 16384)
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if parts.hostname == "api.openai.com" and self.config.model.startswith("gpt-5.4-mini"):
            payload["max_completion_tokens"] = max_tokens
            if thinking:
                payload["reasoning_effort"] = "low" if thinking == "enabled" else "none"
        else:
            payload["temperature"] = self.config.temperature
            payload["max_tokens"] = max_tokens
            if thinking:
                payload["thinking"] = {"type": thinking}

        body = json.dumps(payload).encode("utf-8")
        estimate = estimate_request_cost(self.config, body, len(messages), len(tools or ()), max_tokens)
        max_attempts = max(self.config.max_retries, 1)
        rate_limit_max_attempts = max(max_attempts, len(self._key_states), 6)
        attempt = 0
        while True:
            slot = self._wait_for_rate_slot(pinned)
            is_rate_limit = False
            request_id = ""
            try:
                attempt += 1
                start_ts = time.monotonic()
                headers = {"Content-Type": "application/json"}
                if slot.api_key:
                    headers["Authorization"] = f"Bearer {slot.api_key}"
                req = urllib.request.Request(url, data=body, headers=headers, method="POST")
                if budget is not None:
                    request_id = budget.reserve(estimate)
                with send(req, timeout=self.config.timeout_seconds) as resp:
                    self._note_response_rate_limit(slot, getattr(resp, "headers", None))
                    data = json.loads(resp.read().decode("utf-8"))
                latency_ms = int((time.monotonic() - start_ts) * 1000)
                result = self._parse_response(data, latency_ms)
                usage = data.get("usage")
                if budget is not None and (estimate == 0 or (
                    isinstance(usage, dict) and {"prompt_tokens", "completion_tokens"} <= usage.keys()
                )):
                    budget.settle(request_id, result.usage.cost_usd)
                return result
            except urllib.error.HTTPError as exc:
                if budget is not None and request_id and 300 <= exc.code < 500 and exc.code != 408:
                    budget.release(request_id)
                self._note_response_rate_limit(slot, exc.headers)
                response_body = ""
                try:
                    if 400 <= exc.code < 500:
                        response_body = (exc.read() or b"").decode("utf-8", errors="replace")
                except Exception:  # noqa: BLE001 - A diagnostic read must preserve the HTTP failure.
                    response_body = ""
                finally:
                    exc.close()
                detail = self._http_error_detail(exc, response_body)
                normalized_body = response_body.casefold()
                if exc.code in {401, 403} or (
                    exc.code in {400, 429} and any(marker in normalized_body for marker in _BUDGET_EXHAUSTED_MARKERS)
                ):
                    with self._rate_condition:
                        if slot.disabled_reason is None:
                            slot.disabled_reason = detail
                    attempt -= 1
                    continue
                if exc.code not in {408, 429} and exc.code < 500:
                    raise RuntimeError(detail) from None
                if exc.code == 429:
                    is_rate_limit = True
                    retry_after = self._parse_retry_after(exc)
                    backoff = retry_after if retry_after is not None else min(5.0 * (2 ** (attempt - 1)), 45.0)
                    retry_delay = backoff + random.uniform(0.2, 1.5)
                    with self._rate_condition:
                        slot.cooldown_until = max(slot.cooldown_until, time.monotonic() + retry_delay)
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException) as exc:
                reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
                if budget is not None and request_id and isinstance(reason, (socket.gaierror, ConnectionRefusedError)):
                    budget.release(request_id)
                detail = redact_api_keys(str(exc), self._api_keys)
            except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
                detail = redact_api_keys(str(exc), self._api_keys)
                raise RuntimeError(f"Invalid LLM gateway request or response: {detail}") from None
            finally:
                with self._rate_condition:
                    slot.in_flight -= 1
                    self._rate_condition.notify_all()

            allowed = rate_limit_max_attempts if is_rate_limit else max_attempts
            if attempt >= allowed:
                raise RuntimeError(f"LLM request failed after {attempt} attempts: {detail}") from None
            if not is_rate_limit:
                time.sleep(min(2**attempt, 8))

    def _parse_response(self, data: dict[str, Any], latency_ms: int) -> LLMResponse:
        choice = data["choices"][0]
        msg = choice["message"]
        tool_calls: list[ToolCallRequest] = []
        for raw_tc in msg.get("tool_calls") or []:
            fn = raw_tc.get("function", {})
            raw_args = fn.get("arguments", "{}")
            if isinstance(raw_args, str):
                try:
                    parsed = json.loads(raw_args)
                    args = parsed if isinstance(parsed, dict) else {"__parse_error__": "Tool arguments must be a JSON object."}
                except json.JSONDecodeError as exc:
                    args = {"__parse_error__": f"Malformed JSON arguments: {exc.msg} at pos {exc.pos}."}
                    stripped = raw_args.rstrip()
                    if (
                        stripped.lstrip().startswith("{")
                        and not stripped.endswith("}")
                        and exc.pos >= len(stripped)
                    ):
                        try:
                            repaired = json.loads(stripped + "}")
                        except json.JSONDecodeError:
                            pass
                        else:
                            if isinstance(repaired, dict):
                                args = repaired
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                args = {"__parse_error__": "Tool arguments must be a JSON object."}
            tool_calls.append(ToolCallRequest(
                call_id=raw_tc.get("id", ""),
                name=fn.get("name", ""),
                arguments=args,
            ))

        raw_usage = data.get("usage") or {}
        prompt_tokens = int(raw_usage.get("prompt_tokens", 0))
        completion_tokens = int(raw_usage.get("completion_tokens", 0))
        prompt_details = raw_usage.get("prompt_tokens_details") or {}
        cached_tokens = raw_usage.get("prompt_cache_hit_tokens")
        if cached_tokens is None:
            cached_tokens = prompt_details.get("cached_tokens")
        cached_tokens = min(prompt_tokens, max(0, int(cached_tokens or 0)))
        usage = TokenUsage(
            prompt_tokens=prompt_tokens,
            cached_tokens=cached_tokens,
            completion_tokens=completion_tokens,
            cost_usd=self._estimate_cost(prompt_tokens, cached_tokens, completion_tokens),
            latency_ms=latency_ms,
        )
        return LLMResponse(
            content=msg.get("content") or "",
            tool_calls=tool_calls,
            usage=usage,
            finish_reason=choice.get("finish_reason") or "stop",
            raw_message=msg,
        )


class MockLLMClient(LLMClient):
    """Deterministic scripted LLM client for offline end-to-end tests."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> LLMResponse:
        self.calls.append({"messages": list(messages), "tools": tools})
        if not self._responses:
            return LLMResponse(content="No scripted responses remaining.", finish_reason="stop")
        return self._responses.pop(0)
