# 03 · LLM 网关

[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

`OpenAICompatibleClient` 是 Harness 与模型世界之间唯一的 HTTP 边界：用标准库 `urllib` 向 OpenAI 兼容网关（OpenAI、DeepSeek、Qwen、自建网关）发送 chat 请求，把响应解析成 `LLMResponse`，并在同一处完成密钥池调度、限流排队、重试退避、缓存 Token 计费与密钥脱敏。它不依赖任何第三方 SDK，也不理解 ReAct——循环控制在 08 讲的控制器里。[客户端源码](../../src/harness/llm/client.py)

上游是 01 讲的 `LLMConfig`（网关地址、密钥池、费率、thinking）与 02 讲的 `TokenUsage`/`ToolCallRequest` 类型；下游是 04 讲上下文管理（压缩摘要复用 `chat()`）、08 讲控制器（主循环与 Explorer）、批跑脚本（`bind_key()` 任务级密钥亲和）。读完本讲，应能回答：一个请求体怎样构造、`tool_calls` 的调用 ID 如何保真回传、thinking 参数在普通请求与报告请求中有何不同、多密钥怎样轮换与强亲和、哪些错误重试哪些不重试、两种缓存 Token 字段如何解析、费用公式长什么样、密钥在哪些出口被脱敏。

## 2. 文件地图

| 文件 | 行数约数 | 核心类型/函数 | 职责 |
| --- | --- | --- | --- |
| [`src/harness/llm/client.py`](../../src/harness/llm/client.py) | 402 | `LLMResponse`、`LLMClient`、`_KeySlot`、`_PinnedLLMClient`、`OpenAICompatibleClient`、`MockLLMClient` | 请求构造、响应解析、密钥池与限流、重试与计费。 |
| [`src/harness/llm/__init__.py`](../../src/harness/llm/__init__.py) | 5 | `__all__` 重导出 | 暴露 `LLMClient`、`LLMResponse`、`MockLLMClient`、`OpenAICompatibleClient`。 |
| [`tests/test_llm_client.py`](../../tests/test_llm_client.py) | 572 | `TestOpenAICompatibleClient` 27 个用例 | 全部用 `unittest.mock.patch` 替换 `urlopen`，离线覆盖协议、限流、重试、脱敏与计费。 |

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
| `chat_report(messages)` | 基类默认直接转发 `chat(messages)`；真实客户端覆盖为「无工具、限输出、关思考」的报告请求。 |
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

构造函数 `OpenAICompatibleClient(config, rpm_limit=None)`：`rpm_limit` 缺省时读环境变量 `LLM_RPM_LIMIT`（默认 `"0"`），负值被 `max(0, ...)` 归零；密钥池来自 `config.resolved_api_keys()`，**池为空时仍构造一个空密钥槽**，让无凭据环境可以实例化（测试与 Mock 场景依赖这一点）。

## 4. 核心流程精讲

```mermaid
flowchart TB
    entry(["chat / chat_report / 绑定客户端 chat"])
    payload["构造请求体：model、messages、temperature、max_tokens；有 tools 加 tool_choice=auto；thinking 非空加 thinking 字段"]
    budget{"attempt 达到上限？普通错误 max_retries，429 取 max(max_retries, 密钥数, 6)"}
    slot["_wait_for_rate_slot：Condition 内选 (wait_seconds, in_flight, total_assigned, index) 最小槽并原子预约"]
    send["urllib.request.urlopen POST，timeout=timeout_seconds"]
    ok["_parse_response：tool_calls、usage、计费"]
    httperr{"HTTPError 分类"}
    disable["401/403，或 400/429 且正文命中预算耗尽标记：置 disabled_reason，attempt 减一，换下一把密钥"]
    hard["其余 4xx（除 408/429）：立即抛 RuntimeError，不重试"]
    cool["429：Retry-After 截断到 1~90 秒，否则 5*2^(attempt-1) 封顶 45 秒，加 0.2~1.5 秒抖动，只冷却该密钥"]
    server["408/5xx 与网络异常：sleep min(2^attempt, 8) 后重试"]
    parseerr["响应结构异常（ValueError/TypeError/KeyError/IndexError/AttributeError）：立即抛 RuntimeError"]
    done(["返回 LLMResponse"])
    fail(["抛出 RuntimeError"])

    entry --> payload --> budget
    budget -->|"否"| slot --> send
    send -->|"2xx"| ok --> done
    send --> httperr
    httperr --> disable --> budget
    httperr --> hard --> fail
    httperr --> cool --> budget
    httperr --> server --> budget
    send --> parseerr --> fail
    budget -->|"是"| fail
```

`finally` 分支保证无论成败都 `in_flight -= 1` 并 `notify_all()`，唤醒等待同一条件变量的其他线程。[客户端源码](../../src/harness/llm/client.py)

## 5. 关键实现细节逐条剖析

### 5.1 请求构造与 thinking 参数

`_chat()` 把 `base_url.rstrip("/") + "/chat/completions"` 作为端点，请求体固定含 `model`、`messages`、`temperature`、`max_tokens`；`tools` 非空时追加 `tools` 与 `tool_choice="auto"`；`thinking` 非空时追加 `thinking={"type": thinking}`。`thinking == "enabled"` 时强制 `max_tokens = max(max_tokens, 16384)`——思考输出会挤占生成预算，太小的上限会让模型在发出工具调用前就被截断。

`chat_report()` 走 `_chat_report()`，三处收紧：不传 tools；`max_tokens = min(config.max_tokens, 4096)`；thinking 设为 `"disabled"`——**但模型为 `glm-5.3-flash` 时改传空字符串**，因为该网关拒绝 disabled thinking（源码注释明确记录）。这些收紧只作用于本次请求，不改 `config`，测试断言报告请求后 `config.thinking` 仍为 `"enabled"`。[客户端源码](../../src/harness/llm/client.py) · [报告请求测试](../../tests/test_llm_client.py)

### 5.2 `tool_calls` 解析与调用 ID 保真

`_parse_response()` 取 `data["choices"][0]["message"]`，逐个解析 `tool_calls`：`call_id` 来自原始 `id`，`name` 来自 `function.name`，二者原样保留——04 讲把观察写回 `tool_call_id` 时依赖这个 ID 配对。`arguments` 的解析有四级分支：

1. 字符串且 `json.loads` 成功、结果是 dict → 直接使用；
2. 字符串解析失败 → 先记 `{"__parse_error__": f"Malformed JSON arguments: {exc.msg} at pos {exc.pos}."}`，再尝试**唯一一种修复**：去掉首尾空白后以 `{` 开头、不以 `}` 结尾、且错误位置到达串尾（`exc.pos >= len(stripped)`），则补一个 `}` 重试，成功且为 dict 才采纳。这对应输出被 `max_tokens` 截断在最后一个花括号前的常见形态；
3. 本身就是 dict → 直接使用；
4. 其他类型（数组、数字、null 等）→ `{"__parse_error__": "Tool arguments must be a JSON object."}`。

解析错误不抛异常，而是作为特殊 arguments 传给控制器，由控制器生成「重新发出合法 JSON」的错误观察，让模型自行纠正。`raw_message` 保留原始消息字典，供上下文层做保真回放。[客户端源码](../../src/harness/llm/client.py) · [修复与错误测试](../../tests/test_llm_client.py)

### 5.3 缓存 Token 的两种字段与计费公式

网关usage有两种方言，解析顺序是 **DeepSeek 优先**：

```python
cached_tokens = raw_usage.get("prompt_cache_hit_tokens")
if cached_tokens is None:
    cached_tokens = prompt_details.get("cached_tokens")
cached_tokens = min(prompt_tokens, max(0, int(cached_tokens or 0)))
```

- DeepSeek 风格：顶层 `prompt_cache_hit_tokens`；
- OpenAI 风格：`prompt_tokens_details.cached_tokens`；
- 判据是 `is None` 而非真值，因此**显式的 `0` 被尊重**，不会错误回退到另一字段；
- 最后钳制到 `[0, prompt_tokens]`，防御网关返回越界值。

计费在 `_estimate_cost()`：

```python
uncached_prompt = max(0, prompt_tokens - cached_tokens)
cost = (
    (uncached_prompt / 1_000_000) * self.config.input_cost_per_1m_usd
    + (cached_tokens / 1_000_000) * self.config.cached_input_cost_per_1m_usd
    + (completion_tokens / 1_000_000) * self.config.output_cost_per_1m_usd
)
```

即「未缓存输入 × 普通输入价 + 缓存输入 × 缓存价 + 输出 × 输出价」，费率按每百万 Token 计。测试用例：费率 0.30/0.006/1.20，10,000 输入（8,000 缓存）+ 1,000 输出 → `0.001848` 美元。默认费率（0.27/0.07/1.10）下同样 Token 结构为 `0.0022` 美元。缓存价通常远低于普通输入价，这就是 04 讲全力维护前缀缓存的经济动因。`latency_ms` 用 `time.monotonic()` 差值取整毫秒。[客户端源码](../../src/harness/llm/client.py) · [计费测试](../../tests/test_llm_client.py)

### 5.4 密钥池：无绑定轮换与任务级强亲和

**无绑定路径**（直接 `client.chat()`）：`_wait_for_rate_slot(None)` 在全部健康槽中选 `(wait_seconds, in_flight, total_assigned, index)` 字典序最小者。`wait_seconds` 综合三件事：并发已满（`in_flight >= max_parallel`）返回 `inf`；否则取 `cooldown_until - now` 与 `rpm_wait(now)` 的较大者并不低于 0。`rpm_wait` 有两档：窗口内请求数已达 `rpm_limit` 时，等到最旧请求滑出 60 秒窗；未达上限时按 `60 / rpm_limit` 的间隔平滑节流。选中且等待为 0 时**原子预约**：追加时间戳、`in_flight += 1`、非绑定路径再 `total_assigned += 1`。测试断言两把密钥的请求头按 `first, second, first` 交替。

**绑定路径**（`with client.bind_key() as task:`）：`_assign_task()` 按 `(active_tasks, in_flight, total_assigned)` 最小分配，返回 `_PinnedLLMClient`。此后该任务的每次请求只在绑定槽上排队（`_pinned_index`），限流等待不溢出到空闲密钥——测试断言绑定任务在 RPM=2 时等待 30 秒也不换键。上下文退出时 `active_tasks -= 1`、`_active = False` 并 `notify_all()`；退出后再用绑定客户端会抛 `RuntimeError("The LLM key binding has already exited")`。

**唯一的重绑条件是硬熔断**：`_pinned_index()` 发现绑定槽 `disabled_reason` 非空时，重新 `_assign_task()` 并把旧槽 `active_tasks -= 1`，任务永久迁到新键。普通 429 只冷却原桶，不换键。这正是「网关缓存按 Key 隔离」下的缓存友好策略：换键等于重新支付整段长前缀的未缓存费用。[客户端源码](../../src/harness/llm/client.py) · [亲和测试](../../tests/test_llm_client.py) · [批跑入口](../../scripts/run_agent_batch.py)

### 5.5 从响应头学习限流参数

`_note_response_rate_limit()` 在成功响应与 HTTPError 上都会执行：

- `x-ratelimit-api_key-limit-max_parallel_requests` 为正整数时写入 `slot.max_parallel`；
- 仅当 `slot.rpm_limit == 0`（尚未配置）时，依次尝试 `x-ratelimit-api_key-limit-requests`、`x-litellm-key-rpm-limit`、`x-ratelimit-limit-requests`，取第一个正整数并打九折：`max(1, int(raw) * 9 // 10)`。测试里头值 `20` 学成 `18`，留 10% 余量避免贴着网关上限触发 429。

学习是**逐键独立**的：测试里第一把键学到 RPM 2、第二把学到 20，后续请求按各自桶排队，慢键只拖慢绑定它的任务。

### 5.6 重试矩阵：什么重试、什么不重试

`_chat()` 的两个上限：普通错误 `max_attempts = max(config.max_retries, 1)`（默认 3）；429 专用 `rate_limit_max_attempts = max(max_attempts, len(self._key_states), 6)`——限流是常态，至少给 6 次且不少于密钥数。

| 情形 | 行为 |
| --- | --- |
| `401`/`403`，或 `400`/`429` 且正文（casefold 后）命中 `_BUDGET_EXHAUSTED_MARKERS`（`budget has been exceeded`、`exceededbudget`、`insufficient_quota`、`quota exceeded`、`max budget`） | 置 `slot.disabled_reason`，`attempt -= 1` 后 `continue`：**硬熔断不消耗重试次数**，立即换键。全部键被禁用时 `_healthy_indices()` 抛 `RuntimeError("All LLM API keys are disabled (...)")`，详情对全部密钥脱敏。 |
| 其余 `4xx`（除 `408`、`429`） | 立即 `RuntimeError(detail)`，不重试——请求本身有问题，重试无意义。 |
| `429`（非预算耗尽） | `Retry-After` 头解析为 float 并钳制到 `[1.0, 90.0]`；缺失或非法则指数退避 `min(5.0 * 2**(attempt-1), 45.0)`；再加 `random.uniform(0.2, 1.5)` 抖动，写入**该键**的 `cooldown_until`。循环尾部不再 sleep，等待发生在下一轮 `_wait_for_rate_slot` 的条件变量上。 |
| `408`、`5xx` | 重试，尾部 `time.sleep(min(2**attempt, 8))`。 |
| `URLError`、`TimeoutError`、`ConnectionError`、`http.client.HTTPException`（含 `RemoteDisconnected`） | 同上重试，错误文本先脱敏。 |
| `ValueError`、`TypeError`、`KeyError`、`IndexError`、`AttributeError` | 立即 `RuntimeError("Invalid LLM gateway request or response: ...")`——请求构造或响应结构损坏属于代码/协议错误，重试不会自愈。 |

HTTPError 的正文只在 `400 <= code < 500` 时读取（`errors="replace"` 解码），诊断读取自身失败会被吞掉以保留原始 HTTP 错误，`finally` 里 `exc.close()`。[客户端源码](../../src/harness/llm/client.py) · [重试测试](../../tests/test_llm_client.py)

### 5.7 密钥脱敏的三个出口

所有面向异常文本的出口都经 `redact_api_keys(message, self._api_keys)`（01 讲：按长度降序、`re.escape` 后正则替换为 `[redacted]`，长键优先防止前缀残留）：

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

- **强亲和优先于负载均衡。** 无绑定路径按等待时间选键，绑定路径却宁可在原桶等 30 秒也不换空闲键。原因是网关按 Key 隔离前缀缓存，换键的隐性成本（整段历史重新按未缓存计费）远高于排队等待。只有硬熔断才重绑，用一次缓存预热换任务存活。
- **硬熔断与软限流是两条路径。** 401/403/预算耗尽 → 永久禁用该键且 `attempt -= 1` 不耗重试；普通 429 → 临时冷却且计入更宽的 429 专用上限。把两者混为一谈会导致要么浪费重试次数在死键上，要么把限流误判成死键。
- **429 的等待在条件变量上，不在 `time.sleep`。** 冷却写入 `cooldown_until` 后由 `_wait_for_rate_slot` 统一等待，`notify_all()` 让并发任务在容量释放时立刻苏醒；测试通过替换 `_rate_condition.wait` 精确断言等待时长（如 `Retry-After: 7` + 抖动 0.5 → 7.5 秒）。尾部 `sleep(min(2**attempt, 8))` 只用于非限流错误。
- **截断修复只做一种、且条件苛刻。** 只补末尾 `}`，且要求错误位置到达串尾；`'{"a":1,'`、嵌套缺尾等形态一律落入 `__parse_error__`。过度修复会掩盖模型的真实错误，把修复面收窄到「输出截断」这一高置信形态是有意取舍。
- **结构异常不重试。** `KeyError`/`TypeError` 等被归为「Invalid LLM gateway request or response」立即抛出，与网络错误区分开。若网关返回非预期结构，重试只会重复失败并浪费预算。
- **空密钥池也能构造客户端。** `self._api_keys or ("",)` 保证至少一个槽，Mock 与无凭据测试不需要假密钥；真实请求会带空 Bearer 头被网关拒绝，错误信息照常脱敏。
- **`chat_report` 的 GLM 例外是硬编码的模型名。** `model != "glm-5.3-flash"` 才传 disabled thinking。换网关或模型时要记得这处特判，否则报告请求可能收到 400；它也是「兼容性逐项验证」而非假设所有网关同构的例证。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`client.py`](../../src/harness/llm/client.py)：`LLMResponse` → `LLMClient` → `MockLLMClient` | 控制器依赖的最小接口是什么？测试替身记录了什么？ |
| 2 | `_chat()` → `_parse_response()` → `_estimate_cost()` | 请求体有哪些条件字段？arguments 四级分支与缓存字段优先级在哪？ |
| 3 | `_KeySlot` → `_wait_for_rate_slot()` → `bind_key()` → `_pinned_index()` | 预约为什么必须在 Condition 内原子完成？重绑的唯一触发条件是什么？ |
| 4 | `_chat()` 的 except 分支 → `_note_response_rate_limit()` → `_parse_retry_after()` | 哪些错误消耗重试、哪些不消耗？RPM 九折在哪一行？ |
| 5 | [`test_llm_client.py`](../../tests/test_llm_client.py)：`test_api_key_pool_rotates_request_headers` → `test_pinned_rpm_wait_does_not_spill_to_an_idle_key` → `test_pinned_hard_failure_disables_one_key_and_permanently_rebinds` → `test_all_keys_disabled_error_redacts_every_key` | 轮换、亲和、熔断、脱敏各自的可观察断言是什么？ |

