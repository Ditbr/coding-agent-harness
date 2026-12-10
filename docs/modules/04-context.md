# 04 · 上下文工程

[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

`ContextManager` 决定每次模型请求「带什么历史」。它维护一条追加式消息序列：静态系统提示 → 初始任务 → 逐步追加的 assistant/tool 轨迹，默认**不改写任何旧消息**，让支持前缀缓存的网关可以反复复用同一段前缀。滑动观察遮蔽是可选的历史策略，语义压缩是可选的超长安全阀——两者默认都关闭。这个模块的每一个默认值背后都有一组 30 题对照实验。[上下文管理源码](../../src/harness/context/manager.py)

上游是 01 讲的 `ContextConfig`、02 讲的 `Observation` 类型与 03 讲的 `LLMResponse`（含 `raw_message`）；下游是 08 讲控制器（每步调用 `should_compact()` 与 `build_messages()`）与只读 Explorer（自建独立 `ContextManager`）。读完本讲，应能回答：`build_messages()` 在什么条件下改写输出、遮蔽为什么即使非破坏性也会打穿缓存、`should_compact()` 的六个条件各防什么事故、压缩摘要如何生成与校验、写回时如何保证「只赚不赔」。

## 2. 文件地图

| 文件 | 行数约数 | 核心类型/函数 | 职责 |
| --- | --- | --- | --- |
| [`src/harness/context/manager.py`](../../src/harness/context/manager.py) | 245 | `DEFAULT_SYSTEM_PROMPT`、`COMPACTION_SECTIONS`、`RETAINED_TURNS`、`ContextManager` | 消息布局、保真回放、观察遮蔽、压缩判定与写回。 |
| [`src/harness/context/__init__.py`](../../src/harness/context/__init__.py) | 5 | `__all__` 重导出 | 只暴露 `ContextManager`。 |
| [`tests/test_context_and_events.py`](../../tests/test_context_and_events.py) | 175 | 遮蔽、回放保真、arguments 修复序列化等 6 个上下文用例 | 验证非破坏性与前缀稳定。 |
| [`tests/test_fix_regressions.py`](../../tests/test_fix_regressions.py) | — | `test_default_context_replays_entire_prefix_and_allows_legacy_masking`、`test_context_compacts_completed_tool_turns_and_preserves_prefix`、`test_compaction_cooldown_prevents_consecutive_thrashing`、`test_compaction_rejects_negligible_savings` | 把 Week 3 实验结论固化成回归断言。 |

## 3. 核心数据结构与接口契约

### 配置与常量

`ContextConfig` 默认值（详见 01 讲字段表）：`keep_recent_observations=0`、`mask_threshold_chars=3000`、`compaction_trigger_tokens=65_000`、`repo_map_max_tokens=1500`、`auto_compact=False`。模块级常量：[上下文管理源码](../../src/harness/context/manager.py) · [配置源码](../../src/harness/config.py)

| 常量 | 值 | 用途 |
| --- | --- | --- |
| `DEFAULT_SYSTEM_PROMPT` | 固定英文指令文本 | 静态系统提示，不含时间戳/步数等可变内容；控制器可按需追加 RepoMap/Explorer 指引，但只在构造时发生一次。 |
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
| `should_compact(tools)` | 六条件判定是否触发压缩。 |
| `estimated_request_tokens(tools)` | `(消息字节 + 工具字节 + 3) // 4` 的估算。 |
| `compaction_messages(patch)` | 构造独立的摘要请求（system + user 两条）。 |
| `compact(response)` | 校验摘要、写回、更新冷却基准；任何校验失败抛 `ValueError` 且不改历史。 |
| `defer_compaction()` | 把当前规模与轮次记为冷却基准，推迟压缩。 |
| `raw_messages`（属性） | 返回内部列表的浅拷贝，供审计。 |

## 4. 核心流程精讲

```mermaid
flowchart TB
    step(["控制器进入新的一步"])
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
    valid -->|"是"| write --> compactevt --> build
    valid -->|"否"| defer --> build
    should -->|"否"| build
    build --> chat --> replay --> obs --> next
```

摘要请求的 usage 由控制器累加进运行总量——压缩不是免费的，它的成本被显式记账。[控制器 `_compact_context`](../../src/harness/agent/controller.py) · [上下文管理源码](../../src/harness/context/manager.py)

## 5. 关键实现细节逐条剖析

### 5.1 静态到动态的消息布局

布局严格三段：索引 0 是系统提示（永不注入时间戳或步数），索引 1 是初始任务（控制器把 RepoMap、Preflight 报告一次性拼进这条 user 消息），其后是只追加的 assistant/tool 轨迹。工具 schema 由控制器在循环前生成一次并保持顺序。前缀缓存按请求前部的字节匹配，任何对早期消息的改写都会让改写点之后的缓存失效——布局的全部纪律都服务于「前缀字节稳定」。[上下文管理源码](../../src/harness/context/manager.py) · [控制器源码](../../src/harness/agent/controller.py)

### 5.2 保真回放：`add_assistant_response` 的清洗规则

有 `raw_message` 时（真实网关响应），只保留四个标准回放字段：`role`、`content`、`tool_calls`、`reasoning_content`（thinking 模型的推理内容），丢弃 `provider_specific_fields`、`annotations` 等网关私有扩展——它们会造成回放膨胀甚至 HTTP 400。`content` 为 None 时回退 `response.content or ""`。

`tool_calls` 的 arguments 逐个规范化，规则与 03 讲的解析器配对：

1. 字符串且 `json.loads` 成功为 dict → **原样保留字符串**，连空白与转义都不动（测试断言 `.encode()` 逐字节相等），避免重序列化改写前缀；
2. 字符串解析失败或结果非 dict、或 arguments 根本不是 str/dict → 取 `response.tool_calls[index].arguments`（解析器已修复或标记 `__parse_error__` 的版本）；仍不是 dict 就用 `{"__parse_error__": "Malformed JSON arguments"}`；
3. dict → `json.dumps(arguments, ensure_ascii=False)` 序列化。

每个回放 call 都是 `{**raw_call, "function": function}` 新字典，`raw_message` 本身不被修改（测试用 `deepcopy` 前后相等断言）。无 `raw_message` 时（如 `MockLLMClient`）构造标准 `id/type/function` 结构。[上下文管理源码](../../src/harness/context/manager.py) · [回放测试](../../tests/test_context_and_events.py)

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

`first_line` 取首行前 100 字符。关键性质：**`_messages` 本身永远不被修改**，遮蔽只发生在发送副本上，原始记录可复盘。但「非破坏性」不等于「缓存友好」：滑动窗口每前进一步，被遮蔽的位置就变化一次，发送出去的前缀字节随之变化，缓存从变化点失效。这正是默认 `keep=0` 的原因（见第 6 节实验）。`auto_compact=True` 时也跳过遮蔽——两种策略互斥，压缩已经承担了控制规模的责任。[上下文管理源码](../../src/harness/context/manager.py)

### 5.4 Token 估算：字节除以 4

`_message_bytes()` 是 `len(json.dumps(messages, ensure_ascii=False).encode("utf-8"))`；`estimated_request_tokens(tools) = (消息字节 + 工具 schema 字节 + 3) // 4`。这是零依赖的启发式，不是分词器：对英文代码近似合理，对中文（UTF-8 每字 3 字节）会高估 Token 数。它同时计入工具声明，因为 schema 也占请求窗口。65K 阈值因此是「估算请求规模」的安全阀，不是精确窗口。[上下文管理源码](../../src/harness/context/manager.py)

### 5.5 `should_compact()`：六个条件缺一不可

设 `threshold_bytes = compaction_trigger_tokens * 4`，`start = _retained_turn_start()`（索引 ≥2 的 assistant 消息中倒数第 6 个的位置；不足 7 个 assistant 轮次时为 None）：

| # | 条件 | 防什么 |
| --- | --- | --- |
| 1 | `config.auto_compact` 为真 | 默认不压缩，`--with-compaction` 显式开启。 |
| 2 | `start is not None` | 没有可压缩的旧段（最近 6 轮之外无历史）就不压。 |
| 3 | `_assistant_turns_total - _last_compaction_turn >= RETAINED_TURNS` | **6 轮冷却**：距上次压缩或推迟至少新增 6 轮，防连续抖动。 |
| 4 | `older_bytes = bytes(messages[2:start]) >= max(1024, threshold_bytes // 6)` | 旧段本身太小压不出收益；保留轮次自己就超阈值时不再空转。 |
| 5 | `estimated_request_tokens(tools) >= compaction_trigger_tokens` | 估算请求规模达到安全阀。 |
| 6 | `history_size >= _last_compaction_size + max(512, threshold_bytes // 8)` | **增长节流**：较上次基准至少增长约 1/8 阈值字节，防止每步都触发。 |

条件 3 与 6 的基准由 `defer_compaction()` 更新——**推迟也算一次冷却事件**，失败后不会立刻重试。这组条件是 FIX-023「连续 19 步压缩抖动」事故的直接修复。[上下文管理源码](../../src/harness/context/manager.py) · [Week 3 台账 FIX-023](../week3-fix.md#fix-023)

### 5.6 摘要请求：`compaction_messages(patch)`

独立的两条消息，不复用主对话：system 要求「只返回一个 JSON 对象，四个键、非空字符串值、每段 900 字符以内；保留精确路径/符号/行号；区分事实与假设；无证据处写 'None recorded'」；user 依次拼入原始任务（`messages[1]`）、当前工作树 diff 摘录、旧段历史 JSON。两段摘录都用 [`truncate_head_tail`](../../src/harness/runtime/base.py)：历史 `max_chars=120_000`、diff `max_chars=12_000`，按 30% 头 + 70% 尾保留（尾部优先，StackTrace 通常在底部）。旧段范围是 `messages[2:start]`——系统与任务前缀、最近 6 轮都不进摘要。[上下文管理源码](../../src/harness/context/manager.py)

### 5.7 写回：`compact(response)` 的四道门禁

1. **剥围栏**：以 ```` ```json\n ```` 或 ```` ```\n ```` 开头且以 ```` ``` ```` 结尾时去掉围栏；
2. **结构校验**：`json.loads` 后必须是 dict，且四个 section 键都是非空字符串，否则 `ValueError("Compaction response must provide all four summary sections")`；
3. **规模预算**：拼成的 `## 标题\n内容` 摘要超过 5000 字符 → `ValueError("Compaction summary exceeds the size budget")`；
4. **净缩减门禁**：新历史 = `messages[:2]` + 一条 `[Summary of older turns]` user 消息 + `messages[start:]`；`saved_bytes` 必须 `>= max(512, older_bytes // 4)`，即旧段至少净缩减 25% 且不少于 512 字节，否则 `ValueError("Compaction summary would not meaningfully shorten the conversation")`。

全部通过才赋值 `self._messages = compacted` 并 `defer_compaction()`。**任何一步失败都不改历史**；控制器捕获 `RuntimeError/OSError/ValueError` 后推迟压缩并发 `ERROR` 事件（`phase="compaction"`），成功则发 `COMPACTION` 事件记录摘要与前后估算。控制器还额外拒绝 `finish_reason == "length"` 或带 tool_calls 的摘要响应——不完整的摘要宁可不要。[上下文管理源码](../../src/harness/context/manager.py) · [控制器源码](../../src/harness/agent/controller.py)

## 6. 与项目实验/演进的关联

本模块的默认值几乎全部由实验反推而来，按时间线：

- **Week 2 · 60K 压缩零触发（FIX-019）**：消融的 compaction 组阈值 60K，30 条轨迹 `compactions = 0`；由于 `--with-compaction` 同时关闭遮蔽，该组实际是「关遮蔽且从未压缩」的纯膨胀上下文：缓存命中率 66.8% → 95.9%，总输入 5.61M → 8.66M（+54%），`loop_detected` 1 → 6，Pass@1 反跌至 15/30。结论：开关生效不等于机制触发，阈值必须对照真实上下文峰值校准。[修复台账 FIX-019](../../fix.md#fix-019) · [学习笔记](../../learn.md)
- **Week 3 Day 2 · 18K 规则压缩证伪**：把阈值降到 18K 后真实触发了 12 次压缩，结果仅 10/30，5 次循环、6 份空补丁——规则摘要抹掉了已读代码与失败尝试，模型被迫重复定位。破坏性规则压缩被正式证伪。[学习笔记](../../learn.md) · [修复台账 FIX-019](../../fix.md#fix-019)
- **Week 3 Day 3 · 单因子全前缀（FIX-021）**：固定 Thinking，只把 `HARNESS_KEEP_RECENT_OBSERVATIONS` 从 16 改 0。缓存命中率 84.00% → 97.68%，总输入 22.46M → 27.25M，**未缓存输入 3.59M → 0.63M**，费用 ¥12.43 → ¥8.02（−35.5%），Pass@1 22/30、去噪 21/26。全前缀用更长的历史换更低的未缓存输入，在 10× 缓存价差下净收益为正。默认 `keep=0` 由此确立。[Week 3 台账 FIX-021](../week3-fix.md#fix-021) · [学习笔记](../../learn.md)
- **Week 3 Day 4 · 45K 语义压缩抖动（FIX-023）**：45K 阈值组 19/30，11 题触发 30 次压缩；`scikit-learn-25102` 单题压缩 19 次，第 13 步仅省 261 Token（53,295 → 53,034）却打穿 KV Cache，命中率跌至 34.1%，从 PASS 退化为 FAIL。修复即 5.5/5.7 节的 6 轮冷却、增长节流、旧段 ≥25% 净缩减与 65K 默认安全阀；定向复跑该题压缩 19 → 2 次、缓存 34.1% → 84.8%，与 `django-13794` 双双恢复 PASS。[Week 3 台账 FIX-023](../week3-fix.md#fix-023)
- **Week 4 · 安全阀定位验证**：V0.3（Thinking + 按需 RepoMap + 65K 安全阀）50 题 41/50、缓存 95.76%、¥14.56；V0.4 加 Preflight 后 44/50、缓存 95.26%。FIX-008 记录 50 题中 9~10 题安全触发压缩而整体缓存稳定——压缩从「常规手段」正式退居「超长兜底」。[架构与基准报告](../architecture-and-benchmark-report.md) · [修复台账 FIX-008](../../fix.md#fix-008)

## 7. 关键设计取舍与常见坑

- **非破坏性遮蔽仍会打穿缓存。** 遮蔽只改发送副本、不改 `_messages`，审计上干净；但网关缓存认的是发送字节，滑窗每移动一步就改写一处旧消息，缓存从该点失效。不要以为「原始记录还在」就等于「缓存友好」，默认 `keep=0` 才是缓存策略。
- **`auto_compact` 与遮蔽互斥。** `build_messages()` 里 `auto_compact` 为真直接走全前缀分支。同时开两个策略不会叠加，压缩已承担规模控制；阅读配置时不要把两者当成独立开关。
- **冷却把推迟也计入。** `defer_compaction()` 在摘要失败时同样更新基准，接下来 6 轮不再尝试。这防止网关持续返回坏摘要时每步空烧一次摘要请求；代价是极端长轨迹在失败后要多等 6 轮才有下一次机会。
- **净缩减门禁在写回前，不在写回后。** `compact()` 先构造新序列算 `saved_bytes`，不达标就抛异常且旧历史分毫未动。「省 1 字节也接受」的旧实现正是 261 Token 抖动事故的根因；25% + 512 字节双下限保证每次改写前缀都物有所值。
- **字节除 4 是启发式，对中文高估。** 估算把 JSON 结构字节也算进去，中文 UTF-8 每字 3 字节会推高估值。阈值比较因此偏保守（更早触发），65K 不是精确窗口；主循环的步数与费用预算仍独立生效。
- **回放保真与 arguments 修复是成对设计。** 合法 JSON 字符串逐字节保留（前缀稳定），非法 arguments 用 03 讲解析器修复后的 dict 重序列化（可回放、可执行）。若只保留原始非法字符串，下一轮网关会拒绝回放；若全部重序列化，合法参数的空白变化又会改写前缀。
- **摘要请求走 `chat()` 而非 `chat_report()`。** 控制器用无工具的 `chat()` 发摘要请求，thinking 配置沿用主请求；`finish_reason="length"` 或带 tool_calls 一律拒绝。摘要质量门禁（四段、900 字符提示约束、5000 字符硬预算）宁可推迟也不接受残缺摘要。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`manager.py`](../../src/harness/context/manager.py)：`__init__` → `add_assistant_response` → `add_observation` | 消息布局三段式在哪确立？回放清洗保留哪四个字段？ |
| 2 | `build_messages()` → `_retained_turn_start()` | 全前缀分支的条件是什么？遮蔽候选集与豁免名单怎么算？ |
| 3 | `should_compact()` → `estimated_request_tokens()` → `defer_compaction()` | 六个条件各对应哪次实验事故？冷却基准何时更新？ |
| 4 | `compaction_messages()` → `compact()` | 摘要请求为何独立？四道门禁的顺序为什么重要？ |
| 5 | [`controller.py`](../../src/harness/agent/controller.py) `_compact_context()` → [`test_fix_regressions.py`](../../tests/test_fix_regressions.py) 的四个上下文回归测试 | 失败路径发什么事件？「保留前缀」「冷却」「净缩减」分别被哪些断言固化？ |

从仓库根目录使用已安装项目的 `.venv`。以下命令只执行隔离单测或纯内存构造，无需模型凭据，不启动 Docker 与网络服务。

```bash
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_context_and_events.py -q
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_fix_regressions.py -q -k 'compaction or default_context'
.venv/bin/python -B -c '
from harness.config import ContextConfig
from harness.context.manager import ContextManager
from harness.events.schema import Observation, ToolCallRequest
from harness.llm.client import LLMResponse
ctx = ContextManager(config=ContextConfig(auto_compact=True, compaction_trigger_tokens=1000))
ctx.add_user_message("fix")
for i in range(8):
    ctx.add_assistant_response(LLMResponse(tool_calls=[ToolCallRequest(str(i), "run_command", {"command": f"c{i}"})]))
    ctx.add_observation(Observation("run_command", "ok", "x" * 2000, call_id=str(i)))
print(ctx.estimated_request_tokens([]), ctx.should_compact([]))
'
```

第一条运行全部 7 个用例（含 8 个子测试），覆盖遮蔽、豁免、回放保真与 arguments 修复；第二条用 `-k` 筛出 3 个压缩/默认前缀回归（跳过同文件中需要 Docker、Tree-sitter 等的用例）；第三条构造 8 轮大观察，观察输出 `4940 True`——估算 4940 Token 超过 1000 阈值且六条件全过。把 `auto_compact` 改为 `False` 或轮次减到 6 以下可亲手验证条件 1、2 的短路。三条命令均已实际运行通过。

### 思考题

1. `keep_recent_observations=2`、`mask_threshold_chars=50`，先后追加 4 条 120 字符的 `view_file` 观察。`build_messages()` 输出里哪几条被遮蔽？下一步再追加一条观察后，被遮蔽的集合怎么变？这对缓存意味着什么？

   <details>
   <summary>参考思路</summary>

   前 2 条被遮蔽（`tool_indices[:-2]`），后 2 条保留；第 5 条加入后遮蔽集合变为前 3 条——第 3 条从全文变成占位文本。发送前缀在第 3 条位置发生变化，该点之后的缓存全部失效。这就是滑窗「每步改写一处旧消息」的缓存代价，`test_observation_masking_preserves_recent_and_prefix` 断言了遮蔽分布，FIX-021 量化了缓存后果。

   </details>

2. 开启 `auto_compact`、阈值 1000，但最近 6 轮本身就占 5000 估算 Token，更早的历史只有 300 字节。`should_compact()` 返回什么？哪个条件拦下了它？

   <details>
   <summary>参考思路</summary>

   返回 False。`threshold_bytes = 4000`，条件 4 要求旧段 `older_bytes >= max(1024, 4000 // 6) = 1024`，300 字节不达标。可压缩的旧段太小，压了也省不出空间，反而改写前缀——这正是 FIX-023 中「保留轮次自己接近阈值导致每步空转」的防御之一，配合 6 轮冷却与增长节流共同消除抖动。

   </details>

3. 摘要模型返回了结构完整的四段 JSON，但旧段 4000 字节、新序列只省了 300 字节。`compact()` 会写回吗？控制器随后做什么？

   <details>
   <summary>参考思路</summary>

   不写回。净缩减门禁要求 `saved_bytes >= max(512, 4000 // 4) = 1000`，300 不达标，抛 `ValueError("...meaningfully shorten...")`，`_messages` 保持原样。控制器捕获后 `defer_compaction()` 更新冷却基准，并发 `ERROR` 事件（`phase="compaction"`）；接下来 6 轮不再尝试。历史完整性优先于压缩收益。

   </details>

---

上一讲：[03 · LLM 网关](03-llm-client.md) / 下一讲：[05 · 执行运行时与沙箱池](05-runtime-and-pool.md)
