# 04 · 上下文工程
[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

`ContextManager` 决定每次模型请求「带什么历史」。它维护一条追加式消息序列：静态系统提示 → 初始任务 → 逐步追加的 assistant/tool 轨迹，默认**不改写任何旧消息**，让支持前缀缓存的网关可以反复复用同一段前缀。滑动观察遮蔽是可选的历史策略，语义压缩是可选的超长安全阀——两者默认都关闭。[上下文管理源码](../../src/harness/context/manager.py)

上游是 01 讲的 `ContextConfig`、02 讲的 `Observation` 类型与 03 讲的 `LLMResponse`（含 `raw_message`）；下游是 08 讲控制器（每步调用 `should_compact()` 与 `build_messages()`）与只读 Explorer（自建独立 `ContextManager`）。读完本讲，应能回答：`build_messages()` 在什么条件下改写输出、遮蔽为什么可能缩短可复用前缀、`should_compact()` 的六个条件各防什么事故、压缩摘要如何生成与校验、为什么摘要变短仍可能增加费用。

## 2. 文件地图

| 文件 | 行数约数 | 核心类型/函数 | 职责 |
| --- | --- | --- | --- |
| [`src/harness/context/manager.py`](../../src/harness/context/manager.py) | 245 | `DEFAULT_SYSTEM_PROMPT`、`COMPACTION_SECTIONS`、`RETAINED_TURNS`、`ContextManager` | 消息布局、保真回放、观察遮蔽、压缩判定与写回。 |
| [`src/harness/context/__init__.py`](../../src/harness/context/__init__.py) | 5 | `__all__` 重导出 | 只暴露 `ContextManager`。 |
| [`tests/test_context_and_events.py`](../../tests/test_context_and_events.py) | 175 | 遮蔽、回放保真、arguments 修复序列化等 5 个上下文用例 | 验证非破坏性与前缀稳定。 |
| [`tests/test_fix_regressions.py`](../../tests/test_fix_regressions.py) | — | `test_default_context_replays_entire_prefix_and_allows_legacy_masking`、`test_context_compacts_completed_tool_turns_and_preserves_prefix`、`test_compaction_cooldown_prevents_consecutive_thrashing`、`test_compaction_rejects_negligible_savings` | 把 Week 3 实验结论固化成回归断言。 |

## 3. 核心数据结构与接口契约

### 配置与常量

`ContextConfig` 默认值（详见 01 讲字段表）：`keep_recent_observations=0`、`mask_threshold_chars=3000`、`compaction_trigger_tokens=65_000`、`repo_map_max_tokens=1500`、`auto_compact=False`。模块级常量：[上下文管理源码](../../src/harness/context/manager.py) · [配置源码](../../src/harness/config.py)

| 常量 | 值 | 用途 |
| --- | --- | --- |
| `DEFAULT_SYSTEM_PROMPT` | 固定英文指令文本 | 静态系统提示，不含时间戳/步数等可变内容；控制器有 `get_repo_map` 时追加指引，Explorer 工具模式插入调用指引。若直接注入 `context`，沿用它已有的提示。 |
| `COMPACTION_SECTIONS` | 有序 4 键：`key_files_and_symbols`、`working_tree_diff`、`failed_attempts`、`verification_boundaries` | 压缩摘要的强制结构，标题分别为「Key files, symbols and exact line numbers」「Working tree diff summary」「Failed attempts」「Remaining verification boundaries」。 |
| `RETAINED_TURNS` | `6` | 压缩时保留最近 6 个 assistant 轮次原文，也是压缩冷却的轮次间隔。 |

### `ContextManager` 方法表

构造签名 `ContextManager(system_prompt=DEFAULT_SYSTEM_PROMPT, config=None)`，`config` 缺省用 `ContextConfig()`。内部状态：`_messages` 初始只含 system 消息；`_assistant_turns_total=0`；`_last_compaction_size=0`；`_last_compaction_turn=-RETAINED_TURNS`（即 -6，让首次压缩不受冷却限制）。

| 方法 | 行为 |
| --- | --- |
| `add_user_message(content)` | 追加 user 消息（任务、纠偏提示都走这里）。 |
| `add_assistant_response(response)` | 轮次计数 +1；优先从 `raw_message` 构造保真回放消息，否则构造标准消息。 |
| `add_observation(obs)` | 追加 `{"role": "tool", "tool_call_id": obs.call_id, "name": obs.tool, "content": obs.content}`。 |
| `build_messages()` | 返回发送用消息副本；默认全前缀，可选遮蔽。 |
| `_retained_turn_start()` | 查找保留段起点，无旧轮次返回 `None`。 |
| `should_compact(tools)` | 六条件判定是否触发压缩。 |
| `estimated_request_tokens(tools)` | `(消息字节 + 工具字节 + 3) // 4` 的估算。 |
| `compaction_messages(patch)` | 构造独立的摘要请求（system + user 两条）。 |
| `compact(response)` | 校验摘要、写回、更新冷却基准；任何校验失败抛 `ValueError` 且不改历史。 |
| `defer_compaction()` | 把当前规模与轮次记为冷却基准，推迟压缩。 |
| `raw_messages`（属性） | 返回内部列表的浅拷贝，供审计。 |

## 4. 核心流程精讲

```mermaid
flowchart TB
    step(["步首费用检查通过"])
    should{"should_compact(tool_schemas)？六条件全过"}
    sumreq["compaction_messages(runtime.git_diff())：旧段 JSON 截断 120K 字符 + diff 截断 12K"]
    sumllm["llm.chat(messages)，无工具"]
    valid{"finish_reason 非 length 且无 tool_calls？compact() 四段校验、5000 字符预算、净缩减门禁全过？"}
    write["写回：system + task + 摘要 user 消息 + 最近 6 轮原文；defer_compaction 更新基准"]
    defer["defer_compaction()：历史原样保留，发 ERROR 事件 phase=compaction"]
    compactevt["发 COMPACTION 事件：summary 与前后估算 Token"]
    build["build_messages()：默认逐条浅拷贝，全前缀"]
    chat["llm.chat(messages, tools)"]
    replay["add_assistant_response：保真回放清洗后的 raw_message"]
    obs["add_observation：tool_call_id 配对写回"]
    next(["下一步"])

    step --> should
    should -->|"是"| sumreq --> sumllm --> valid
    sumreq -.->|"可捕获异常"| defer
    sumllm -.->|"可捕获异常"| defer
    valid -->|"是"| write --> compactevt --> budget{"累计摘要费用后达到上限？"}
    valid -->|"否"| defer --> budget
    budget -->|"是"| stopped["budget_exceeded"]
    budget -->|"否"| build
    should -->|"否"| build
    build --> chat --> replay --> decision{"主响应后继续执行工具？"}
    decision -->|"是"| obs --> next
    decision -->|"否"| other["纠偏或结束"]
```

摘要请求的 usage 由控制器累加进运行总量——压缩不是免费的，它的成本被显式记账。[控制器 `_compact_context`](../../src/harness/agent/controller.py) · [上下文管理源码](../../src/harness/context/manager.py)

## 5. 关键实现细节逐条剖析

### 5.1 静态到动态的消息布局

主循环按位置约定组织历史：索引 0 是系统提示（永不注入时间戳或步数），索引 1 是初始任务（控制器可拼入静态 RepoMap 和状态为 `ok` 的 Preflight 报告），其后包括 assistant、tool、纠偏 user 消息和可能写入的摘要。`ContextManager` 不校验前两条的角色，直接调用时须先添加任务。工具 schema 由控制器在循环前生成一次并保持顺序。改写早期消息会缩短连续相同的前缀，实际命中与计费由网关决定。[上下文管理源码](../../src/harness/context/manager.py) · [控制器源码](../../src/harness/agent/controller.py)

### 5.2 保真回放：`add_assistant_response` 的清洗规则

`raw_message` 非空时（真实网关响应），只保留四个标准回放字段：`role`、`content`、`tool_calls`、`reasoning_content`（thinking 模型的推理内容），丢弃 `provider_specific_fields`、`annotations` 等网关私有扩展——它们会造成回放膨胀甚至 HTTP 400。过滤只作用于顶层，丢弃值为 `None` 的键。缺少 `role` 才补 `"assistant"`，已有角色不纠正。缺少 `content` 才回退 `response.content or ""`，原始空串会保留。非空原始消息缺 `tool_calls` 时不会从解析结果补齐调用列表；原始消息为 `{}` 才走标准构造路径。

`tool_calls` 的 arguments 逐个规范化，规则与 03 讲的解析器配对：

1. 字符串且 `json.loads` 成功为 dict → **原样保留字符串**，连空白与转义都不动（测试断言 `.encode()` 逐字节相等），避免重序列化改写前缀；
2. 字符串解析失败（捕获 `ValueError`、`RecursionError`）或结果非 dict、或 arguments 根本不是 str/dict → 取 `response.tool_calls[index].arguments`（解析器已修复或标记 `__parse_error__` 的版本）；仍不是 dict 就用 `{"__parse_error__": "Malformed JSON arguments"}`；
3. dict → `json.dumps(arguments, ensure_ascii=False)` 序列化。

回退按列表下标配对，不查 `call_id`。原始参数缺失时，03 讲解析器通常已生成 `{}`，回放为 `"{}"`。若同位置连解析结果都没有，才使用默认错误字典。清洗仅处理参数，假设每个调用及 `function` 结构可转换，畸形容器仍可能抛错。每个回放 call 都是 `{**raw_call, "function": function}` 新字典，`raw_message` 本身不被修改（测试用 `deepcopy` 前后相等断言）。无 `raw_message` 时（如 `MockLLMClient`）构造标准 `id/type/function` 结构。[上下文管理源码](../../src/harness/context/manager.py) · [回放测试](../../tests/test_context_and_events.py)

### 5.3 观察遮蔽：非破坏性，但默认关闭

`build_messages()` 的第一分支：`auto_compact` 为真或 `keep_recent_observations <= 0` 时，返回 `[dict(message) for message in self._messages]`——逐条浅拷贝的全前缀。否则进入遮蔽路径：

- 候选集是除最近 `keep` 条外的全部 tool 消息（`tool_indices[:-keep]`）；
- `edit_file` 与 `git_status_diff` **永不遮蔽**（`never_mask`）——编辑结果与工作树状态是后续决策的关键证据；
- 其余候选仅当 `len(content) > mask_threshold_chars` 才替换为占位文本：

```python
masked["content"] = (
    f"[Observation masked: {tool_name} returned {orig_len} chars. "
    f"Preview: {first_line!r}. Re-run tool if full details are needed.]"
)
```

`first_line` 取首行前 100 字符，`!r` 保留可见的引号与转义。最近 N 条按全部工具消息计数，豁免项也占位置。长度等于阈值时不遮蔽，低阈值下占位文本甚至可能更长。只有符合条件的旧观察第一次移出窗口时才发生该处改写。

**复制深度不同。** `raw_messages` 只复制列表，改其中的消息字典会影响历史。`build_messages()` 还逐条复制字典，但嵌套的 `tool_calls` 仍共享。遮蔽只替换副本的顶层 `content`，成功压缩则确实替换内部历史。[上下文管理源码](../../src/harness/context/manager.py)

### 5.4 Token 估算：字节除以 4

`_message_bytes()` 是 `len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))`；`estimated_request_tokens(tools) = (消息字节 + 工具 schema 字节 + 3) // 4`。估算读取内部历史，不走遮蔽渲染。即便没有工具，`[]` 也占两字节。实际客户端使用默认 `json.dumps(payload)`，非 ASCII 字符可能被转义，请求还有模型名等外层字段。字节估值与模型分词数没有固定换算方向，不能仅凭中文字符数判断高估或低估。[上下文管理源码](../../src/harness/context/manager.py)

### 5.5 `should_compact()`：六个条件缺一不可

设 `threshold_bytes = compaction_trigger_tokens * 4`，`start = _retained_turn_start()`（索引 ≥2 的 assistant 消息中倒数第 6 个的位置；不足 7 个 assistant 轮次时为 None）：

| # | 条件 | 防什么 |
| --- | --- | --- |
| 1 | `config.auto_compact` 为真 | 默认不压缩，`--with-compaction` 显式开启。 |
| 2 | `start is not None` | 没有可压缩的旧段（最近 6 轮之外无历史）就不压。 |
| 3 | `_assistant_turns_total - _last_compaction_turn >= RETAINED_TURNS` | **6 轮冷却**：距上次压缩或推迟至少新增 6 轮，防连续抖动。 |
| 4 | `older_bytes >= max(1024, threshold_bytes // 6)` | 旧段本身太小压不出收益；保留轮次自己就超阈值时不再空转。 |
| 5 | `estimated_request_tokens(tools) >= compaction_trigger_tokens` | 估算请求规模达到安全阀。 |
| 6 | `history_size >= _last_compaction_size + max(512, threshold_bytes // 8)` | **增长节流**：较上次基准至少增长约 1/8 阈值字节，防止每步都触发。 |

`history_size` 和 `older_bytes` 分别由 `_message_bytes()` 度量完整历史和 `messages[2:start]`。默认阈值换算为 260,000 字节，旧段至少 43,333 字节，历史至少比基准增长 32,500 字节。工具声明只影响条件 5，不能靠扩充工具列表绕过旧段或增长要求。`solve --compaction-tokens` 接受任意整数，零或负数也不会取消 1024 和 512 字节的下限。

**按 assistant 切片。** 正常主循环第 7 次回复加入后，第 8 步开始才可能首次压缩。一个回复内的多个工具调用只算一轮，切点不验证每个调用是否收到观察。保留段从倒数第 6 条 assistant 开始，紧挨在它之前的纠偏 user 消息属于旧段。下次压缩时，上一次摘要也在旧段内。累计轮次不会因重写历史归零。

条件 3 与 6 的基准由 `defer_compaction()` 更新——**推迟也算一次冷却事件**，失败后不会立刻重试。这组条件是 FIX-023「连续 19 步压缩抖动」事故的直接修复。[上下文管理源码](../../src/harness/context/manager.py) · [Week 3 台账 FIX-023](../week3-fix.md#fix-023)

### 5.6 摘要请求：`compaction_messages(patch)`

独立的两条消息，不复用主对话：system 要求「只返回一个 JSON 对象，四个键、非空字符串值、每段少于 900 字符；保留精确路径/符号/行号；区分事实与假设；无证据处写 'None recorded'」；user 依次拼入原始任务（`messages[1]`）、当前工作树 diff 摘录、旧段历史 JSON。两段摘录都用 [`truncate_head_tail`](../../src/harness/runtime/base.py)：历史 `max_chars=120_000`、diff `max_chars=12_000`，按 30% 头 + 70% 尾保留（尾部优先，StackTrace 通常在底部）。截断标记另计长度，历史摘录可能已不是完整 JSON。旧段仅含 `messages[2:start]`，其中可能有 `reasoning_content`。系统提示与最近 6 轮不在旧段中，初始任务则单独完整发送，未设截断上限。无可压缩旧段时直接抛 `ValueError`。[上下文管理源码](../../src/harness/context/manager.py)

### 5.7 写回：`compact(response)` 的四道门禁

1. **解析文本。** 先 `strip()`，只剥离首行为三个反引号或紧跟小写 `json` 的三个反引号、以 LF 换行且末尾为三个反引号的外层围栏。其他文本直接交给 `json.loads()`，非法 JSON 抛 `JSONDecodeError`（`ValueError` 子类）。
2. **验证四段。** 顶层必须为字典，四个指定键均为去空白后非空的字符串。额外键被忽略，按 `COMPACTION_SECTIONS` 定义顺序拼接标题与内容。单段少于 900 字符只是提示要求。
3. **验证大小与切点。** 格式化摘要含标题和换行，`len(summary) > 5000` 才拒绝，恰好 5000 可以进入下一关。重新求保留起点，若不存在则抛 `ValueError("No older turns are available to compact")`。`compact()` 自身不调用 `should_compact()`，直接调用可绕过开关、阈值与冷却。
4. **比较整段历史的净节省。** 候选由 `messages[:2]`、一条以 `[Summary of older turns]\n` 开头的 user 消息和 `messages[start:]` 组成。`saved_bytes` 是整个旧列表与新列表 JSON 字节数之差，已计入摘要前缀与消息包装。要求 `saved_bytes >= max(512, older_bytes // 4)`，恰好等于下限也通过。

通过后才替换 `_messages`，按**压缩后**的规模调用 `defer_compaction()`，返回不含 user 前缀的格式化摘要。直接校验失败不改历史或冷却基准。控制器另有两层处理。

- `_compact_context()` 在 `try` 内读取差异、构造摘要请求、调用无工具的 `chat()`，先保存 `usage`，再拒绝 `finish_reason == "length"` 或非空工具调用。捕获 `RuntimeError`、`OSError`、`ValueError` 时，按未压缩历史更新冷却，发 `ERROR(phase="compaction")`。成功发 `COMPACTION`，含摘要和前后估算值。调用前的 `before` 估算和两个分支的事件发布不在该 `try` 的保护范围内。
- 已取得的 `usage` 即使摘要被拒也计入总量，未取得响应则为 `None`。费用达到上限时在同一步停止，可能没有主请求。摘要调用不单独增加步号，也不计入 `_assistant_turns_total`。[上下文管理源码](../../src/harness/context/manager.py) · [控制器源码](../../src/harness/agent/controller.py)

## 6. 与项目实验/演进的关联

以下数据来自历史实验，解读时要区分开关、实际触发次数与写回后的成本。

- **Week 2 · 60K 压缩零触发（FIX-019）**：消融的 compaction 组阈值 60K，30 条轨迹 `compactions = 0`；由于 `--with-compaction` 同时关闭遮蔽，该组实际是「关遮蔽且从未压缩」的纯膨胀上下文：缓存命中率 66.8% → 95.9%，总输入 5.61M → 8.66M（+54%），`loop_detected` 1 → 6，Pass@1 反跌至 15/30。结论：开关生效不等于机制触发，阈值必须对照真实上下文峰值校准。[修复台账 FIX-019](../../fix.md#fix-019) · [学习笔记](../../learn.md)
- **Week 3 Day 2 · 18K 规则压缩证伪**：把阈值降到 18K 后真实触发了 12 次压缩，结果仅 10/30，5 次循环、6 份空补丁——规则摘要抹掉了已读代码与失败尝试，模型被迫重复定位。破坏性规则压缩被正式证伪。[学习笔记](../../learn.md) · [修复台账 FIX-019](../../fix.md#fix-019)
- **Week 3 Day 3 · 单因子全前缀（FIX-021）**：固定 Thinking，只把 `HARNESS_KEEP_RECENT_OBSERVATIONS` 从 16 改 0。缓存命中率 84.00% → 97.68%，总输入 22.46M → 27.25M，**未缓存输入 3.59M → 0.63M**，费用 ¥12.43 → ¥8.02（−35.5%），Pass@1 22/30、去噪 21/26。全前缀用更长的历史换更低的未缓存输入，在 10× 缓存价差下净收益为正。默认 `keep=0` 由此确立。[Week 3 台账 FIX-021](../week3-fix.md#fix-021) · [学习笔记](../../learn.md)
- **Week 3 Day 4 · 45K 语义压缩抖动（FIX-023）**：45K 阈值组 19/30，11 题触发 30 次压缩；`scikit-learn-25102` 单题压缩 19 次，第 13 步仅省 261 Token（53,295 → 53,034）却打穿 KV Cache，命中率跌至 34.1%，从 PASS 退化为 FAIL。修复即 5.5/5.7 节的 6 轮冷却、增长节流、旧段约四分之一的净缩减下限与 65K 默认安全阀；定向复跑该题压缩 19 → 2 次、缓存 34.1% → 84.8%，与 `django-13794` 双双恢复 PASS。[Week 3 台账 FIX-023](../week3-fix.md#fix-023)
- **Week 4 · 安全阀定位验证**：V0.3（Thinking + 按需 RepoMap + 65K 安全阀）50 题 41/50、缓存 95.76%、¥14.56；V0.4 加 Preflight 后 44/50、缓存 95.26%。FIX-008 记录 50 题中 9~10 题安全触发压缩而整体缓存稳定——压缩从「常规手段」正式退居「超长兜底」。[架构与基准报告](../architecture-and-benchmark-report.md) · [修复台账 FIX-008](../../fix.md#fix-008)

## 7. 关键设计取舍与常见坑

- **遮蔽与压缩互斥。** `auto_compact=True` 即使尚未触发压缩，也会关闭遮蔽。比较两组实验时要同时核对 `COMPACTION` 数、带 `phase="compaction"` 的错误数和缓存命中量。
- **冷却有两个计量单位。** 若第 8 步开始时推迟，且每步得到一条主回复，最早第 14 步开始才满足新增 6 轮的条件，届时仍需满足字节增长要求。
- **节省字节不能保证节省费用。** 摘要请求本身计费，写回还可能改变缓存前缀。运行成本应同时核对普通输入、缓存输入和输出。
- **可回放的参数仍可能不可执行。** `__parse_error__` 可被编码成合法 JSON 对象，控制器识别后会生成错误观察并跳过工具执行。
- **摘要请求走 `chat()` 而非 `chat_report()`。** 控制器用无工具的 `chat()` 发摘要请求，thinking 配置沿用主请求；`finish_reason="length"` 或带 tool_calls 一律拒绝。摘要质量门禁（四段、900 字符提示约束、5000 字符硬预算）宁可推迟也不接受残缺摘要。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`manager.py`](../../src/harness/context/manager.py)：`__init__` → `add_assistant_response` → `add_observation` | 消息布局三段式在哪确立？回放清洗保留哪四个字段？ |
| 2 | `build_messages()` → `_retained_turn_start()` | 全前缀分支的条件是什么？遮蔽候选集与豁免名单怎么算？ |
| 3 | `should_compact()` → `estimated_request_tokens()` → `defer_compaction()` | 六个条件各对应哪次实验事故？冷却基准何时更新？ |
| 4 | `compaction_messages()` → `compact()` | 摘要请求为何独立？四道门禁的顺序为什么重要？ |
| 5 | [`controller.py`](../../src/harness/agent/controller.py) `_compact_context()` → [`test_fix_regressions.py`](../../tests/test_fix_regressions.py) 的四个上下文回归测试 | 失败路径发什么事件？「保留前缀」「冷却」「净缩减」分别被哪些断言固化？ |

从仓库根目录使用已安装项目的 `.venv`。需安装 `dev` 依赖。以下命令只选择内存测试，关闭 pytest 插件自动加载、缓存和输出捕获。

```bash
env -i PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -IB -m pytest -p no:cacheprovider -p no:logging -s -q tests/test_context_and_events.py -k "mask or tool_call_replay"
env -i PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -IB -m pytest -p no:cacheprovider -p no:logging -s -q tests/test_fix_regressions.py -k "compaction or context_compacts or default_context"
env -i .venv/bin/python -IB -c '
import json
from harness.context.manager import COMPACTION_SECTIONS
from harness.config import ContextConfig
from harness.context.manager import ContextManager
from harness.events.schema import Observation, ToolCallRequest
from harness.llm.client import LLMResponse
ctx = ContextManager(config=ContextConfig(auto_compact=True, compaction_trigger_tokens=1000))
ctx.add_user_message("fix")
for i in range(8):
    ctx.add_assistant_response(LLMResponse(tool_calls=[ToolCallRequest(str(i), "run_command", {"command": f"c{i}"})]))
    ctx.add_observation(Observation("run_command", "ok", "x" * 2000, call_id=str(i)))
before = ctx.build_messages()
assert ctx.should_compact([])
try:
    ctx.compact("{}")
except ValueError:
    assert ctx.build_messages() == before and ctx.should_compact([])
else:
    raise AssertionError("invalid summary accepted")
summary = ctx.compact(json.dumps({key: "demo" for key in COMPACTION_SECTIONS}))
after = ctx.build_messages()
assert after[:2] == before[:2] and after[3:] == before[-12:]
assert after[2]["content"] == "[Summary of older turns]\n" + summary
assert not ctx.should_compact([])
print(len(before), len(after))
'
```

第一条选择 5 个遮蔽与回放用例。第二条选择默认前缀、摘要成功与缺段失败、冷却和净缩减，共 5 项。第三条先拒绝空对象，再将 8 轮中的最早 2 轮替换成一条摘要，验证前两条和末尾 12 条不变，输出 `18 15`。

### 思考题

1. `keep_recent_observations=2`、`mask_threshold_chars=50`，先后追加 4 条 120 字符的 `view_file` 观察。`build_messages()` 输出里哪几条被遮蔽？下一步再追加一条观察后，被遮蔽的集合怎么变？这对缓存意味着什么？

   <details>
   <summary>参考思路</summary>

   前 2 条被遮蔽（`tool_indices[:-2]`），后 2 条保留；第 5 条加入后遮蔽集合变为前 3 条——第 3 条从全文变成占位文本。发送前缀在第 3 条位置发生变化，该点之后无法继续复用上一次请求的相同前缀。这就是滑窗「每步改写一处旧消息」的缓存代价，`test_observation_masking_preserves_recent_and_prefix` 断言了遮蔽分布，FIX-021 量化了缓存后果。

   </details>

2. 开启 `auto_compact`、阈值 1000，但最近 6 轮本身就占 5000 估算 Token，更早的历史只有 300 字节。`should_compact()` 返回什么？哪个条件拦下了它？

   <details>
   <summary>参考思路</summary>

   返回 False。`threshold_bytes = 4000`，条件 4 要求旧段 `older_bytes >= max(1024, 4000 // 6) = 1024`，300 字节不达标。可压缩的旧段太小，压了也省不出空间，反而改写前缀——这正是 FIX-023 中「保留轮次自己接近阈值导致每步空转」的防御之一，配合 6 轮冷却与增长节流共同消除抖动。

   </details>

3. 摘要模型返回了结构完整的四段 JSON，但旧段 4000 字节、新序列只省了 300 字节。`compact()` 会写回吗？控制器随后做什么？

   <details>
   <summary>参考思路</summary>

   不写回。净缩减门禁要求 `saved_bytes >= max(512, 4000 // 4) = 1000`，300 不达标，抛 `ValueError("...meaningfully shorten...")`，`_messages` 保持原样。控制器捕获后 `defer_compaction()` 更新冷却基准，并发 `ERROR` 事件（`phase="compaction"`）；至少新增 6 轮主回复且满足增长条件后才可能重试。历史完整性优先于压缩收益。

   </details>

---

上一讲：[03 · LLM 网关](03-llm-client.md) / 下一讲：[05 · 执行运行时与沙箱池](05-runtime-and-pool.md)