从仓库根目录使用已安装项目的 `.venv`。测试全部 mock 掉 `urlopen`，不发真实网络请求，无需模型凭据。

```bash
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_llm_client.py -q
.venv/bin/python -B -c '
from harness.config import LLMConfig
from harness.llm.client import OpenAICompatibleClient
client = OpenAICompatibleClient(LLMConfig())
reply = {"choices": [{"message": {"content": "ok"}}],
         "usage": {"prompt_tokens": 10000, "completion_tokens": 1000, "prompt_cache_hit_tokens": 8000}}
print(client._parse_response(reply, 0).usage.to_dict())
'
```

第一条运行全部 27 个用例（含 24 个子测试），覆盖协议、限流、重试、脱敏与计费；第二条离线调用 `_parse_response`，观察默认费率下 `cached_tokens=8000` 与 `cost_usd=0.0022`。把 `prompt_cache_hit_tokens` 换成 `"prompt_tokens_details": {"cached_tokens": 8000}` 可验证 OpenAI 方言得到相同结果。两条命令均已实际运行通过。

### 思考题

1. 绑定任务在第 3 步收到 `429 ExceededBudget`，池里还有另一把健康密钥。这次请求消耗重试次数吗？任务后续请求用哪把键？如果收到的是普通 `429 Retry-After: 7` 呢？

   <details>
   <summary>参考思路</summary>

   预算耗尽命中 `_BUDGET_EXHAUSTED_MARKERS`，该键被置 `disabled_reason`，`attempt -= 1` 不消耗重试；`_pinned_index()` 发现绑定槽被禁用，永久重绑到健康键。普通 429 只把 `cooldown_until` 设为当前时刻 + 7 秒 + 抖动，任务仍在原键排队等待，不换键——因为换键会丢失该键上的前缀缓存。

   </details>

