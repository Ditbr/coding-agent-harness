# 03 · LLM 网关
[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

`OpenAICompatibleClient` 是 Harness 与模型世界之间主要的 HTTP 边界：用标准库 `urllib` 向 OpenAI 兼容网关（OpenAI、DeepSeek、Qwen、自建网关）发送 chat 请求，把响应解析成 `LLMResponse`，并在同一处完成密钥池调度、限流排队、重试退避、缓存 Token 计费与密钥脱敏。它不依赖任何第三方 SDK，也不理解 ReAct——循环控制在 08 讲的控制器里。[客户端源码](../../src/harness/llm/client.py)

上游是 01 讲的 `LLMConfig`（网关地址、密钥池、费率、thinking）与 02 讲的 `TokenUsage`/`ToolCallRequest` 类型；下游是 04 讲上下文管理（压缩摘要复用 `chat()`）、08 讲控制器（主循环与 Explorer）、批跑脚本（`bind_key()` 任务级密钥亲和）。读完本讲，应能回答：一个请求体怎样构造、`tool_calls` 的调用 ID 如何保真回传、thinking 参数在普通请求与报告请求中有何不同、多密钥怎样轮换与强亲和、哪些错误重试哪些不重试、两种缓存 Token 字段如何解析、费用公式长什么样、密钥在哪些出口被脱敏。

## 2. 文件地图

| 文件 | 行数约数 | 核心类型/函数 | 职责 |
| --- | --- | --- | --- |
| [`src/harness/llm/client.py`](../../src/harness/llm/client.py) | 402 | `LLMResponse`、`LLMClient`、`_KeySlot`、`_PinnedLLMClient`、`OpenAICompatibleClient`、`MockLLMClient` | 请求构造、响应解析、密钥池与限流、重试与计费。 |
| [`src/harness/llm/__init__.py`](../../src/harness/llm/__init__.py) | 5 | `__all__` 重导出 | 暴露 `LLMClient`、`LLMResponse`、`MockLLMClient`、`OpenAICompatibleClient`。 |
| [`tests/test_llm_client.py`](../../tests/test_llm_client.py) | 572 | `TestOpenAICompatibleClient` 27 个用例 | 涉及 HTTP 的用例用 `unittest.mock.patch` 替换 `urlopen`，离线覆盖协议、限流、重试、脱敏与计费。 |

## 3. 核心数据结构与接口契约

### `LLMResponse` 与 `LLMClient` 抽象

`LLMResponse` 是 `@dataclass(slots=True)`：[客户端源码](../../src/harness/llm/client.py)

| 字段 | 默认值 | 含义 |
| --- | --- | --- |
| `content` | `""` | 模型文本（网关返回 `null` 时归一为空串）。 |
| `tool_calls` | `[]`（`default_factory=list`） | `ToolCallRequest` 列表，保留原始 `call_id` 与 `name`。 |
| `usage` | `TokenUsage()`（`default_factory`） | Token、缓存、费用与时延。 |
| `finish_reason` | `"stop"` | 网关缺失或为 null 时回退 `"stop"`。 |
| `raw_message` | `{}`（`default_factory=dict`） | 原始 assistant 消息字典，供 04 讲做保真回放。 |

`LLMClient(ABC)` 定义三个接口：

| 方法 | 契约 |
| --- | --- |
| `chat(messages, tools=None)`（抽象） | 发送消息与可选工具 schema，返回解析后的 `LLMResponse`。 |
| `chat_report(messages)` | 基类默认直接转发 `chat(messages)`；真实客户端不传工具、限制输出，并按模型和配置决定是否显式关闭思考。 |
| `bind_key()` | 基类返回 `nullcontext(self)`，即无密钥选择能力的客户端原地透明；真实客户端返回任务级绑定上下文。 |

`MockLLMClient` 是离线测试替身：按脚本顺序 `pop(0)` 返回预置响应，把每次 `{"messages": list(messages), "tools": tools}` 记入 `self.calls`；脚本耗尽时返回 `content="No scripted responses remaining."`、`finish_reason="stop"`。

### `_KeySlot`：每把密钥一个限流桶

| 字段 | 默认值 | 含义 |
| --- | --- | --- |
| `api_key` | 必填，`field(repr=False)` | repr 不打印密钥。 |
| `rpm_limit` | 必填 | 每分钟请求上限，`0` 表示不限。 |
| `max_parallel` | `None` | 网关告知的并发上限，`None` 表示未知。 |
| `request_timestamps` | `deque()`（`default_factory`） | 60 秒滑动窗口内的请求时刻。 |
| `cooldown_until` | `0.0` | 429 冷却截止时刻（`time.monotonic()` 口径）。 |
| `in_flight` | `0` | 当前在途请求数。 |
| `active_tasks` | `0` | 当前绑定的任务数。 |
| `total_assigned` | `0` | 历史累计分配次数，用作平局裁决。 |
| `disabled_reason` | `None` | 非 `None` 即硬熔断，永久移出候选。 |

构造函数 `OpenAICompatibleClient(config, rpm_limit=None)`：`rpm_limit` 缺省时读环境变量 `LLM_RPM_LIMIT`（默认 `"0"`），负值被 `max(0, ...)` 归零；密钥池来自 `config.resolved_api_keys()`，**池为空时仍构造一个空密钥槽**，允许无凭据实例化。`LLM_RPM_LIMIT` 属于客户端构造参数来源，独立于 `LLMConfig.from_env()`。空串视为 0，非整数文本抛 `ValueError`，显式传 `0` 跳过环境读取，仍允许从响应头学习。

## 4. 核心流程精讲

```mermaid
flowchart TB
    entry["构造并序列化一次请求体"] --> slot["在 Condition 内等待并预约槽位"]
    slot -->|"无健康槽或绑定已退出"| fail["抛 RuntimeError"]
    slot --> send["attempt 加一，发 POST 并解析响应"]
    send -->|"成功"| done["返回 LLMResponse"]
    send -->|"401、403 或特定预算错误"| disable["禁用当前槽，attempt 减一"] --> slot
    send -->|"不可重试的 HTTP 或结构错误"| fail
    send -->|"普通 429"| cool["延长该槽冷却"] --> budget{"共享 attempt 达到本次错误上限？"}
    send -->|"408、服务端错误或可重试网络异常"| budget
    budget -->|"是"| fail
    budget -->|"否，429"| slot
    budget -->|"否，其他"| delay["sleep 最多 8 秒"] --> slot
```

预约成功后，`finally` 分支保证无论成败都 `in_flight -= 1` 并 `notify_all()`，唤醒等待同一条件变量的其他线程。[客户端源码](../../src/harness/llm/client.py)

## 5. 关键实现细节逐条剖析

### 5.1 请求构造与 thinking 参数

`_chat()` 把 `base_url.rstrip("/") + "/chat/completions"` 作为端点，请求体固定含 `model`、`messages`、`temperature`、`max_tokens`；`tools` 非空时追加 `tools` 与 `tool_choice="auto"`；使用 `Content-Type: application/json` 和当前槽位的 Bearer 认证头。`thinking` 非空时追加 `thinking={"type": thinking}`。`thinking == "enabled"` 时强制 `max_tokens = max(max_tokens, 16384)`——思考输出会挤占生成预算，太小的上限会让模型在发出工具调用前就被截断。

| 请求路径 | 发出的 `thinking` | 输出上限 |
| --- | --- | --- |
| 普通 `chat()`，包括上下文摘要 | 空串省略该键，其余值原样放入 `type` | 只有精确等于 `"enabled"` 才至少给 16384，否则沿用配置 |
| `chat_report()`，配置非空且模型名不等于 `glm-5.3-flash` | `{"type": "disabled"}` | `min(config.max_tokens, 4096)` |
| `chat_report()`，配置为空或命中上述模型名 | 整个键省略，网关自行决定默认行为 | 同上 |

报告路径始终不传工具，绑定客户端也走同一个 `_chat_report()`，不改共享配置。模型名比较区分大小写。环境中的 `LLM_THINKING` 不经过 CLI 的 choices 校验，未知非空值在普通请求中会直接透传。[报告请求测试](../../tests/test_llm_client.py)

**请求开关与响应字段走两条路径。** `_parse_response()` 把原始 `message` 引用交给 `raw_message`，不把 `reasoning_content` 拼到正文。即使只有推理字段，`content` 仍可为空，控制器仍会按正文、调用和结束原因判断空响应。[上下文层](../../src/harness/context/manager.py) 回放时保留非 `None` 的推理字段，不检查 thinking 开关。[Explorer.report_messages()](../../src/harness/agent/explorer.py) 另行移除它。直接调用 `chat_report(messages)` 本身不会过滤传入消息。[主循环](../../src/harness/agent/controller.py) 的 `LLM_RESPONSE` 也不包含原始推理字段。

### 5.2 `tool_calls` 解析与调用 ID 保真

`_parse_response()` 取 `data["choices"][0]["message"]`，逐个解析 `tool_calls`：`call_id` 来自原始 `id`，`name` 来自 `function.name`，二者原样保留——04 讲把观察写回 `tool_call_id` 时依赖这个 ID 配对。`arguments` 的解析有四级分支：

1. 字符串且 `json.loads` 成功、结果是 dict → 直接使用；
2. 字符串解析失败 → 先记 `{"__parse_error__": f"Malformed JSON arguments: {exc.msg} at pos {exc.pos}."}`，再尝试**唯一一种修复**：`stripped = raw_args.rstrip()`，仅判断开头时再 `lstrip()`，要求以 `{` 开头、不以 `}` 结尾、且错误位置到达串尾（`exc.pos >= len(stripped)`），则补一个 `}` 重试，成功且为 dict 才采纳。这对应输出被 `max_tokens` 截断在最后一个花括号前的常见形态；
3. 本身就是 dict → 直接使用；
4. 其他类型（数组、数字、null 等）→ `{"__parse_error__": "Tool arguments must be a JSON object."}`。

缺失 `function` 默认 `{}`，缺失 `arguments` 默认字符串 `"{}"`，显式 `null` 参数则进入第 4 支。`id`、`name` 缺失默认空串，客户端不生成新 ID，也不校验唯一性。`content` 和 `finish_reason` 分别用 `or ""`、`or "stop"` 回退。上述参数错误作为特殊 arguments 传给控制器，由控制器生成「重新发出合法 JSON」的错误观察，让模型自行纠正。`raw_message` 保留原始消息字典，供上下文层做保真回放。[客户端源码](../../src/harness/llm/client.py) · [修复与错误测试](../../tests/test_llm_client.py)

### 5.3 缓存 Token 的两种字段与计费公式

网关 `usage` 有两种方言，解析顺序是 **DeepSeek 优先**：

```python
cached_tokens = raw_usage.get("prompt_cache_hit_tokens")
if cached_tokens is None:
    cached_tokens = prompt_details.get("cached_tokens")
cached_tokens = min(prompt_tokens, max(0, int(cached_tokens or 0)))
```

- DeepSeek 风格：顶层 `prompt_cache_hit_tokens`；
- OpenAI 风格：`prompt_tokens_details.cached_tokens`；
- 判据是 `is None` 而非真值，因此**显式的 `0` 被尊重**，不会错误回退到另一字段；
- `prompt_tokens`、`completion_tokens` 缺失时取 0，转 `int` 后不做非负校验。只有在输入数非负时，缓存数才保证落在 `[0, prompt_tokens]`。

计费在 `_estimate_cost()`：

```python
uncached_prompt = max(0, prompt_tokens - cached_tokens)
cost = (
    (uncached_prompt / 1_000_000) * self.config.input_cost_per_1m_usd
    + (cached_tokens / 1_000_000) * self.config.cached_input_cost_per_1m_usd
    + (completion_tokens / 1_000_000) * self.config.output_cost_per_1m_usd
)
```

即「未缓存输入 × 普通输入价 + 缓存输入 × 缓存价 + 输出 × 输出价」，费率按每百万 Token 计。测试用例：费率 0.30/0.006/1.20，10,000 输入（8,000 缓存）+ 1,000 输出 → `0.001848` 美元。默认费率（0.27/0.07/1.10）下同样 Token 结构为 `0.0022` 美元。缓存价通常远低于普通输入价，这就是 04 讲全力维护前缀缓存的经济动因。`latency_ms` 从成功尝试构造请求头前计到响应体读取、JSON 解码和退出响应上下文后，用 `time.monotonic()` 差值取整毫秒。它排除了排队、失败尝试、退避和 `_parse_response()` 的时间。[客户端源码](../../src/harness/llm/client.py) · [计费测试](../../tests/test_llm_client.py)

### 5.4 密钥池：无绑定轮换与任务级强亲和

**无绑定路径**（直接 `client.chat()`）：`_wait_for_rate_slot(None)` 在全部健康槽中选 `(wait_seconds, in_flight, total_assigned, index)` 字典序最小者。`wait_seconds` 综合三件事：并发已满（`in_flight >= max_parallel`）返回 `inf`；否则取 `cooldown_until - now` 与 `rpm_wait(now)` 的较大者并不低于 0。`rpm_wait` 有两档：窗口内请求数已达 `rpm_limit` 时，等到倒数第 `rpm_limit` 个时间戳满 60 秒（刚学到低限额时窗口内可能已有更多请求）；未达上限时按 `60 / rpm_limit` 的间隔平滑节流。选中且等待为 0 时**原子预约**：追加时间戳、`in_flight += 1`、非绑定路径再 `total_assigned += 1`。测试断言两把密钥的请求头按 `first, second, first` 交替。

`wait_seconds()` 在并发已满时直接返回无穷大，否则先移除年龄 `>=60` 秒的记录。最小等待是无穷大时用 `Condition.wait(None)`，有限正值时定时等待，唤醒后重新选槽。预约时间戳即使在 RPM 为零时也写入，失败也不撤销。`finally` 释放的是并发名额，因此失败重试仍受 RPM 约束。`timeout_seconds` 仅交给 `urlopen()`，没有覆盖整段排队和重试。

**绑定路径**（`with client.bind_key() as task:`）：`_assign_task()` 按 `(active_tasks, in_flight, total_assigned)` 最小分配，同分取首个健康槽。分配时不比较冷却时间或 RPM，同时增加 `active_tasks` 和 `total_assigned`，返回 `_PinnedLLMClient`。绑定范围内每次预约只增加 `in_flight` 并记时间戳。此后该任务的每次请求只在绑定槽上排队（`_pinned_index`），限流等待不溢出到空闲密钥——测试断言绑定任务在 RPM=2 时等待 30 秒也不换键。上下文退出时 `active_tasks -= 1`、`_active = False` 并 `notify_all()`；退出后再用绑定客户端会抛 `RuntimeError("The LLM key binding has already exited")`。

**唯一的重绑条件是硬熔断**：`_pinned_index()` 发现绑定槽 `disabled_reason` 非空时，重新 `_assign_task()` 并把旧槽 `active_tasks -= 1`，任务永久迁到新键。普通 429 只冷却原桶，不换键。这正是「网关缓存按 Key 隔离」下的缓存友好策略：换键可能降低前缀复用率。槽位禁用仅在当前客户端实例内持续，新建客户端重新初始化。[客户端源码](../../src/harness/llm/client.py) · [亲和测试](../../tests/test_llm_client.py) · [批跑入口](../../scripts/run_agent_batch.py)

### 5.5 从响应头学习限流参数

`_note_response_rate_limit()` 在成功响应与 HTTPError 上都会执行：

- `x-ratelimit-api_key-limit-max_parallel_requests` 为正整数时写入 `slot.max_parallel`；
- 仅当 `slot.rpm_limit == 0`（尚未配置）时，依次尝试 `x-ratelimit-api_key-limit-requests`、`x-litellm-key-rpm-limit`、`x-ratelimit-limit-requests`，取第一个正整数并打九折：`max(1, int(raw) * 9 // 10)`。测试里头值 `20` 学成 `18`，留 10% 余量避免贴着网关上限触发 429。

两个上限都要求去空白后为 ASCII 数字且大于零。并发上限可反复更新，RPM 一旦为正就不再学习。`test_gateway_rpm_limits_and_waits_are_per_key` 的头值为 `2` 与 `20`，实际学到 **1 与 18**，后续三次等待均为 `60/18` 秒。另一个绑定测试直接传 `rpm_limit=2`，所以间隔才是 30 秒。

### 5.6 重试矩阵：什么重试、什么不重试

`_chat()` 的两个上限：普通错误 `max_attempts = max(config.max_retries, 1)`（默认 3）；429 专用 `rate_limit_max_attempts = max(max_attempts, len(self._key_states), 6)`——限流是常态，至少给 6 次且不少于密钥数。

| 情形 | 行为 |
| --- | --- |
| `401`/`403`，或 `400`/`429` 且正文（casefold 后）命中 `_BUDGET_EXHAUSTED_MARKERS`（`budget has been exceeded`、`exceededbudget`、`insufficient_quota`、`quota exceeded`、`max budget`） | 置 `slot.disabled_reason`，`attempt -= 1` 后 `continue`：**硬熔断不消耗重试次数**，立即换键。全部键被禁用时 `_healthy_indices()` 抛 `RuntimeError("All LLM API keys are disabled (...)")`，详情对全部密钥脱敏。 |
| 其他 `HTTPError` 中 `code < 500`（除 `408`、`429`） | 立即 `RuntimeError(detail)`，不重试——请求本身有问题，重试无意义。 |
| `429`（非预算耗尽） | `Retry-After` 头解析为 float 并钳制到 `[1.0, 90.0]`；缺失或非法则指数退避 `min(5.0 * 2**(attempt-1), 45.0)`；再加 `random.uniform(0.2, 1.5)` 抖动，取旧截止时间与 `now + retry_delay` 的较大值，不会缩短已有冷却。HTTP 日期格式不能按浮点秒数解析，会走指数退避。循环尾部不再 sleep，等待发生在下一轮 `_wait_for_rate_slot` 的条件变量上。 |
| `408`、`code >= 500` | 重试，尾部 `time.sleep(min(2**attempt, 8))`。 |
| `URLError`、`TimeoutError`、`ConnectionError`、`http.client.HTTPException`（含 `RemoteDisconnected`） | 同上重试，错误文本先脱敏。 |
| `ValueError`、`TypeError`、`KeyError`、`IndexError`、`AttributeError` | 立即 `RuntimeError("Invalid LLM gateway request or response: ...")`——请求构造或响应结构损坏属于代码/协议错误，重试不会自愈。 |

**两个上限共用一个计数器。** 默认 3 指总尝试次数。连续两次普通 429 再遇 503，第三次就按普通上限失败。反过来，前两次 503、第三次普通 429 仍可继续。禁用槽位的分支撤销本次计数，已写入的 RPM 时间戳不撤销。达到上限时直接抛错，最后一次 429 的冷却仍对其他调用生效。

异常矩阵的范围是预约之后的 `try`。`json.dumps(payload)` 在循环前执行，不可序列化的消息可直接抛 `TypeError`，不会占槽或包装为 `RuntimeError`。HTTPError 的正文只在 `400 <= code < 500` 时读取（`errors="replace"` 解码），诊断读取自身失败会被吞掉以保留原始 HTTP 错误，`finally` 里 `exc.close()`。[客户端源码](../../src/harness/llm/client.py) · [重试测试](../../tests/test_llm_client.py)

### 5.7 密钥脱敏的三个出口

客户端对以下三类诊断文本调用 `redact_api_keys(message, self._api_keys)`（01 讲：按长度降序、`re.escape` 后正则替换为 `[redacted]`，长键优先防止前缀残留）：

1. `_http_error_detail()`：`exc.reason` 与响应正文分别脱敏，正文压缩空白后截断 400 字符，拼成 `LLM gateway returned HTTP {code}: {reason}: {summary}`；
2. 网络/解析异常：`str(exc)` 脱敏后进 detail；
3. 全键禁用错误：逐槽原因拼接后整体脱敏。测试用「短键是长键前缀」与「错误文本含另一把键」两个用例验证脱敏覆盖**整个池**而不只是当前请求键。

`_KeySlot.api_key` 的 `field(repr=False)` 是第四道防线：dataclass repr 不打印密钥。[客户端源码](../../src/harness/llm/client.py) · [脱敏测试](../../tests/test_llm_client.py) · [配置源码](../../src/harness/config.py)

## 6. 与项目实验/演进的关联

- **FIX-052 · 任务级强亲和**：网关缓存按 Key 隔离，批跑按任务动态绑键、同任务后续轮次强亲和、每键独立限流、硬熔断才永久重绑。工程验收口径下正常绑定路径跨 Key 缓存丢失为 `0%`，8 并发提速 `2.2×`。这是 5.4 节「429 不换键、熔断才重绑」的直接实验依据。[Week 4 台账 FIX-052](../week4-fix.md#fix-052) · [面试实证库 Q5](../interview-prep-evidence.md)
- **Week 3 Day 6 性能剖析**：19 题真实轨迹累计墙钟 10,454.6 秒中，「LLM 请求 + 18 RPM 排队」占 `72.2%`（主 Agent 65.4% + Explorer 6.8%）。限流排队是最大开销项，解释了为什么 RPM 学习要打九折、为什么多键池与任务亲和值得做。[Week 3 台账 §六](../week3-fix.md)
- **FIX-011 · 零费率事故**：早期网关费率未配置导致所有实例 `total_cost_usd` 为 `$0.0000`，`--max-cost` 预算熔断失效。计费公式的输入完全来自配置费率，网关不会告诉你价格；Week 3 因此改用 Token 总量与缓存命中率作为成本对比口径。这提醒使用者：费用数字的可信度取决于费率配置的正确性。[修复台账 FIX-011](../../fix.md#fix-011)
- **缓存方言与钳制**：学习笔记将「DeepSeek `prompt_cache_hit_tokens` 优先、缺失或 null 时解析 OpenAI 风格字段、缓存数限制在输入范围内」列为网关兼容性逐项验证的结论之一，与 5.3 节实现一一对应。[学习笔记](../../learn.md)

## 7. 关键设计取舍与常见坑

- **先确认是否绑定。** 批跑使用 `with llm.bind_key()`，`solve` 每次尝试新建客户端，直接调用 `chat()` 会重新选槽。只有在网关按密钥隔离缓存时，维持绑定才有相应的跨轮缓存收益。
- **硬熔断与软限流是两条路径。** 401/403/预算耗尽 → 永久禁用该键且 `attempt -= 1` 不耗重试；普通 429 → 临时冷却且计入更宽的 429 专用上限。把两者混为一谈会导致要么浪费重试次数在死键上，要么把限流误判成死键。
- **429 的等待在条件变量上，不在 `time.sleep`。** 冷却写入 `cooldown_until` 后由 `_wait_for_rate_slot` 统一等待，`notify_all()` 让并发任务在容量释放时立刻苏醒；测试通过替换 `_rate_condition.wait` 精确断言等待时长（如 `Retry-After: 7` + 抖动 0.5 → 7.5 秒）。尾部 `sleep(min(2**attempt, 8))` 只用于非限流错误。
- **截断修复只做一种、且条件苛刻。** 只补末尾 `}`，且要求错误位置到达串尾；`'{"a":1,'`、缺多个右括号等形态落入 `__parse_error__`。过度修复会掩盖模型的真实错误，把修复面收窄到「输出截断」这一高置信形态是有意取舍。
- **结构异常不重试。** `KeyError`/`TypeError` 等被归为「Invalid LLM gateway request or response」立即抛出，与网络错误区分开。若网关返回非预期结构，重试只会重复失败并浪费预算。
- **空密钥槽不提供认证。** 直接调用时会构造空 Bearer 值，网关是否接受取决于服务端。`MockLLMClient` 独立实现接口，无须创建槽位。`repr=False` 只作用于 `_KeySlot.api_key`，不要打印 `LLMConfig` 或原始请求头。
## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`client.py`](../../src/harness/llm/client.py)：`LLMResponse` → `LLMClient` → `MockLLMClient` | 控制器依赖的最小接口是什么？测试替身记录了什么？ |
| 2 | `_chat()` → `_parse_response()` → `_estimate_cost()` | 请求体有哪些条件字段？arguments 四级分支与缓存字段优先级在哪？ |
| 3 | `_KeySlot` → `_wait_for_rate_slot()` → `bind_key()` → `_pinned_index()` | 预约为什么必须在 Condition 内原子完成？重绑的唯一触发条件是什么？ |
| 4 | `_chat()` 的 except 分支 → `_note_response_rate_limit()` → `_parse_retry_after()` | 哪些错误消耗重试、哪些不消耗？RPM 九折在哪一行？ |
| 5 | [`test_llm_client.py`](../../tests/test_llm_client.py)：`test_api_key_pool_rotates_request_headers` → `test_pinned_rpm_wait_does_not_spill_to_an_idle_key` → `test_pinned_hard_failure_disables_one_key_and_permanently_rebinds` → `test_all_keys_disabled_error_redacts_every_key` | 轮换、亲和、熔断、脱敏各自的可观察断言是什么？ |

从仓库根目录使用已安装项目的 `.venv`。需安装 `dev` 依赖。涉及 HTTP 的测试替换了 `urlopen`，不发真实网络请求，无需模型凭据。

```bash
env -i PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -IB -m pytest -p no:cacheprovider -p no:logging -s -q tests/test_llm_client.py
env -i .venv/bin/python -IB -c '
from harness.config import LLMConfig
from harness.llm.client import OpenAICompatibleClient
client = OpenAICompatibleClient(LLMConfig())
reply = {"choices": [{"message": {"content": "ok"}}],
         "usage": {"prompt_tokens": 10000, "completion_tokens": 1000, "prompt_cache_hit_tokens": 8000}}
from math import isclose
from harness.context.manager import ContextManager
reply["choices"][0]["message"]["reasoning_content"] = "demo"
response = client._parse_response(reply, 0)
assert response.usage.cached_tokens == 8000 and isclose(response.usage.cost_usd, 0.0022)
ctx = ContextManager()
ctx.add_assistant_response(response)
assert response.content == "ok" and ctx.build_messages()[-1]["reasoning_content"] == "demo"
print(response.usage.to_dict())
'
```

第一条运行全部 27 个用例，覆盖协议、限流、重试、脱敏与计费；第二条离线调用 `_parse_response`，观察默认费率下 `cached_tokens=8000` 与 `cost_usd=0.0022`。把 `prompt_cache_hit_tokens` 换成 `"prompt_tokens_details": {"cached_tokens": 8000}` 可验证 OpenAI 方言得到相同结果。两条命令均已实际运行通过。

### 思考题

1. 绑定任务在第 3 步收到 HTTP 429，正文含 `ExceededBudget`，池里还有另一把健康密钥。这次请求消耗重试次数吗？任务后续请求用哪把键？如果收到的是普通 `429 Retry-After: 7` 呢？

   <details>
   <summary>参考思路</summary>

   预算耗尽命中 `_BUDGET_EXHAUSTED_MARKERS`，该键被置 `disabled_reason`，`attempt -= 1` 不消耗重试；`_pinned_index()` 发现绑定槽被禁用，永久重绑到健康键。普通 429 把 `cooldown_until` 至少延长到当前时刻 + 7 秒 + 抖动，任务仍在原键排队等待，不换键——这样能保留同一密钥上的缓存复用机会。

   </details>

2. 网关返回 `usage = {"prompt_tokens": 1000, "prompt_cache_hit_tokens": 0, "prompt_tokens_details": {"cached_tokens": 900}}`，解析出的 `cached_tokens` 是多少？为什么不是 900？

   <details>
   <summary>参考思路</summary>

   是 0。回退判据是 `cached_tokens is None`，显式的 0 不是 None，因此 DeepSeek 字段优先且被尊重，不会落到 OpenAI 字段。这防止「网关明确报告零命中」被另一字段的陈旧值覆盖。最后还有 `min(prompt_tokens, max(0, ...))` 钳制兜底。

   </details>

3. 两把密钥的有效 RPM 分别是 2 和 20。第一把刚完成一次请求，第二把已空闲超过一分钟，均无冷却。一个绑定在第一把键上的任务和一个无绑定调用同时发请求，谁会等待？无绑定调用会选哪把键？

   <details>
   <summary>参考思路</summary>

   绑定任务只能在第一把键的桶里按 `60/2=30` 秒间隔排队，即使第二把键空闲也不溢出（`test_pinned_rpm_wait_does_not_spill_to_an_idle_key`）。无绑定调用在全部健康槽中选 `(wait_seconds, in_flight, total_assigned, index)` 最小者，第二把键等待为 0 时直接选它。限流学习逐键独立，慢键只拖慢绑定它的任务。

   </details>

---

上一讲：[02 · 事件流与可观测性](02-events.md) / 下一讲：[04 · 上下文工程](04-context.md)
