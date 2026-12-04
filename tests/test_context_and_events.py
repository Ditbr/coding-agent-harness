"""Unit tests for EventStream, JSONL trajectory logger, ContextManager, and Eval summary."""

from __future__ import annotations

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from harness.config import ContextConfig, LLMConfig
from harness.context.manager import ContextManager
from harness.eval.models import EvalResult, FailureCategory, Prediction
from harness.eval.runner import summarize_results, write_predictions_jsonl
from harness.events.schema import Event, EventType, Observation, TokenUsage
from harness.events.stream import EventStream, JsonlTrajectoryLogger
from harness.llm.client import LLMResponse, OpenAICompatibleClient


class TestContextAndEvents(unittest.TestCase):
    def test_event_stream_and_jsonl_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "traj.jsonl"
            stream = EventStream()
            stream.subscribe(JsonlTrajectoryLogger(log_path))

            stream.publish(Event(
                run_id="v0.1",
                instance_id="demo__1",
                step=1,
                event_type=EventType.ACTION,
                payload={"tool": "view_file"},
                usage=TokenUsage(prompt_tokens=1000, cached_tokens=800, completion_tokens=50, cost_usd=0.001),
            ))
            records = JsonlTrajectoryLogger.load(log_path)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["event_type"], "action")
            self.assertEqual(records[0]["usage"]["cached_tokens"], 800)

    def test_observation_masking_preserves_recent_and_prefix(self) -> None:
        ctx = ContextManager(config=ContextConfig(keep_recent_observations=2, mask_threshold_chars=50))
        ctx.add_user_message("Fix bug")
        for i in range(4):
            ctx.add_observation(Observation(
                tool="view_file",
                call_id=f"c{i}",
                status="ok",
                content=f"step-{i} " + ("A" * 120),
            ))

        msgs = ctx.build_messages()
        tool_msgs = [m for m in msgs if m["role"] == "tool"]
        self.assertEqual(len(tool_msgs), 4)
        # First 2 bulky observations masked; last 2 kept intact
        self.assertIn("[Observation masked:", tool_msgs[0]["content"])
        self.assertIn("[Observation masked:", tool_msgs[1]["content"])
        self.assertNotIn("[Observation masked:", tool_msgs[2]["content"])
        self.assertNotIn("[Observation masked:", tool_msgs[3]["content"])
        # System prompt stays unchanged at index 0 for Prompt Caching stability
        self.assertEqual(msgs[0]["role"], "system")

    def test_edit_observations_never_masked_and_raw_message_sanitized(self) -> None:
        ctx = ContextManager(config=ContextConfig(keep_recent_observations=1, mask_threshold_chars=20))
        ctx.add_user_message("Fix bug")
        ctx.add_assistant_response(LLMResponse(
            content="",
            raw_message={
                "role": "assistant",
                "content": None,
                "reasoning_content": "thinking step",
                "provider_specific_fields": {"internal": 1},
                "annotations": [],
            },
        ))
        ctx.add_observation(Observation(tool="edit_file", call_id="e1", status="ok", content="Edited " + ("X" * 80)))
        ctx.add_observation(Observation(tool="view_file", call_id="v1", status="ok", content="Viewed " + ("Y" * 80)))
        ctx.add_observation(Observation(tool="view_file", call_id="v2", status="ok", content="Latest " + ("Z" * 80)))

        msgs = ctx.build_messages()
        assistant_msg = next(m for m in msgs if m["role"] == "assistant")
        self.assertEqual(assistant_msg["reasoning_content"], "thinking step")
        self.assertNotIn("provider_specific_fields", assistant_msg)
        self.assertNotIn("annotations", assistant_msg)
        tool_msgs = [m for m in msgs if m["role"] == "tool"]
        # edit_file is old and bulky, yet must remain unmasked; old view_file is masked
        self.assertNotIn("[Observation masked:", tool_msgs[0]["content"])
        self.assertIn("[Observation masked:", tool_msgs[1]["content"])
        self.assertNotIn("[Observation masked:", tool_msgs[2]["content"])

    def test_tool_call_replay_preserves_valid_arguments_and_repairs_invalid_ones(self) -> None:
        valid = ' { "z" : "中文",\n "a" : "\\u0061" } '
        inputs = [valid, {"path": "中文.py"}, '{"path":', "[]", "42", '"text"', "null", None]
        raw_message = {
            "role": "assistant",
            "reasoning_content": "thinking step",
            "tool_calls": [
                {"id": f"call_{index}", "type": "function", "function": {"name": "view_file", "arguments": args}}
                for index, args in enumerate(inputs)
            ],
        }
        original = deepcopy(raw_message)
        client = OpenAICompatibleClient(LLMConfig(), rpm_limit=0)
        response = client._parse_response({"choices": [{"message": raw_message}]}, 0)
        ctx = ContextManager()
        ctx.add_assistant_response(response)

        replay = ctx.build_messages()[-1]
        self.assertEqual(replay["reasoning_content"], "thinking step")
        self.assertEqual(raw_message, original)
        self.assertEqual(len(replay["tool_calls"]), len(inputs))
        for index, call in enumerate(replay["tool_calls"]):
            with self.subTest(index=index):
                raw_call = raw_message["tool_calls"][index]
                self.assertEqual(call["id"], raw_call["id"])
                self.assertIsNot(call, raw_call)
                self.assertIsNot(call["function"], raw_call["function"])
                arguments = call["function"]["arguments"]
                self.assertIsInstance(arguments, str)
                self.assertEqual(json.loads(arguments), response.tool_calls[index].arguments)
        self.assertEqual(replay["tool_calls"][0]["function"]["arguments"].encode(), valid.encode())
        self.assertEqual(replay["tool_calls"][1]["function"]["arguments"], '{"path": "中文.py"}')

    def test_tool_call_replay_serializes_arguments_repaired_by_client(self) -> None:
        expected = {"path": "示例.py", "old_str": "old\n", "new_str": "new\n"}
        complete = json.dumps(expected, ensure_ascii=False)
        raw_message = {
            "role": "assistant",
            "tool_calls": [{
                "id": "call_edit",
                "type": "function",
                "function": {"name": "edit_file", "arguments": complete[:-1]},
            }],
        }
        original = deepcopy(raw_message)
        client = OpenAICompatibleClient(LLMConfig(), rpm_limit=0)
        response = client._parse_response({"choices": [{"message": raw_message}]}, 0)
        ctx = ContextManager()
        ctx.add_assistant_response(response)

        arguments = ctx.build_messages()[-1]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(response.tool_calls[0].arguments, expected)
        self.assertEqual(arguments, complete)
        self.assertEqual(json.loads(arguments), expected)
        self.assertEqual(raw_message, original)
        self.assertEqual(response.raw_message, original)

    def test_tool_call_replay_uses_default_error_without_parsed_arguments(self) -> None:
        ctx = ContextManager()
        ctx.add_assistant_response(LLMResponse(raw_message={
            "tool_calls": [{"id": "call_bad", "type": "function", "function": {"name": "view_file"}}],
        }))

        arguments = ctx.build_messages()[-1]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(json.loads(arguments), {"__parse_error__": "Malformed JSON arguments"})

    def test_eval_predictions_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pred_path = write_predictions_jsonl(
                [Prediction("repo__1", "v0.1", "diff --git a/x.py b/x.py\n")],
                Path(tmp) / "preds.jsonl",
            )
            self.assertTrue(pred_path.exists())

        summary = summarize_results("v0.1", [
            EvalResult("r1", True, steps=8, cost_usd=0.04, prompt_tokens=10000, cached_tokens=7000),
            EvalResult("r2", False, steps=20, cost_usd=0.10, prompt_tokens=10000, cached_tokens=5000,
                       failure_category=FailureCategory.E1_LOC_MISS),
        ])
        self.assertAlmostEqual(summary.pass_at_1, 0.5)
        self.assertAlmostEqual(summary.cache_hit_rate, 0.6)
        self.assertEqual(summary.failure_breakdown["E1_LOC_MISS"], 1)


if __name__ == "__main__":
    unittest.main()