2. 网关返回 `usage = {"prompt_tokens": 1000, "prompt_cache_hit_tokens": 0, "prompt_tokens_details": {"cached_tokens": 900}}`，解析出的 `cached_tokens` 是多少？为什么不是 900？

   <details>
   <summary>参考思路</summary>

   是 0。回退判据是 `cached_tokens is None`，显式的 0 不是 None，因此 DeepSeek 字段优先且被尊重，不会落到 OpenAI 字段。这防止「网关明确报告零命中」被另一字段的陈旧值覆盖。最后还有 `min(prompt_tokens, max(0, ...))` 钳制兜底。

   </details>

3. 两把密钥，第一把从响应头学到 RPM 2，第二把学到 RPM 20。一个绑定在第一把键上的任务和一个无绑定调用同时发请求，谁会等待？无绑定调用会选哪把键？

   <details>
   <summary>参考思路</summary>

   绑定任务只能在第一把键的桶里按 `60/2=30` 秒间隔排队，即使第二把键空闲也不溢出（`test_pinned_rpm_wait_does_not_spill_to_an_idle_key`）。无绑定调用在全部健康槽中选 `(wait_seconds, in_flight, total_assigned, index)` 最小者，第二把键等待为 0 时直接选它。限流学习逐键独立，慢键只拖慢绑定它的任务。

   </details>

---

上一讲：[02 · 事件流与可观测性](02-events.md) / 下一讲：[04 · 上下文工程](04-context.md)
