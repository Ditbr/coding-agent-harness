"""Day 5 Explorer isolation, evidence validation, and accounting regressions."""

import json

import pytest

from harness.agent.controller import AgentController
from harness.agent.explorer import Explorer
from harness.config import HarnessConfig
from harness.events.schema import EventType, TokenUsage, ToolCallRequest
from harness.events.stream import EventStream
from harness.llm.client import LLMClient, LLMResponse
from harness.repomap.mapper import RepoMapper
from harness.runtime.local import LocalWorkspaceRuntime
from harness.tools.aci import build_default_tool_registry

REPORT = {
    "root_cause_candidates": [
        {"summary": "The sibling uses its own implementation.",
         "evidence": [{"path": "shared.py", "line": 1}]},
    ],
    "related_symbols": [{"symbol": "Sibling", "path": "shared.py", "line": 1}],
    "open_questions": [],
}


class RecordingModel(LLMClient):
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def chat(self, messages, tools=None):
        self.requests.append((messages, tools))
        return next(self.responses)


def test_explorer_is_read_only_and_only_returns_report_to_parent(tmp_path):
    source = tmp_path / "shared.py"
    source.write_text("class Sibling: pass  # raw explorer-only source\n")
    model = RecordingModel([
        LLMResponse(
            tool_calls=[ToolCallRequest("parent", "explore_codebase", {"question": "Trace Sibling"})],
            usage=TokenUsage(10, 2, 3, .002),
        ),
        LLMResponse(tool_calls=[
            ToolCallRequest("read", "view_file", {"path": "shared.py"}),
            ToolCallRequest("edit", "edit_file", {
                "path": "shared.py", "old_str": "pass", "new_str": "raise Exception()",
            }),
            ToolCallRequest("command", "run_command", {"command": "touch unexpected"}),
        ], usage=TokenUsage(20, 4, 5, .003)),
        LLMResponse(content="invalid report", usage=TokenUsage(30, 6, 7, .004)),
        LLMResponse(content=json.dumps(REPORT), usage=TokenUsage(40, 8, 9, .005)),
        LLMResponse(tool_calls=[ToolCallRequest("done", "finish", {"summary": "done"})]),
    ])
    stream = EventStream()
    with LocalWorkspaceRuntime(tmp_path) as runtime:
        agent = AgentController(
            model, runtime, build_default_tool_registry(runtime), stream, enable_explorer=True,
        )
        result = agent.run("Parent task, do not copy into child")

    assert result.status == "finished"
    assert (result.total_prompt_tokens, result.total_cached_tokens, result.total_completion_tokens) == (100, 20, 24)
    assert result.total_cost_usd == .014
    assert "raise Exception" not in source.read_text()
    assert not (tmp_path / "unexpected").exists()
    child_messages, child_schemas = model.requests[1]
    assert {schema["function"]["name"] for schema in child_schemas} == {
        "search_code", "view_file", "get_repo_map",
    }
    assert "Parent task" not in json.dumps(child_messages)
    assert "raw explorer-only source" in json.dumps(model.requests[2][0])
    report_messages, report_tools = model.requests[3]
    assert report_tools is None
    assert [message["role"] for message in report_messages] == ["system", "user"]
    assert "raw explorer-only source" in report_messages[1]["content"]
    parent_messages = model.requests[4][0]
    assert "raw explorer-only source" not in json.dumps(parent_messages)
    assert json.loads(next(message["content"] for message in parent_messages if message["role"] == "tool")) == REPORT

    child_events = [event for event in stream.events if event.event_type.value.startswith("explorer_")]
    assert all(event.step == 1 and event.payload["parent_call_id"] == "parent" for event in child_events)
    observations = [event.payload for event in child_events if event.event_type == EventType.EXPLORER_OBSERVATION]
    assert [obs["status"] for obs in observations] == ["ok", "error", "error"]
    assert child_events[-1].payload["total_prompt_tokens"] == 90
    assert sum(event.usage.cost_usd for event in child_events if event.usage) == .012


