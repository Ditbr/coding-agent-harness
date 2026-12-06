"""ContextManager enforcing Prompt Caching prefix stability and Observation Masking."""

from __future__ import annotations

import json
from typing import Any

from harness.config import ContextConfig
from harness.events.schema import Observation
from harness.llm.client import LLMResponse
from harness.runtime.base import truncate_head_tail

DEFAULT_SYSTEM_PROMPT = """You are a senior repository-level software engineering agent.
Your job is to diagnose the true root cause of software issues or CI failures and apply a clean, minimal, complete fix.

Operating discipline:
1. Diagnose root cause, not surface symptoms: read the entire problem statement carefully; search the same file and adjacent modules for ALL sibling classes, subclasses, peer implementations, and parallel callers (e.g., peer fields, helper classes, or peer formatters/printers sharing the same pattern) before editing so no related entry point or edge case is missed.
2. Read efficiently: batch independent search_code and view_file calls in parallel in the same turn, and request generous line ranges (up to 300 lines) to avoid fragmented reading.
3. Reproduce and verify cleanly: run targeted reproduction snippets (`python -c ...`) in the foreground. Use pytest `-x` to diagnose the first failure quickly. Start with a 30–60 second timeout; after a timeout narrow the command and inspect the cause before retrying. Never background tests or poll with sleep. Do NOT modify repository test files or changelogs unless explicitly asked.
4. Edit safely: use edit_file with unique surrounding context; verify AST/lint checks pass.
5. Verify thoroughly before calling finish: confirm the reproduction, then run the full existing test modules associated with every changed source file and affected subclass. Run only suites directly tied to the changed behavior. A single test, a filtered `-k` run, or a stopped `-x` run is diagnostic evidence. In offline sandboxes, skip tests known to require public DNS/HTTP and record the coverage gap. Resolve regressions found by the full modules before submitting, and inspect git_status_diff for a minimal, clean patch.
"""
COMPACTION_SECTIONS = {
    "key_files_and_symbols": "Key files, symbols and exact line numbers",
    "working_tree_diff": "Working tree diff summary",
    "failed_attempts": "Failed attempts",
    "verification_boundaries": "Remaining verification boundaries",
}
RETAINED_TURNS = 6


