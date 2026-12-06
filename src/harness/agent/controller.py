"""AgentController: ReAct loop with budget ceilings, duplicate-action detection, and EventStream."""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from harness.agent.explorer import READ_TOOLS, Explorer
from harness.agent.explorer import TOOL_NAME as EXPLORER_TOOL
from harness.config import HarnessConfig
from harness.context.manager import DEFAULT_SYSTEM_PROMPT, ContextManager
from harness.events.schema import Action, Event, EventType, Observation, TokenUsage, ToolCallRequest
from harness.events.stream import EventStream
from harness.llm.client import LLMClient
from harness.runtime.base import SandboxRuntime
from harness.tools.registry import ToolRegistry


@dataclass(slots=True)
class AgentRunResult:
    run_id: str
    instance_id: str
    status: str  # "finished" | "max_steps" | "budget_exceeded" | "loop_detected" | "error"
    summary: str
    patch: str
    steps: int
    total_cost_usd: float
    total_prompt_tokens: int
    total_cached_tokens: int
    total_completion_tokens: int
    errors: list[str] = field(default_factory=list)


class AgentController:
    """Orchestrates ContextManager, LLMClient, ToolRegistry, SandboxRuntime, and EventStream."""

    def __init__(
        self,
        llm: LLMClient,
        runtime: SandboxRuntime,
        tools: ToolRegistry,
        event_stream: EventStream | None = None,
        context: ContextManager | None = None,
        config: HarnessConfig | None = None,
        *,
        enable_explorer: bool = False,
        explorer_mode: str | None = None,
    ) -> None:
        self.llm = llm
        self.runtime = runtime
        self.tools = tools
        self.event_stream = event_stream if event_stream is not None else EventStream()
        self.config = config if config is not None else HarnessConfig()
        self.explorer_mode = explorer_mode or ("tool" if enable_explorer else None)
        if self.explorer_mode not in {None, "preflight", "tool"}:
            raise ValueError("Explorer mode must be preflight or tool")
        system_prompt = DEFAULT_SYSTEM_PROMPT
        if self.tools.has("get_repo_map"):
            system_prompt += (
                "\nUse get_repo_map on demand before editing a base class, shared helper, or multi-file issue "
                "to enumerate sibling subclasses, callers, and cross-file references so no related path is missed.\n"
            )
        if self.explorer_mode == "tool":
            system_prompt = system_prompt.replace(
                "Operating discipline:\n",
                "Operating discipline:\n"
                "Before editing shared base classes, helpers, or sibling implementations, call explore_codebase "
                "to audit callers, subclasses, and related tests. Verify its evidence before editing.\n",
            )
        self.context = context if context is not None else ContextManager(system_prompt, config=self.config.context)

    def _compact_context(self, rid: str, instance_id: str, step: int, tools: list[dict[str, Any]]) -> TokenUsage | None:
        before = self.context.estimated_request_tokens(tools)
        usage = None
        try:
            messages = self.context.compaction_messages(self.runtime.git_diff())
            response = self.llm.chat(messages=messages)
            usage = response.usage
            if response.finish_reason == "length" or response.tool_calls:
                raise ValueError("Expected a complete summary without tool calls")
            snapshot = self.context.compact(response.content)
        except (RuntimeError, OSError, ValueError) as exc:
            self.context.defer_compaction()
            self.event_stream.publish(Event(
                rid, instance_id, step, EventType.ERROR,
                {"message": f"Context compaction deferred: {exc}", "phase": "compaction"}, usage=usage,
            ))
        else:
            self.event_stream.publish(Event(
                rid, instance_id, step, EventType.COMPACTION, {
                    "summary": snapshot,
                    "estimated_tokens_before": before,
                    "estimated_tokens_after": self.context.estimated_request_tokens(tools),
                }, usage=usage,
            ))
        return usage

    def _budget_notice(self, remaining_steps: int, had_successful_edit: bool) -> str:
        verifying = self.tools.has("run_test")
        if not 1 <= remaining_steps <= 5 or (not verifying and self.config.max_steps < 10):
            return ""
        message = f"Step budget notice: {remaining_steps} step(s) remaining"
        if verifying:
            try:
                if not self.runtime.git_diff().strip():
                    return (
                        f"\n\n[{message} and the working tree has no patch. Stop exploring. "
                        "Apply the smallest fix supported by your findings, then run a focused test.]"
                    )
            except (RuntimeError, OSError):
                pass
        elif not had_successful_edit:
            return (
                f"\n\n[{message} and no file edit has been applied yet. "
                "Stop exploring, apply your fix with edit_file, and run verification now.]"
            )
        return f"\n\n[{message}. Finish verifying your patch and call finish before reaching the step limit.]"

    def run(
        self,
        task_prompt: str,
        instance_id: str = "local",
        run_id: str | None = None,
        repo_map: str = "",
    ) -> AgentRunResult:
        rid = run_id or f"run_{uuid.uuid4().hex[:8]}"
        initial_user = task_prompt
        if repo_map:
            initial_user = f"{task_prompt}\n\n## Repository Map\n```text\n{repo_map}\n```"
        self.event_stream.publish(Event(
            run_id=rid,
            instance_id=instance_id,
            step=0,
            event_type=EventType.TASK_STARTED,
            payload={"task_preview": task_prompt[:300]},
        ))

        total_cost = 0.0
        total_prompt = 0
        total_cached = 0
        total_completion = 0
        recent_signatures: list[str] = []
        status = "max_steps"
        summary = "Reached max_steps without calling finish."
        steps_taken = 0
        had_successful_edit = False
        recovered_signatures: dict[str, int] = {}
        consecutive_empty_stops = 0
        consecutive_length_truncations = 0
        tools = self.tools
        explorer_step = 0
        explorer_call_id = "explorer-preflight"
        if self.explorer_mode:
            def record_exploration(
                event_type: EventType, child_step: int, payload: dict[str, Any], usage: TokenUsage | None,
            ) -> None:
                nonlocal total_cost, total_prompt, total_cached, total_completion
                if usage is not None:
                    total_cost += usage.cost_usd
                    total_prompt += usage.prompt_tokens
                    total_cached += usage.cached_tokens
                    total_completion += usage.completion_tokens
                self.event_stream.publish(Event(
                    rid, instance_id, explorer_step, event_type,
                    {**payload, "parent_call_id": explorer_call_id, "explorer_step": child_step,
                     "mode": self.explorer_mode}, usage=usage,
                ))

            explorer = Explorer(
                self.llm, self.runtime, record_exploration,
                lambda: self.config.max_cost_usd - total_cost,
                self.config.context.repo_map_max_tokens, repo_map_query=task_prompt,
            )
            if self.explorer_mode == "tool":
                tools = tools.with_tool(explorer.tool_spec())
            else:
                report = explorer.explore(task_prompt[:8000])
                if report.status == "ok":
                    initial_user += (
                        "\n\nRead-only preflight evidence. Verify these findings against the repository "
                        "before editing.\n" + report.content
                    )
        self.context.add_user_message(initial_user)
        tool_schemas = tools.schemas()

        def publish_action(call: ToolCallRequest, step: int, thought: str) -> None:
            action = Action(tool=call.name, args=call.arguments, call_id=call.call_id, thought=thought)
            self.event_stream.publish(Event(
                run_id=rid, instance_id=instance_id, step=step,
                event_type=EventType.ACTION, payload=action.to_dict(),
            ))

        for step in range(1, self.config.max_steps + 1):
            if total_cost >= self.config.max_cost_usd:
                status = "budget_exceeded"
                summary = f"Stopped: cost ${total_cost:.4f} reached ceiling ${self.config.max_cost_usd:.4f}."
                break
            steps_taken = step
            if self.context.should_compact(tool_schemas):
                if usage := self._compact_context(rid, instance_id, step, tool_schemas):
                    total_cost += usage.cost_usd
                    total_prompt += usage.prompt_tokens
                    total_cached += usage.cached_tokens
                    total_completion += usage.completion_tokens
                if total_cost >= self.config.max_cost_usd:
                    status = "budget_exceeded"
                    summary = f"Stopped: cost ${total_cost:.4f} reached ceiling ${self.config.max_cost_usd:.4f}."
                    break
            response = self.llm.chat(messages=self.context.build_messages(), tools=tool_schemas)
            total_cost += response.usage.cost_usd
            total_prompt += response.usage.prompt_tokens
            total_cached += response.usage.cached_tokens
            total_completion += response.usage.completion_tokens

            self.context.add_assistant_response(response)
            self.event_stream.publish(Event(
                run_id=rid,
                instance_id=instance_id,
                step=step,
                event_type=EventType.LLM_RESPONSE,
                payload={
                    "content": response.content,
                    "tool_calls": [tc.to_dict() for tc in response.tool_calls],
                    "finish_reason": response.finish_reason,
                },
                usage=response.usage,
            ))

            if total_cost >= self.config.max_cost_usd:
                status = "budget_exceeded"
                summary = f"Stopped: cost ${total_cost:.4f} reached ceiling ${self.config.max_cost_usd:.4f}."
                break

            if not response.tool_calls and response.finish_reason == "length":
                consecutive_empty_stops = 0
                consecutive_length_truncations += 1
                if consecutive_length_truncations >= 3:
                    status = "loop_detected"
                    summary = "Loop guardrail triggered: 3 consecutive output truncations without tool calls."
                    self.event_stream.publish(Event(
                        rid, instance_id, step, EventType.ERROR,
                        {"message": summary},
                    ))
                    break
                nudge = (
                    "Your previous response hit the output token limit before emitting a tool call. "
                    "Keep your reasoning concise and emit your next tool call immediately."
                    + self._budget_notice(self.config.max_steps - step, had_successful_edit)
                )
                self.context.add_user_message(nudge)
                self.event_stream.publish(Event(
                    rid, instance_id, step, EventType.ERROR,
                    {"message": "Truncated response (finish_reason=length) without tool calls; nudged to continue."},
                ))
                continue

            consecutive_length_truncations = 0
            if not response.tool_calls:
                if not response.content.strip() and consecutive_empty_stops < 3 and step < self.config.max_steps:
                    consecutive_empty_stops += 1
                    nudge = (
                        "Your previous response had no text and no tool calls. Continue working on the task by "
                        "calling a tool (or call finish explicitly once your fix is verified)."
                        + self._budget_notice(self.config.max_steps - step, had_successful_edit)
                    )
                    self.context.add_user_message(nudge)
                    self.event_stream.publish(Event(
                        rid, instance_id, step, EventType.ERROR,
                        {"message": "Empty response without tool calls; nudged to continue."},
                    ))
                    continue
                summary = response.content.strip() or "Completed without further tool calls."
                if self.tools.has("run_test"):
                    finish_check = self.tools.execute("finish", {"summary": summary})
                    if not finish_check.metadata.get("finished"):
                        finish_check.content += self._budget_notice(
                            self.config.max_steps - step, had_successful_edit,
                        )
                        self.context.add_user_message(finish_check.content)
                        self.event_stream.publish(Event(
                            rid, instance_id, step, EventType.ERROR, finish_check.to_dict(),
                        ))
                        continue
                status = "finished"
                break

            consecutive_empty_stops = 0
            finished_flag = False
            loop_flag = False
            remaining_steps = self.config.max_steps - step
            num_calls = len(response.tool_calls)
            signatures = [
                f"{call.name}:{json.dumps(call.arguments, sort_keys=True, ensure_ascii=False)}"
                for call in response.tool_calls
            ]
            parallel_observations = []
            if num_calls > 1 and all(
                call.name in READ_TOOLS and tools.has(call.name) and "__parse_error__" not in call.arguments
                for call in response.tool_calls
            ):
                history = [*recent_signatures, *signatures]
                k = self.config.max_consecutive_duplicates
                hits_guard = any(
                    len(set(history[end - k:end])) == 1
                    for end in range(max(k, len(recent_signatures) + 1), len(history) + 1)
                )
                if not hits_guard:
                    for call in response.tool_calls:
                        publish_action(call, step, response.content)
                    with ThreadPoolExecutor(max_workers=min(num_calls, 8)) as pool:
                        parallel_observations = list(pool.map(
                            lambda call: tools.execute(call.name, call.arguments, call_id=call.call_id),
                            response.tool_calls,
                        ))
            for tc_idx, tc in enumerate(response.tool_calls):
                explorer_step, explorer_call_id = step, tc.call_id
                if not parallel_observations:
                    publish_action(tc, step, response.content)

                sig = signatures[tc_idx]
                recent_signatures.append(sig)
                k = self.config.max_consecutive_duplicates
                if len(recent_signatures) >= k and len(set(recent_signatures[-k:])) == 1:
                    message = f"Loop guardrail triggered: identical tool call repeated {k} times."
                    recover = self.config.recover_tool_loops and recovered_signatures.get(sig, step) == step
                    if recover:
                        recovered_signatures[sig] = step
                        message += (
                            " This call was skipped. Inspect the previous observation and working tree, "
                            "then use a narrower search, new edit, different test, or a saved checkpoint."
                        )
                    obs = Observation(tc.name, "error", message, call_id=tc.call_id)
                    self.context.add_observation(obs)
                    self.event_stream.publish(Event(
                        run_id=rid,
                        instance_id=instance_id,
                        step=step,
                        event_type=EventType.ERROR,
                        payload=obs.to_dict(),
                    ))
                    if recover:
                        continue
                    status = "loop_detected"
                    summary = obs.content
                    loop_flag = True
                    break

                if "__parse_error__" in tc.arguments:
                    obs = Observation(
                        tool=tc.name,
                        status="error",
                        content=(
                            f"Tool call rejected ({tc.arguments['__parse_error__']}). "
                            "Re-emit this tool call with valid JSON arguments (keep edits concise if truncated)."
                        ),
                        call_id=tc.call_id,
                    )
                elif parallel_observations:
                    obs = parallel_observations[tc_idx]
                else:
                    obs = tools.execute(tc.name, tc.arguments, call_id=tc.call_id)
                if tc.name == "edit_file" and obs.status == "ok":
                    had_successful_edit = True
                if not obs.metadata.get("finished") and tc_idx == num_calls - 1:
                    obs.content += self._budget_notice(remaining_steps, had_successful_edit)
                self.context.add_observation(obs)
                self.event_stream.publish(Event(
                    run_id=rid,
                    instance_id=instance_id,
                    step=step,
                    event_type=EventType.OBSERVATION,
                    payload=obs.to_dict(),
                ))

                if tc.name == EXPLORER_TOOL and total_cost >= self.config.max_cost_usd:
                    status = "budget_exceeded"
                    summary = f"Stopped: cost ${total_cost:.4f} reached ceiling ${self.config.max_cost_usd:.4f}."
                    break

                if obs.metadata.get("finished"):
                    status = "finished"
                    summary = str(obs.metadata.get("summary", ""))
                    finished_flag = True
                    break

            if finished_flag or loop_flag or status == "budget_exceeded":
                break

        patch = self.runtime.git_diff()
        self.event_stream.publish(Event(
            run_id=rid,
            instance_id=instance_id,
            step=steps_taken,
            event_type=EventType.TASK_FINISHED,
            payload={"status": status, "summary": summary, "patch_chars": len(patch)},
        ))
        return AgentRunResult(
            run_id=rid,
            instance_id=instance_id,
            status=status,
            summary=summary,
            patch=patch,
            steps=steps_taken,
            total_cost_usd=round(total_cost, 6),
            total_prompt_tokens=total_prompt,
            total_cached_tokens=total_cached,
            total_completion_tokens=total_completion,
        )