def test_cost_ceiling_stops_parent_and_child_before_next_call(tmp_path):
    model = RecordingModel([
        LLMResponse(
            tool_calls=[
                ToolCallRequest("explore", "explore_codebase", {"question": "Trace"}),
                ToolCallRequest("finish", "finish", {"summary": "should not execute"}),
            ],
            usage=TokenUsage(cost_usd=.004),
        ),
        LLMResponse(tool_calls=[ToolCallRequest("read", "view_file", {"path": "code.py"})],
                    usage=TokenUsage(cost_usd=.006)),
    ])
    stream = EventStream()
    with LocalWorkspaceRuntime(tmp_path) as runtime:
        agent = AgentController(
            model, runtime, build_default_tool_registry(runtime), stream, enable_explorer=True,
            config=HarnessConfig(max_cost_usd=.01),
        )
        result = agent.run("task")
    assert result.status == "budget_exceeded"
    assert result.total_cost_usd == .01
    assert len(model.requests) == 2
    assert not any(event.event_type == EventType.EXPLORER_ACTION for event in stream.events)


def test_explorer_caps_turns_and_reads(tmp_path):
    model = RecordingModel([
        LLMResponse(tool_calls=[ToolCallRequest("explore", "explore_codebase", {"question": "Trace"})]),
        LLMResponse(tool_calls=[
            ToolCallRequest(str(i), "search_code", {"query": "missing"}) for i in range(9)
        ]),
        *[LLMResponse(content="invalid") for _ in range(7)],
        LLMResponse(tool_calls=[ToolCallRequest("done", "finish", {"summary": "done"})]),
    ])
    stream = EventStream()
    with LocalWorkspaceRuntime(tmp_path) as runtime:
        agent = AgentController(
            model, runtime, build_default_tool_registry(runtime), stream, enable_explorer=True,
        )
        result = agent.run("task")
    assert result.status == "finished"
    completion = next(event for event in stream.events if event.event_type == EventType.EXPLORER_FINISHED)
    assert completion.payload["explorer_step"] == 8
    assert completion.payload["read_calls"] == 8
    assert completion.payload["status"] == "error"
    assert all(tools is None for _, tools in model.requests[2:9])


def test_preflight_seeds_repo_map_and_returns_report_before_first_parent_turn(monkeypatch, tmp_path):
    seen = []

    def ranked_map(_mapper, query, focus_files, max_tokens):
        seen.append(query)
        return "shared.py:\n1: class Sibling"

    monkeypatch.setattr(RepoMapper, "build_ranked_map", ranked_map)
    model = RecordingModel([
        LLMResponse(tool_calls=[ToolCallRequest("map", "get_repo_map", {"query": "Sibling"})]),
        LLMResponse(content=json.dumps(REPORT), usage=TokenUsage(prompt_tokens=42)),
        LLMResponse(tool_calls=[ToolCallRequest("done", "finish", {"summary": "done"})]),
    ])
    stream = EventStream()
    with LocalWorkspaceRuntime(tmp_path) as runtime:
        agent = AgentController(
            model, runtime, build_default_tool_registry(runtime), stream, explorer_mode="preflight",
        )
        result = agent.run("Trace the shared behavior")

    assert seen == ["Trace the shared behavior\nSibling"]
    assert result.steps == 1 and result.total_prompt_tokens == 42
    parent, schema = model.requests[2]
    assert "Read-only preflight evidence" in parent[1]["content"] and "shared.py" in parent[1]["content"]
    assert all(tool["function"]["name"] != "explore_codebase" for tool in schema)
    starts = [event for event in stream.events if event.event_type == EventType.EXPLORER_STARTED]
    assert len(starts) == 1 and starts[0].step == 0 and starts[0].payload["mode"] == "preflight"


@pytest.mark.parametrize(("rejected", "reason"), [
    ({**REPORT, "open_questions": ["x" * 6000]}, "Report exceeds 6000 characters"),
    (
        {**REPORT, "related_symbols": [{"symbol": "Sibling", "path": "shared.py"}]},
        "Each related symbol requires a name, repository path and line number",
    ),
])
def test_report_retry_explains_rejection_and_accepts_corrected_draft(tmp_path, rejected, reason):
    corrected = {**REPORT, "open_questions": ["x" * 4800]}
    model = RecordingModel([
        LLMResponse(content=json.dumps(rejected)),
        LLMResponse(content=json.dumps(corrected)),
    ])

    with LocalWorkspaceRuntime(tmp_path) as runtime:
        explorer = Explorer(model, runtime, lambda *_: None, lambda: 1, 1500)
        result = explorer.explore("Trace Sibling")

    assert result.status == "ok"
    assert json.loads(result.content) == corrected
    retry_messages, retry_tools = model.requests[1]
    assert f"Previous JSON draft was rejected: {reason}" in retry_messages[0]["content"]
    assert retry_tools is None