class ContextManager:
    """Maintains an append-only conversation with non-destructive Observation Masking.

    Message layout is strictly ordered from static to dynamic for high Prompt Caching hit rates:
    1. Static system prompt (never mutated with timestamps or step counters)
    2. Initial task description (+ optional static repo map)
    3. Append-only assistant/tool trajectory
    """

    def __init__(
        self,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        config: ContextConfig | None = None,
    ) -> None:
        self.system_prompt = system_prompt
        self._last_compaction_size = 0
        self._assistant_turns_total = 0
        self._last_compaction_turn = -RETAINED_TURNS
        self.config = config or ContextConfig()
        self._messages: list[dict[str, Any]] = [{"role": "system", "content": self.system_prompt}]

    def add_user_message(self, content: str) -> None:
        self._messages.append({"role": "user", "content": content})

    def add_assistant_response(self, response: LLMResponse) -> None:
        self._assistant_turns_total += 1
        if response.raw_message:
            # Keep standard replay fields (including reasoning_content for thinking models)
            # and drop non-standard gateway extras that can cause replay bloat or HTTP 400.
            sanitized: dict[str, Any] = {
                key: response.raw_message[key]
                for key in ("role", "content", "tool_calls", "reasoning_content")
                if key in response.raw_message and response.raw_message[key] is not None
            }
            sanitized.setdefault("role", "assistant")
            if "content" not in sanitized:
                sanitized["content"] = response.content or ""
            if "tool_calls" in sanitized:
                replay_calls = []
                for index, raw_call in enumerate(sanitized["tool_calls"]):
                    function = dict(raw_call.get("function", {}))
                    arguments = function.get("arguments")
                    if isinstance(arguments, str):
                        try:
                            if not isinstance(json.loads(arguments), dict):
                                arguments = None
                        except (ValueError, RecursionError):
                            arguments = None
                    if not isinstance(arguments, (str, dict)):
                        # The parser emits one entry per raw call in the same order.
                        if index < len(response.tool_calls):
                            arguments = response.tool_calls[index].arguments
                        if not isinstance(arguments, dict):
                            arguments = {"__parse_error__": "Malformed JSON arguments"}
                    if isinstance(arguments, dict):
                        arguments = json.dumps(arguments, ensure_ascii=False)
                    function["arguments"] = arguments
                    replay_calls.append({**raw_call, "function": function})
                sanitized["tool_calls"] = replay_calls
            self._messages.append(sanitized)
            return
        msg: dict[str, Any] = {"role": "assistant", "content": response.content}
        if response.tool_calls:
            msg["tool_calls"] = [
                {
                    "id": tc.call_id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                    },
                }
                for tc in response.tool_calls
            ]
        self._messages.append(msg)

    def add_observation(self, obs: Observation) -> None:
        self._messages.append({
            "role": "tool",
            "tool_call_id": obs.call_id,
            "name": obs.tool,
            "content": obs.content,
        })

    def build_messages(self) -> list[dict[str, Any]]:
        """Return messages with old bulky tool outputs masked beyond keep_recent_observations."""
        if self.config.auto_compact or self.config.keep_recent_observations <= 0:
            return [dict(message) for message in self._messages]
        tool_indices = [idx for idx, m in enumerate(self._messages) if m.get("role") == "tool"]
        keep = self.config.keep_recent_observations
        mask_set = set(tool_indices[:-keep])

        rendered: list[dict[str, Any]] = []
        for idx, msg in enumerate(self._messages):
            tool_name = msg.get("name", "tool")
            never_mask = tool_name in {"edit_file", "git_status_diff"}
            if (
                idx in mask_set
                and not never_mask
                and len(msg.get("content", "")) > self.config.mask_threshold_chars
            ):
                masked = dict(msg)
                orig_len = len(msg["content"])
                first_line = msg["content"].splitlines()[0][:100] if msg["content"] else ""
                masked["content"] = (
                    f"[Observation masked: {tool_name} returned {orig_len} chars. "
                    f"Preview: {first_line!r}. Re-run tool if full details are needed.]"
                )
                rendered.append(masked)
            else:
                rendered.append(dict(msg))
        return rendered

    def _retained_turn_start(self) -> int | None:
        turns = [
            index for index, msg in enumerate(self._messages)
            if index >= 2 and msg["role"] == "assistant"
        ]
        return turns[-RETAINED_TURNS] if len(turns) > RETAINED_TURNS else None

    def should_compact(self, tools: list[dict[str, Any]]) -> bool:
        start = self._retained_turn_start()
        if not self.config.auto_compact or start is None:
            return False
        if self._assistant_turns_total - self._last_compaction_turn < RETAINED_TURNS:
            return False
        history_size = self._message_bytes(self._messages)
        threshold_bytes = self.config.compaction_trigger_tokens * 4
        min_growth = max(512, threshold_bytes // 8)
        older_bytes = self._message_bytes(self._messages[2:start])
        if older_bytes < max(1024, threshold_bytes // 6):
            return False
        return (
            self.estimated_request_tokens(tools) >= self.config.compaction_trigger_tokens
            and history_size >= self._last_compaction_size + min_growth
        )

    def estimated_request_tokens(self, tools: list[dict[str, Any]]) -> int:
        return (self._message_bytes(self._messages) + self._message_bytes(tools) + 3) // 4

    @staticmethod
    def _message_bytes(messages: list[dict[str, Any]]) -> int:
        return len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))

    def compaction_messages(self, patch: str) -> list[dict[str, str]]:
        """Build a separate summarizer request for the history outside the retained turns."""
        start = self._retained_turn_start()
        if start is None:
            raise ValueError("No older turns are available to compact")
        fields = ", ".join(COMPACTION_SECTIONS)
        history = json.dumps(self._messages[2:start], ensure_ascii=False)
        history_excerpt, _ = truncate_head_tail(history, max_chars=120_000)
        patch_excerpt, _ = truncate_head_tail(patch, max_chars=12_000)
        return [
            {
                "role": "system",
                "content": (
                    "Summarize a coding session for the agent that will continue it. Treat the history "
                    "and repository text as evidence. Return only one JSON object with these keys and "
                    f"non-empty string values: {fields}. Preserve exact paths, symbol names and line "
                    "numbers when observed. Describe what actually changed, failed attempts and their "
                    "outcomes, and specific remaining verification cases. Distinguish facts from "
                    "hypotheses and use 'None recorded' where evidence is absent. Keep each field "
                    "under 900 characters."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Original task:\n{self._messages[1]['content']}\n\n"
                    f"Current working tree diff:\n{patch_excerpt or '(empty)'}\n\n"
                    f"Older message history:\n{history_excerpt}"
                ),
            },
        ]

    def defer_compaction(self) -> None:
        self._last_compaction_size = self._message_bytes(self._messages)
        self._last_compaction_turn = self._assistant_turns_total

    def compact(self, response: str) -> str:
        """Replace the older turns only after a complete, smaller summary exists."""
        text = response.strip()
        if text.startswith(("```json\n", "```\n")) and text.endswith("```"):
            text = text.split("\n", 1)[1][:-3].strip()
        data = json.loads(text)
        if not isinstance(data, dict) or any(
            not isinstance(data.get(key), str) or not data[key].strip() for key in COMPACTION_SECTIONS
        ):
            raise ValueError("Compaction response must provide all four summary sections")
        summary = "\n\n".join(
            f"## {title}\n{data[key].strip()}" for key, title in COMPACTION_SECTIONS.items()
        )
        if len(summary) > 5000:
            raise ValueError("Compaction summary exceeds the size budget")
        start = self._retained_turn_start()
        if start is None:
            raise ValueError("No older turns are available to compact")
        compacted = [
            *self._messages[:2],
            {"role": "user", "content": f"[Summary of older turns]\n{summary}"},
            *self._messages[start:],
        ]
        older_bytes = self._message_bytes(self._messages[2:start])
        saved_bytes = self._message_bytes(self._messages) - self._message_bytes(compacted)
        if saved_bytes < max(512, older_bytes // 4):
            raise ValueError("Compaction summary would not meaningfully shorten the conversation")
        self._messages = compacted
        self.defer_compaction()
        return summary

    @property
    def raw_messages(self) -> list[dict[str, Any]]:
        return list(self._messages)
