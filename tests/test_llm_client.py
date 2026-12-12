from __future__ import annotations

import json
import os
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from email.message import Message
from http.client import RemoteDisconnected
from io import BytesIO
from threading import Event
from unittest.mock import Mock, patch

from harness.config import LLMConfig
from harness.llm.client import OpenAICompatibleClient

GATEWAY_RESPONSE = {
    "choices": [{
        "finish_reason": "tool_calls",
        "message": {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "call_example",
                "type": "function",
                "function": {"name": "view_file", "arguments": '{"path": "calc.py"}'},
            }],
        },
    }],
    "usage": {"prompt_tokens": 10_000, "completion_tokens": 1_000},
}


class TestOpenAICompatibleClient(unittest.TestCase):
    def test_keyless_chat_is_loopback_only(self):
        payload = json.dumps(GATEWAY_RESPONSE).encode()
        for base_url in ("http://127.0.0.1:11434/v1/", "http://localhost:11434/v1", "http://[::1]:11434/v1"):
            with self.subTest(base_url=base_url), patch("urllib.request.build_opener") as opener:
                send = opener.return_value.open
                send.return_value = BytesIO(payload)
                OpenAICompatibleClient(LLMConfig(base_url=base_url)).chat([])
                self.assertFalse(send.call_args.args[0].has_header("Authorization"))
        for base_url in ("https://example.invalid/v1", "http://localhost.example.invalid/v1", "http://127.0.0.2/v1"):
            with self.subTest(base_url=base_url), patch("urllib.request.urlopen") as send:
                with self.assertRaisesRegex(ValueError, "non-loopback"):
                    OpenAICompatibleClient(LLMConfig(base_url=base_url)).chat([])
                send.assert_not_called()

    def test_retry_budget_releases_only_definite_nonbilling_failures(self):
        budget = Mock()
        budget.reserve.side_effect = ["refused", "unknown", "billed"]
        replies = [
            urllib.error.URLError(ConnectionRefusedError()),
            RemoteDisconnected("no response"),
            BytesIO(json.dumps(GATEWAY_RESPONSE).encode()),
        ]
        with patch("urllib.request.build_opener") as opener, patch("time.sleep"):
            opener.return_value.open.side_effect = replies
            result = OpenAICompatibleClient(LLMConfig(base_url="http://localhost"), budget=budget).chat([])
        self.assertEqual(budget.reserve.call_count, 3)
        budget.release.assert_called_once_with("refused")
        budget.settle.assert_called_once_with("billed", result.usage.cost_usd)

    def test_request_is_never_sent_after_budget_rejection(self):
        budget = Mock()
        budget.reserve.side_effect = RuntimeError("budget rejected")
        with patch("urllib.request.build_opener") as opener:
            with self.assertRaisesRegex(RuntimeError, "budget rejected"):
                OpenAICompatibleClient(LLMConfig(base_url="http://localhost"), budget=budget).chat_report([])
            opener.return_value.open.assert_not_called()
        budget.release.assert_not_called()
        budget.settle.assert_not_called()

    def test_deepseek_tool_call_and_cache_pricing(self):
        config = LLMConfig(
            base_url="https://api.deepseek.com", api_key="test-key", model="deepseek-flash", thinking="disabled",
            input_cost_per_1m_usd=0.30, cached_input_cost_per_1m_usd=0.006,
            output_cost_per_1m_usd=1.20,
        )
        reply = {
            **GATEWAY_RESPONSE,
            "usage": {**GATEWAY_RESPONSE["usage"], "prompt_cache_hit_tokens": 8_000},
        }
        tools = [{"type": "function", "function": {"name": "view_file"}}]
        with patch("urllib.request.urlopen", return_value=BytesIO(json.dumps(reply).encode())) as send:
            result = OpenAICompatibleClient(config).chat([{"role": "user", "content": "Read calc"}], tools)
        request = send.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["tools"], tools)
        self.assertEqual(result.tool_calls[0].call_id, "call_example")
        self.assertEqual(result.tool_calls[0].name, "view_file")
        self.assertEqual(result.tool_calls[0].arguments, {"path": "calc.py"})
        self.assertEqual(result.usage.prompt_tokens, 10_000)
        self.assertEqual(result.usage.cached_tokens, 8_000)
        self.assertEqual(result.usage.completion_tokens, 1_000)
        self.assertAlmostEqual(result.usage.cost_usd, 0.001848)

    def test_openai_style_cached_tokens_and_explicit_zero(self):
        client = OpenAICompatibleClient(LLMConfig())
        reply = {
            **GATEWAY_RESPONSE,
            "usage": {**GATEWAY_RESPONSE["usage"], "prompt_tokens_details": {"cached_tokens": 900}},
        }
        result = client._parse_response(reply, 1)
        self.assertEqual(result.usage.cached_tokens, 900)
        reply["usage"]["prompt_cache_hit_tokens"] = 0
        self.assertEqual(client._parse_response(reply, 1).usage.cached_tokens, 0)

    def test_env_configuration_uses_dataclass_defaults(self):
        env = {"LLM_INPUT_COST_PER_1M_USD": "0.30", "LLM_MAX_TOKENS": "1024"}
        with patch.dict(os.environ, env, clear=True):
            config = LLMConfig.from_env()
        self.assertEqual(config.base_url, LLMConfig().base_url)
        self.assertEqual(config.timeout_seconds, LLMConfig().timeout_seconds)
        self.assertEqual(config.input_cost_per_1m_usd, 0.30)
        self.assertEqual(config.max_tokens, 1024)

    def test_env_configuration_resolves_api_keys(self):
        cases = (
            ({"LLM_API_KEY": " first "}, ("first",)),
            ({"LLM_API_KEYS": " second; third, second\n ,fourth "}, ("second", "third", "fourth")),
            (
                {"LLM_API_KEY": " first ", "LLM_API_KEYS": "second;first\nthird,second"},
                ("first", "second", "third"),
            ),
            ({"LLM_API_KEY": " ", "LLM_API_KEYS": ",;\n"}, ()),
        )
        for env, expected in cases:
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                config = LLMConfig.from_env()
                self.assertEqual(config.api_keys, expected)
                self.assertEqual(config.resolved_api_keys(), expected)
                self.assertEqual(config.api_key, expected[0] if expected else "")

    def test_api_key_pool_rotates_request_headers(self):
        config = LLMConfig(api_key="test-first", api_keys=("test-first", "test-second"))
        client = OpenAICompatibleClient(config, rpm_limit=0)
        response = json.dumps(GATEWAY_RESPONSE).encode()
        with patch("urllib.request.urlopen", side_effect=[BytesIO(response) for _ in range(3)]) as send:
            for _ in range(3):
                client.chat([])
        self.assertEqual(
            [call.args[0].get_header("Authorization") for call in send.call_args_list],
            ["Bearer test-first", "Bearer test-second", "Bearer test-first"],
        )

    def test_429_respects_retry_after_and_recovers(self):
        hdrs = Message()
        hdrs["Retry-After"] = "7"
        err_429 = urllib.error.HTTPError(
            "https://api.example.com/v1/chat/completions", 429, "Too Many Requests", hdrs, None,
        )
        ok_resp = BytesIO(json.dumps(GATEWAY_RESPONSE).encode())
        client = OpenAICompatibleClient(LLMConfig(api_key="test-key", max_retries=2), rpm_limit=0)
        now = 100.0

        def advance(seconds):
            nonlocal now
            now += seconds

        with (
            patch("urllib.request.urlopen", side_effect=[err_429, err_429, err_429, ok_resp]) as send,
            patch("harness.llm.client.time.monotonic", side_effect=lambda: now),
            patch.object(client._rate_condition, "wait", side_effect=advance) as sleeper,
        ):
            res = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(send.call_count, 4)
        self.assertEqual(res.tool_calls[0].name, "view_file")
        self.assertEqual(sleeper.call_count, 3)
        self.assertTrue(all(call.args[0] >= 7.0 for call in sleeper.call_args_list))

    def test_429_cools_only_the_key_that_received_it(self):
        headers = Message()
        headers["Retry-After"] = "45"
        error = urllib.error.HTTPError(
            "https://api.example.com/v1/chat/completions", 429, "Too Many Requests", headers, None,
        )
        response = json.dumps(GATEWAY_RESPONSE).encode()
        config = LLMConfig(api_keys=("test-first", "test-second"), max_retries=1)
        client = OpenAICompatibleClient(config, rpm_limit=0)
        with (
            patch("urllib.request.urlopen", side_effect=[error, BytesIO(response), BytesIO(response)]) as send,
            patch("harness.llm.client.time.monotonic", return_value=100.0),
            patch.object(client._rate_condition, "wait", side_effect=AssertionError("Unexpected wait")),
        ):
            self.assertEqual(client.chat([]).tool_calls[0].name, "view_file")
            client.chat([])
        self.assertEqual(
            [call.args[0].get_header("Authorization") for call in send.call_args_list],
            ["Bearer test-first", "Bearer test-second", "Bearer test-second"],
        )

    def test_pool_waits_for_earliest_cooldown_when_all_keys_are_limited(self):
        def rate_limited(retry_after):
            return urllib.error.HTTPError(
                "https://api.example.com/v1/chat/completions", 429, "Too Many Requests",
                {"Retry-After": retry_after}, None,
            )

        client = OpenAICompatibleClient(LLMConfig(api_keys=("test-first", "test-second")), rpm_limit=0)
        response = BytesIO(json.dumps(GATEWAY_RESPONSE).encode())
        now = 100.0

        def sleep(seconds):
            nonlocal now
            now += seconds

        with (
            patch("urllib.request.urlopen", side_effect=[rate_limited("45"), rate_limited("7"), response]) as send,
            patch("harness.llm.client.time.monotonic", side_effect=lambda: now),
            patch.object(client._rate_condition, "wait", side_effect=sleep) as sleeper,
            patch("harness.llm.client.random.uniform", return_value=0.5),
        ):
            client.chat([])
        sleeper.assert_called_once_with(7.5)
        self.assertEqual(send.call_args.args[0].get_header("Authorization"), "Bearer test-second")

    def test_http_400_includes_bounded_redacted_response_summary(self):
        api_key = "test-only-gateway-key"
        prefix = "Invalid tool arguments for [redacted] "
        body = f"\nInvalid tool\t arguments for {api_key}\n{'中' * 400} end of body"
        error = urllib.error.HTTPError(
            "https://api.example.com/v1/chat/completions", 400, "Bad Request", None, BytesIO(body.encode()),
        )
        client = OpenAICompatibleClient(LLMConfig(api_key=api_key, max_retries=2), rpm_limit=0)
        with patch("urllib.request.urlopen", side_effect=error) as send, self.assertRaises(RuntimeError) as raised:
            client.chat([])

        send.assert_called_once()
        summary = (prefix + "中" * 400)[:400]
        self.assertEqual(str(raised.exception), f"LLM gateway returned HTTP 400: Bad Request: {summary}")
        self.assertNotIn(api_key, str(raised.exception))

    def test_http_400_redacts_keys_other_than_the_request_key(self):
        config = LLMConfig(api_keys=("test-first", "test-first-with-suffix"))
        error = urllib.error.HTTPError(
            "https://api.example.com/v1/chat/completions", 400, "Rejected test-first", None,
            BytesIO(b"Invalid key test-first-with-suffix"),
        )
        client = OpenAICompatibleClient(config, rpm_limit=0)
        with patch("urllib.request.urlopen", side_effect=error), self.assertRaises(RuntimeError) as raised:
            client.chat([])
        self.assertEqual(
            str(raised.exception), "LLM gateway returned HTTP 400: Rejected [redacted]: Invalid key [redacted]",
        )

    def test_http_400_preserves_status_when_body_is_unavailable(self):
        client = OpenAICompatibleClient(LLMConfig(api_key="test-key"), rpm_limit=0)
        for read_error in (None, OSError("read failed")):
            with self.subTest(read_error=read_error):
                error = urllib.error.HTTPError(
                    "https://api.example.com/v1/chat/completions", 400, "Bad Request", None, None,
                )
                with (
                    patch("urllib.request.urlopen", side_effect=error),
                    patch.object(error, "read", return_value=None, side_effect=read_error),
                    self.assertRaisesRegex(RuntimeError, "^LLM gateway returned HTTP 400: Bad Request$"),
                ):
                    client.chat([])

    def test_auto_detects_rpm_limit_from_gateway_headers(self):
        client = OpenAICompatibleClient(LLMConfig(api_key="test-key"), rpm_limit=0)
        response = BytesIO(json.dumps(GATEWAY_RESPONSE).encode())
        response.headers = {"x-ratelimit-api_key-limit-requests": "20"}
        with patch("urllib.request.urlopen", return_value=response):
            client.chat([])
        self.assertEqual(client._key_states[0].rpm_limit, 18)

    def test_gateway_rpm_limits_and_waits_are_per_key(self):
        config = LLMConfig(api_keys=("test-first", "test-second"))
        client = OpenAICompatibleClient(config, rpm_limit=0)
        response = json.dumps(GATEWAY_RESPONSE).encode()
        replies = [BytesIO(response) for _ in range(5)]
        replies[0].headers = {"x-ratelimit-api_key-limit-requests": "2"}
        replies[1].headers = {"x-ratelimit-api_key-limit-requests": "20"}
        now = 100.0

        def sleep(seconds):
            nonlocal now
            now += seconds

        with (
            patch("urllib.request.urlopen", side_effect=replies) as send,
            patch("harness.llm.client.time.monotonic", side_effect=lambda: now),
            patch.object(client._rate_condition, "wait", side_effect=sleep) as sleeper,
        ):
            for _ in replies:
                client.chat([])
        self.assertEqual(sleeper.call_count, 3)
        for call in sleeper.call_args_list:
            self.assertAlmostEqual(call.args[0], 60.0 / 18)
        self.assertEqual(
            [call.args[0].get_header("Authorization") for call in send.call_args_list],
            ["Bearer test-first", "Bearer test-second", "Bearer test-second", "Bearer test-second", "Bearer test-second"],
        )

    def test_bind_key_balances_active_tasks_and_reuses_the_first_available_slot(self):
        config = LLMConfig(api_keys=("test-first", "test-second"))
        client = OpenAICompatibleClient(config, rpm_limit=0)
        with ExitStack() as others:
            with client.bind_key() as first:
                tasks = [first, *(others.enter_context(client.bind_key()) for _ in range(7))]
                self.assertEqual([task.key_index for task in tasks], [0, 1] * 4)
                self.assertIs(first.config, config)
                self.assertEqual([slot.active_tasks for slot in client._key_states], [4, 4])
            with client.bind_key() as replacement:
                self.assertEqual(replacement.key_index, 0)
                self.assertEqual([slot.active_tasks for slot in client._key_states], [4, 4])
        self.assertEqual([slot.active_tasks for slot in client._key_states], [0, 0])

    def test_pinned_rpm_wait_does_not_spill_to_an_idle_key(self):
        config = LLMConfig(api_keys=("test-first", "test-second"), thinking="enabled")
        client = OpenAICompatibleClient(config, rpm_limit=2)
        now = 100.0

        def advance(seconds):
            nonlocal now
            now += seconds

        response = json.dumps(GATEWAY_RESPONSE).encode()
        with (
            patch("urllib.request.urlopen", side_effect=[BytesIO(response) for _ in range(2)]) as send,
            patch("harness.llm.client.time.monotonic", side_effect=lambda: now),
            patch.object(client._rate_condition, "wait", side_effect=advance) as waiter,
            client.bind_key() as task,
        ):
            task.chat([])
            task.chat_report([])
            self.assertEqual(task.key_index, 0)
        waiter.assert_called_once_with(30.0)
        self.assertEqual(
            [call.args[0].get_header("Authorization") for call in send.call_args_list],
            ["Bearer test-first", "Bearer test-first"],
        )
        self.assertEqual(json.loads(send.call_args.args[0].data)["thinking"], {"type": "disabled"})

    def test_pinned_429_waits_on_one_key_while_another_task_proceeds(self):
        config = LLMConfig(api_keys=("test-first", "test-second"))
        client = OpenAICompatibleClient(config, rpm_limit=120)
        waiting = Event()
        now = 100.0
        wait = client._rate_condition.wait
        response = json.dumps(GATEWAY_RESPONSE).encode()
        error = urllib.error.HTTPError(config.base_url, 429, "Rate limited", {"Retry-After": "7"}, None)

        def wait_for_clock(seconds):
            self.assertEqual(seconds, 7.5)
            waiting.set()
            self.assertTrue(wait(2), "Cooldown test clock was not advanced")

        with (
            patch("urllib.request.urlopen", side_effect=[error, BytesIO(response), BytesIO(response)]) as send,
            patch("harness.llm.client.time.monotonic", side_effect=lambda: now),
            patch("harness.llm.client.random.uniform", return_value=0.5),
            patch.object(client._rate_condition, "wait", side_effect=wait_for_clock),
            client.bind_key() as first,
            client.bind_key() as second,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            retry = pool.submit(first.chat, [])
            self.assertTrue(waiting.wait(2))
            try:
                pool.submit(second.chat, []).result(timeout=2)
            finally:
                with client._rate_condition:
                    now += 7.5
                    client._rate_condition.notify_all()
            retry.result(timeout=2)
            self.assertEqual((first.key_index, second.key_index), (0, 1))
        self.assertEqual(
            [call.args[0].get_header("Authorization") for call in send.call_args_list],
            ["Bearer test-first", "Bearer test-second", "Bearer test-first"],
        )

    def test_pinned_server_error_and_timeout_retry_the_same_key(self):
        config = LLMConfig(api_keys=("test-first", "test-second"), max_retries=3)
        client = OpenAICompatibleClient(config, rpm_limit=0)
        error = urllib.error.HTTPError(config.base_url, 503, "Unavailable", None, None)
        response = BytesIO(json.dumps(GATEWAY_RESPONSE).encode())
        with (
            patch("urllib.request.urlopen", side_effect=[error, TimeoutError(), response]) as send,
            patch("harness.llm.client.time.sleep"),
            client.bind_key() as task,
        ):
            task.chat([])
        self.assertEqual(
            [call.args[0].get_header("Authorization") for call in send.call_args_list],
            ["Bearer test-first"] * 3,
        )

    def test_pinned_hard_failure_disables_one_key_and_permanently_rebinds(self):
        config = LLMConfig(api_keys=("test-first", "test-second"), max_retries=1)
        response = json.dumps(GATEWAY_RESPONSE).encode()
        for status, body in (
            (401, "Unauthorized"),
            (403, "Forbidden"),
            (400, "Budget Has Been Exceeded"),
            (429, "ExceededBudget"),
            (429, "INSUFFICIENT_QUOTA"),
            (400, "Quota Exceeded"),
            (429, "Max Budget"),
        ):
            with self.subTest(status=status, body=body):
                client = OpenAICompatibleClient(config, rpm_limit=0)
                error = urllib.error.HTTPError(config.base_url, status, "Rejected", None, BytesIO(body.encode()))
                with (
                    patch("urllib.request.urlopen", side_effect=[error, BytesIO(response), BytesIO(response)]) as send,
                    patch.object(client._rate_condition, "wait", side_effect=AssertionError("Unexpected wait")),
                    client.bind_key() as task,
                ):
                    self.assertEqual(task.key_index, 0)
                    task.chat([])
                    self.assertEqual(task.key_index, 1)
                    self.assertEqual([slot.active_tasks for slot in client._key_states], [0, 1])
                    self.assertIn(f"HTTP {status}", client._key_states[0].disabled_reason)
                    self.assertIsNone(client._key_states[1].disabled_reason)
                    with client.bind_key() as newcomer:
                        self.assertEqual(newcomer.key_index, 1)
                    task.chat_report([])
                self.assertEqual([slot.active_tasks for slot in client._key_states], [0, 0])
                self.assertEqual(
                    [call.args[0].get_header("Authorization") for call in send.call_args_list],
                    ["Bearer test-first", "Bearer test-second", "Bearer test-second"],
                )

    def test_all_keys_disabled_error_redacts_every_key(self):
        keys = ("test-first", "test-second")
        config = LLMConfig(api_keys=keys, max_retries=1)
        for pinned in (True, False):
            with self.subTest(pinned=pinned):
                client = OpenAICompatibleClient(config, rpm_limit=0)
                errors = [
                    urllib.error.HTTPError(
                        config.base_url, status, f"Rejected {keys[0]}", None,
                        BytesIO(f"Budget has been exceeded for {keys[1]}".encode()),
                    )
                    for status in (401, 429)
                ]
                with (
                    patch("urllib.request.urlopen", side_effect=errors) as send,
                    self.assertRaisesRegex(RuntimeError, "All LLM API keys are disabled") as raised,
                ):
                    if pinned:
                        with client.bind_key() as task:
                            task.chat([])
                    else:
                        client.chat([])
                self.assertEqual(send.call_count, 2)
                self.assertEqual([slot.active_tasks for slot in client._key_states], [0, 0])
                self.assertEqual(str(raised.exception).count("[redacted]"), 4)
                for key in keys:
                    self.assertNotIn(key, str(raised.exception))

    def test_discovered_max_parallel_blocks_only_the_capped_key(self):
        config = LLMConfig(api_keys=("test-first", "test-second"))
        client = OpenAICompatibleClient(config, rpm_limit=0)
        waiting = Event()
        release = Event()
        in_flight = Event()
        with client.bind_key() as first, client.bind_key(), client.bind_key() as same_key:
            response = json.dumps(GATEWAY_RESPONSE).encode()
            initial = BytesIO(response)
            initial.headers = {"x-ratelimit-api_key-limit-max_parallel_requests": "1"}
            with patch("urllib.request.urlopen", return_value=initial):
                first.chat([])

            def send(request, **_):
                if request.get_header("Authorization") == "Bearer test-first" and not in_flight.is_set():
                    in_flight.set()
                    self.assertTrue(release.wait(2), "First request was not released")
                return BytesIO(response)

            wait = client._rate_condition.wait

            def wait_for_capacity(timeout):
                self.assertIsNone(timeout)
                waiting.set()
                self.assertTrue(wait(2), "Request capacity was not released")

            with (
                patch("urllib.request.urlopen", side_effect=send) as transport,
                patch.object(client._rate_condition, "wait", side_effect=wait_for_capacity),
                ThreadPoolExecutor(max_workers=2) as pool,
            ):
                pending = pool.submit(first.chat, [])
                self.assertTrue(in_flight.wait(2))
                queued = pool.submit(same_key.chat, [])
                try:
                    self.assertTrue(waiting.wait(2))
                    client.chat([])
                finally:
                    release.set()
                pending.result(timeout=2)
                queued.result(timeout=2)
            self.assertEqual(
                [call.args[0].get_header("Authorization") for call in transport.call_args_list],
                ["Bearer test-first", "Bearer test-second", "Bearer test-first"],
            )
        self.assertEqual([slot.in_flight for slot in client._key_states], [0, 0])

    def test_retry_remote_disconnect(self):
        response = BytesIO(json.dumps(GATEWAY_RESPONSE).encode())
        with (
            patch("urllib.request.urlopen", side_effect=[RemoteDisconnected("dropped"), response]) as send,
            patch("time.sleep"),
        ):
            result = OpenAICompatibleClient(LLMConfig(api_key="test-key", max_retries=2)).chat([])
        self.assertEqual(send.call_count, 2)
        self.assertEqual(result.tool_calls[0].name, "view_file")

    def test_tool_call_json_missing_final_brace_is_repaired(self):
        client = OpenAICompatibleClient(LLMConfig())
        expected = {
            "path": "src/示例.py",
            "old_str": '    return {"count": 0}\n',
            "new_str": '    return {"count": 1}\n',
        }
        truncated = json.dumps(expected, ensure_ascii=False)[:-1]
        for raw_args in (truncated, f" \t{truncated}\n "):
            with self.subTest(raw_args=raw_args):
                reply = {"choices": [{"message": {"tool_calls": [{
                    "id": "call_edit",
                    "type": "function",
                    "function": {"name": "edit_file", "arguments": raw_args},
                }]}}]}

                result = client._parse_response(reply, 10)

                self.assertEqual(len(result.tool_calls), 1)
                self.assertEqual(result.tool_calls[0].arguments, expected)

    def test_malformed_tool_call_json_becomes_parse_error(self):
        client = OpenAICompatibleClient(LLMConfig())
        malformed = (
            '{"path": "a.py", "old_str": ',
            '{"a":"unfinished',
            '{"a":',
            '{"a":1,',
            '[1, 2',
            '{"a" 1, "b":2',
            '{"a":{"b":1}',
        )
        reply = {
            "choices": [{
                "finish_reason": "length",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": f"call_bad_{index}",
                        "type": "function",
                        "function": {"name": "edit_file", "arguments": raw_args},
                    } for index, raw_args in enumerate(malformed)],
                },
            }],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
        }
        result = client._parse_response(reply, 10)
        self.assertEqual(len(result.tool_calls), len(malformed))
        for raw_args, tool_call in zip(malformed, result.tool_calls, strict=True):
            with self.subTest(raw_args=raw_args):
                with self.assertRaises(json.JSONDecodeError) as original:
                    json.loads(raw_args)
                error = original.exception
                self.assertEqual(tool_call.arguments, {
                    "__parse_error__": f"Malformed JSON arguments: {error.msg} at pos {error.pos}.",
                })

    def test_thinking_enabled_enforces_min_max_tokens(self):
        config = LLMConfig(base_url="https://api.example.com/v1", api_key="test-key", thinking="enabled", max_tokens=2048)
        with patch("urllib.request.urlopen", return_value=BytesIO(json.dumps(GATEWAY_RESPONSE).encode())) as send:
            OpenAICompatibleClient(config).chat([{"role": "user", "content": "hi"}])
        payload = json.loads(send.call_args.args[0].data)
        self.assertEqual(payload["thinking"], {"type": "enabled"})
        self.assertGreaterEqual(payload["max_tokens"], 16384)

    def test_report_request_caps_output_without_enabling_reasoning(self):
        config = LLMConfig(api_key="test-key", thinking="enabled", max_tokens=16384)
        response = BytesIO(json.dumps(GATEWAY_RESPONSE).encode())
        with patch("urllib.request.urlopen", return_value=response) as send:
            OpenAICompatibleClient(config).chat_report([{"role": "user", "content": "report"}])
        payload = json.loads(send.call_args.args[0].data)
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["max_tokens"], 4096)
        self.assertNotIn("tools", payload)
        self.assertEqual(config.thinking, "enabled")

    def test_glm_report_omits_unsupported_thinking_override(self):
        config = LLMConfig(api_key="test-key", model="glm-5.3-flash", thinking="enabled", max_tokens=16384)
        response = BytesIO(json.dumps(GATEWAY_RESPONSE).encode())
        with patch("urllib.request.urlopen", return_value=response) as send:
            OpenAICompatibleClient(config).chat_report([{"role": "user", "content": "report"}])
        payload = json.loads(send.call_args.args[0].data)
        self.assertNotIn("thinking", payload)
        self.assertEqual(payload["max_tokens"], 4096)

    def test_env_configuration_supports_cny_rates(self):
        env = {
            "LLM_INPUT_COST_PER_1M_CNY": "2.0",
            "LLM_CACHED_INPUT_COST_PER_1M_CNY": "0.2",
            "LLM_OUTPUT_COST_PER_1M_CNY": "2.0",
            "LLM_USD_TO_CNY": "7.2",
        }
        with patch.dict(os.environ, env, clear=True):
            config = LLMConfig.from_env()
        self.assertAlmostEqual(config.input_cost_per_1m_usd, 2.0 / 7.2)
        self.assertAlmostEqual(config.cached_input_cost_per_1m_usd, 0.2 / 7.2)
        self.assertAlmostEqual(config.output_cost_per_1m_usd, 2.0 / 7.2)
