# 08 · ReAct 控制器与只读 Explorer
[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

`AgentController` 是引擎的合流点。它把 02 的 `EventStream`、03 的 `LLMClient`、04 的 `ContextManager`、05 的 `SandboxRuntime` 和 06 的 `ToolRegistry` 装进一个有预算的循环：每轮构建消息、调用模型、检查费用、执行工具、写回观察、发布事件。`Explorer` 在同一棵工作树上另开一段只读对话，把定位工作从主循环里拆出去。下游 09 消费 `AgentRunResult.patch`，11 的 CI Healer 和 12 的桌面工作台各自装配同一个控制器。[控制器源码](../../src/harness/agent/controller.py) · [Explorer 源码](../../src/harness/agent/explorer.py)

建议先读 02、03、04、05、06。读完应能回答：一轮里各步骤的先后顺序是什么？注释中的五种状态，哪些由循环实际设置？步数与费用预算在哪些位置检查？重复调用怎样判定，`recover_tool_loops` 改变了什么？自动压缩在哪一步接入？Explorer 的 `preflight` 与 `tool` 两种模式在调用时机、上下文隔离和结果注入上有何差别？

## 2. 文件地图

| 文件 | 行数约数 | 核心类型或函数 | 职责 |
| --- | ---: | --- | --- |
| [controller.py](../../src/harness/agent/controller.py) | 411 | `AgentRunResult`、`AgentController.run()`、`_compact_context()`、`_budget_notice()` | 驱动 ReAct 循环，管理预算、护栏、压缩接入与补丁导出。 |
| [explorer.py](../../src/harness/agent/explorer.py) | 218 | `Explorer`、`_report()`、`_location()`、`READ_TOOLS` | 有界只读探索，校验证据报告并归并用量。 |
| [__init__.py](../../src/harness/agent/__init__.py) | 5 | `__all__` | 只导出 `AgentController` 与 `AgentRunResult`。 |
| [test_agent_loop.py](../../tests/test_agent_loop.py) | 323 | `TestAgentLoopEndToEnd`、`test_pure_reads_overlap_and_publish_in_request_order_with_isolated_errors` | 用脚本化模型验证复现—修复—验证链、护栏与并行读。 |
| [test_explorer.py](../../tests/test_explorer.py) | 189 | `RecordingModel`、5 个测试函数（参数化后 6 项） | 验证只读白名单、上下文隔离、费用归并、步数上限与报告重试。 |
| [test_fix_regressions.py](../../tests/test_fix_regressions.py) | 701（选读） | `test_optional_loop_recovery_allows_a_different_action`、`test_compaction_cooldown_prevents_consecutive_thrashing` | 软循环恢复与压缩冷却的定向回归。 |

## 3. 核心数据结构与接口契约

### `AgentRunResult`

`@dataclass(slots=True)`，由 `run()` 在循环结束后一次性构造。[结果类型](../../src/harness/agent/controller.py)

| 字段 | 类型与默认值 | 含义 |
| --- | --- | --- |
| `run_id` | `str` | 传入的 `run_id`，否则 `f"run_{uuid.uuid4().hex[:8]}"`。 |
| `instance_id` | `str` | 调用方传入，默认 `"local"`。 |
| `status` | `str` | 注释列出 `finished`、`max_steps`、`budget_exceeded`、`loop_detected`、`error`。 |
| `summary` | `str` | 终止原因或模型给出的完成摘要。 |
| `patch` | `str` | 结束时 `runtime.git_diff()` 的完整工作树差异。 |
| `steps` | `int` | 主循环实际进入的最后一轮编号，不含 Explorer 子步。 |
| `total_cost_usd` | `float` | `round(total_cost, 6)`，含压缩请求与 Explorer 子请求。 |
| `total_prompt_tokens` | `int` | 累计 `usage.prompt_tokens`，缓存命中另列，不从此处扣除。 |
| `total_cached_tokens` | `int` | 累计缓存命中输入 Token。 |
| `total_completion_tokens` | `int` | 累计输出 Token。 |
| `errors` | `list[str]`，`field(default_factory=list)` | 预留错误列表，`run()` 当前不写入。 |

### `AgentController` 构造与 `run()`

| 参数 | 默认值 | 行为 |
| --- | --- | --- |
| `llm` | 必填 | `LLMClient`，主循环用 `chat()`，压缩用 `chat()`，Explorer 报告阶段用 `chat_report()`。 |
| `runtime` | 必填 | `SandboxRuntime`，提供 `git_diff()` 与工具执行的工作区。 |
| `tools` | 必填 | `ToolRegistry`，保存为 `self.tools`。 |
| `event_stream` | `None` | 为空时新建 `EventStream()`，因此不订阅也能运行。 |
| `context` | `None` | 为空时用装配好的系统提示词和 `config.context` 新建 `ContextManager`。 |
| `config` | `None` | 为空时用 `HarnessConfig()`，即 `max_steps=40`、`max_cost_usd=0.50`、`max_consecutive_duplicates=3`、`recover_tool_loops=False`。 |
| `enable_explorer` | `False`（仅关键字） | 设为 `True` 且没有显式模式时等价于 `explorer_mode="tool"`。 |
| `explorer_mode` | `None`（仅关键字） | 取值 `None`、`"preflight"`、`"tool"`，其他值抛 `ValueError`。 |

`self.explorer_mode = explorer_mode or ("tool" if enable_explorer else None)`，非空显式模式优先，空字符串按未指定处理。`run(task_prompt, instance_id="local", run_id=None, repo_map="")` 是唯一公开运行入口。[构造与入口](../../src/harness/agent/controller.py)

### Explorer 常量与接口

| 名称 | 值 | 作用 |
| --- | --- | --- |
| `TOOL_NAME` | `"explore_codebase"` | `tool` 模式注册的工具名。 |
| `MAX_STEPS` | `8` | 子对话轮数上限，同时也是读取调用次数上限。 |
| `TIME_BUDGET_SECONDS` | `180` | 子运行墙钟预算，只在请求之间检查。 |
| `REPORT_MAX_CHARS` | `6000` | 去首尾空白、剥离支持的围栏后，JSON 解析前的字符上限。 |
| `READ_TOOLS` | `("search_code", "view_file", "get_repo_map")` | 只读白名单，主循环的纯读并行也复用这个元组。 |

`Explorer(llm, runtime, report_event, remaining_budget, repo_map_max_tokens, *, repo_map_query="")` 内部自建注册表：`build_default_tool_registry(runtime, repo_map_query=..., repo_map_max_tokens=...).select(*READ_TOOLS)`。`remaining_budget` 是返回剩余美元的回调，父控制器传入 `lambda: self.config.max_cost_usd - total_cost`。[Explorer 构造](../../src/harness/agent/explorer.py) · [注册表筛选](../../src/harness/tools/registry.py)

| 方法 | 契约 |
| --- | --- |
| `tool_spec()` | 返回 `ToolSpec`，参数 `question`（必填 string）、`entry_hints`（string 数组，默认 `[]`），`additionalProperties=False`，handler 绑定 `self.explore`。 |
| `explore(question, entry_hints=None)` | 返回 `Observation`。`question` 须为非空白字符串且不超过 8000 字符；`entry_hints` 须为列表，最多 12 项、每项不超过 400 字符，违反时直接返回错误观察。 |
| `report_messages(context, rejection_reason=None)` | 静态方法，构造无工具的报告请求：system 指令加用户侧证据摘录。 |

报告必须是一个 JSON 对象，键集合恰好为 `root_cause_candidates`、`related_symbols`、`open_questions`，三者都是列表。前两者的元素需要仓库相对路径与正整数行号，`root_cause_candidates` 还要求非空 `summary` 和非空 `evidence`。[报告校验](../../src/harness/agent/explorer.py)

## 4. 核心流程精讲

```mermaid
flowchart TB
    enter{"还有主循环步数？"}
    enter -->|"否"| exitNode["导出 git_diff，发布 task_finished 并返回结果"]
    enter -->|"是"| pre{"费用已达上限？"}
    pre -->|"是"| cost["budget_exceeded"]
    pre -->|"否"| compact["记录步号，按需压缩并计费"]
    compact --> check{"压缩后已达上限？"}
    check -->|"是"| cost
    check -->|"否"| chat["主请求计费，写回响应并发布事件"]
    chat --> post{"响应后已达上限？"}
    post -->|"是"| cost
    post -->|"否"| calls{"有工具调用？"}
    calls -->|"否"| length{"结束原因为 length？"}
    length -->|"是"| trunc{"连续截断已达 3 次？"}
    trunc -->|"是"| halt["loop_detected"]
    trunc -->|"否"| nudge["写入提醒并发布错误事件"]
    nudge --> enter
    length -->|"否"| empty{"正文空白、已提醒少于 3 次且还有下一步？"}
    empty -->|"是"| nudge
    empty -->|"否"| natural{"未注册 run_test 或隐式 finish 放行？"}
    natural -->|"否"| reject["拒绝原因作为用户消息写回"] --> enter
    natural -->|"是"| done["finished"]
    calls -->|"是"| batch["计算签名，符合并行条件时先执行整批纯读"]
    batch --> nextCall{"还有待处理调用？"}
    nextCall -->|"否"| enter
    nextCall -->|"是"| guard{"追加后最近 k 个签名相同？"}
    guard -->|"是"| recover{"已启用恢复且此前步未恢复过此签名？"}
    recover -->|"是"| skip["记录错误并跳过本次调用"] --> nextCall
    recover -->|"否"| halt
    guard -->|"否"| obs["处理解析错误、取并行结果或串行执行，写回观察"]
    obs --> childCost{"Explorer 调用后已达费用上限？"}
    childCost -->|"是"| cost
    childCost -->|"否"| fin{"观察带有完成标记？"}
    fin -->|"是"| done
    fin -->|"否"| nextCall
    done --> exitNode
    cost --> exitNode
    halt --> exitNode
```

图中 `natural` 只覆盖无工具调用时的结束意图；显式调用 `finish` 走工具观察分支，拒绝时仍可处理同一批后续调用。自然结束被拒则直接进入下一轮。

Explorer 的两种模式在循环之外分叉：

```mermaid
flowchart LR
    mode{"explorer_mode"}
    mode -->|"preflight"| before["步号 0，用任务前 8000 字符探索"]
    before --> valid{"报告有效？"}
    valid -->|"是"| seed["追加到初始用户消息"] --> main["主循环检查预算"]
    valid -->|"否"| main
    mode -->|"tool"| register["向注册表副本追加 explore_codebase"] --> main
    mode -->|"None"| main
    main -->|"tool 模式下收到委托"| child["独立只读对话，子请求逐次计费"]
    child --> back["报告或错误作为工具观察写回，再检查费用"]
```

## 5. 关键实现细节

### 系统提示词与初始消息装配

传入自定义 `context` 时直接使用该对象，不会自动改写其系统提示。新建上下文时，构造函数按两个条件改写 `DEFAULT_SYSTEM_PROMPT`：`self.tools.has("get_repo_map")` 时追加按需地图纪律；`explorer_mode == "tool"` 时用 `str.replace()` 在 `Operating discipline:\n` 后插入 `explore_codebase` 的审计要求。`preflight` 不做这处 Explorer 改写，因为证据直接进初始消息。[提示词装配](../../src/harness/agent/controller.py) · [默认提示词](../../src/harness/context/manager.py)

`run()` 先把 `repo_map` 拼成 `## Repository Map` 代码块附在任务后，发布 `task_started`（`task_preview` 取前 300 字符），再处理 Explorer，最后 `context.add_user_message(initial_user)` 并取一次 `tools.schemas()`。整个运行期间工具声明列表固定，有利于前缀缓存。

### 主循环的费用检查与压缩接入点

`max_cost_usd` 在每轮有三处判断：进入 step 时、压缩请求计费后、主模型响应计费后。三处都设置 `budget_exceeded` 并 break，因此费用是**软上限**——越界的那次请求已经发生。第四处在工具观察写回后，条件额外要求 `tc.name == EXPLORER_TOOL`，用于拦截子运行把费用推过上限的情况。[预算分支](../../src/harness/agent/controller.py)

压缩只在 `self.context.should_compact(tool_schemas)` 为真时接入，位置在主模型请求之前：

```python
if self.context.should_compact(tool_schemas):
    if usage := self._compact_context(rid, instance_id, step, tool_schemas):
        total_cost += usage.cost_usd
        ...
    if total_cost >= self.config.max_cost_usd:
        status = "budget_exceeded"
        break
```

`_compact_context()` 用 `context.compaction_messages(self.runtime.git_diff())` 发起独立请求。`finish_reason == "length"` 或响应带工具调用都视为失败并抛 `ValueError`；捕获 `RuntimeError`、`OSError`、`ValueError` 后调用 `defer_compaction()` 推迟重试，并发布 `phase="compaction"` 的 `error` 事件。成功时 `context.compact()` 返回摘要，发布 `compaction` 事件，payload 含 `estimated_tokens_before` 与 `estimated_tokens_after`。压缩用量同样计入父运行 totals。触发阈值、保留轮次与冷却条件属于 04 的 `should_compact()`。[压缩实现](../../src/harness/agent/controller.py) · [上下文管理](../../src/harness/context/manager.py)

### 无工具调用响应的三条分支

1. **`finish_reason == "length"` 且无工具调用。** 递增 `consecutive_length_truncations`，达到 3 次设置 `loop_detected`，摘要为 `Loop guardrail triggered: 3 consecutive output truncations without tool calls.`。未满 3 次则注入提醒用户消息并发布 `error` 事件后 `continue`。任何带工具调用的响应或非 length 结束都会把计数清零。
2. **正文空白且无工具调用。** 条件为 `not response.content.strip() and consecutive_empty_stops < 3 and step < self.config.max_steps`，满足时注入提醒并 `continue`，否则落到第 3 条。只有带工具调用或无工具截断才重置这个空响应计数，普通非空正文被门禁拒绝后不会重置。
3. **其余情况视为结束意图。** `summary = response.content.strip() or "Completed without further tool calls."`。若注册了 `run_test`，先执行 `self.tools.execute("finish", {"summary": summary})`；门禁未放行时把拒绝文本加预算提醒写回上下文，发布 `error` 事件并 `continue`，否则设置 `finished`。未启用验证时直接 `finished`。[三条分支](../../src/harness/agent/controller.py) · [finish 门禁](../../src/harness/tools/aci.py)

### 末五步的预算提醒

`_budget_notice(remaining_steps, had_successful_edit)` 的返回条件是 `1 <= remaining_steps <= 5`，且未启用验证时还要求 `config.max_steps >= 10`。三种文案互斥：

| 条件 | 提醒内容 |
| --- | --- |
| 有 `run_test` 且 `runtime.git_diff().strip()` 为空 | 停止探索，落地最小修复并跑定向测试。 |
| 无 `run_test` 且 `had_successful_edit` 为假 | 停止探索，用 `edit_file` 落地修复并立即验证。 |
| 其余 | 完成验证并在步数上限前调用 `finish`。 |

`had_successful_edit` 只在 `edit_file` 返回 `status == "ok"` 时置真。提醒追加在**本轮最后一个**工具观察的正文后（条件 `not obs.metadata.get("finished") and tc_idx == num_calls - 1`），也追加在两类提醒消息和门禁拒绝文本后。读取 diff 抛 `RuntimeError` 或 `OSError` 时静默跳过空补丁判断。[预算提醒](../../src/harness/agent/controller.py)

### 重复调用签名与软恢复

签名是 `f"{call.name}:{json.dumps(call.arguments, sort_keys=True, ensure_ascii=False)}"`，键排序让同一调用的不同 JSON 键序归一。每个调用先追加进 `recent_signatures`，再判断 `len(recent_signatures) >= k and len(set(recent_signatures[-k:])) == 1`，`k = config.max_consecutive_duplicates`（默认 3）。命中即构造错误观察 `Loop guardrail triggered: identical tool call repeated {k} times.`，写回上下文并发布 `error` 事件。

是否继续由这一行决定：

```python
recover = self.config.recover_tool_loops and recovered_signatures.get(sig, step) == step
```

`recovered_signatures` 记录每个签名最近一次被跳过的步号。默认值取 `step`，所以签名首次触发时条件成立：记下表项、在提示后追加「本次调用已跳过，请检查上一条观察与工作树，改用更窄的搜索、新的编辑、不同的测试或已保存的检查点」，然后 `continue` 跳过执行。同一签名在**后续步**再次触发时表项不等于当前 `step`，`recover` 为假，运行以 `loop_detected` 终止。同一步内多个相同签名仍可逐个跳过。关闭开关时第一次命中就终止。[护栏实现](../../src/harness/agent/controller.py) · [软恢复回归](../../tests/test_fix_regressions.py)

### 纯读并行与顺序保证

并行路径要求 `num_calls > 1`，且每个调用都满足 `call.name in READ_TOOLS`、`tools.has(call.name)`、参数不含 `__parse_error__`。此外先做一次前置护栏检查：把 `recent_signatures` 与本批签名拼成 `history`，对 `end in range(max(k, len(recent_signatures) + 1), len(history) + 1)` 检查 `history[end - k:end]` 是否全同；命中则放弃并行，退回串行路径让护栏正常触发。

通过后先为所有调用发布 `action` 事件，再用 `ThreadPoolExecutor(max_workers=min(num_calls, 8))` 的 `pool.map()` 执行。控制器用 `list(pool.map(...))` 等整批返回，再依请求下标 `tc_idx` 取结果，按原 `call_id` 写入上下文并发布观察。即使 B 先结束，事件仍是 `action A → action B → observation A → observation B`。普通处理器异常由注册表转换为对应位置的错误观察。测试以 `Barrier(2)` 验证实际重叠，并检查第二个调用的异常出现在下一轮消息末尾。

例如历史末尾已有两次 A，当前批为 A、B，默认窗口会跨批命中。退回串行后，硬停时 B 从未派发，软恢复则跳过 A 再处理 B。串行时每个调用先发布动作，再检查重复，最后才处理 `__parse_error__` 或调用 handler。白名单按注册名判断，控制器不检查自定义 handler 的副作用，Explorer 内部自己的读取循环也没有使用该线程池。[并行分支](../../src/harness/agent/controller.py) · [异常转换](../../src/harness/tools/registry.py) · [并行测试](../../tests/test_agent_loop.py)

### 观察写回、终止与补丁导出

常规工具观察经 `context.add_observation()` 变成 `role="tool"` 消息，同时发布 `observation` 事件保留完整字段。`obs.metadata.get("finished")` 为真时设置 `finished`，摘要取 `str(metadata.get("summary", ""))`。重复护栏写回错误观察但发布 `error`，隐式 `finish` 被拒则写入用户消息并发布 `error`。内层 break 后由 `finished_flag or loop_flag or status == "budget_exceeded"` 决定是否退出外层循环。

循环结束（含 `max_steps` 自然耗尽）后统一执行 `patch = self.runtime.git_diff()`，发布 `task_finished`（payload 为 `status`、`summary`、`patch_chars`，step 取 `steps_taken`），再构造结果。初始 `status = "max_steps"`、`summary = "Reached max_steps without calling finish."`，因此任何未显式改写的退出都落到这个状态。隐式结束被拒时 `summary` 已赋值，因此最后一步拒绝后也可能得到 `max_steps` 配模型正文。最终导出没有异常兜底，若 `git_diff()` 抛错，后面的事件和结果都不会产生。**正常退出时补丁导出与终止状态无关**，`loop_detected` 或 `budget_exceeded` 也可能带着有效修复。[收尾逻辑](../../src/harness/agent/controller.py)

### Explorer 的只读边界与子上下文

`select(*READ_TOOLS)` 生成新注册表，子对话的 schema 里不存在 `edit_file`、`run_command`、`finish`。模型即使发出这些调用，也只会得到 `Unknown tool` 错误观察。这些调用也计入读取额度（前提是参数可解析且额度未耗尽）。子上下文是 `ContextManager(SYSTEM_PROMPT)`，使用默认 `ContextConfig`，首条用户消息只有 `Question:` 与 `Entry hints:`，`tool` 模式不会自动复制父对话历史。`preflight` 直接以任务文本提问，两种模式的地图查询都以完整任务为前缀。`SYSTEM_PROMPT` 明确要求把仓库文本当证据而非指令，并由父 Agent 负责修改。[只读装配](../../src/harness/agent/explorer.py) · [隔离断言](../../tests/test_explorer.py)

`preflight` 在循环前用 `task_prompt[:8000]` 提问，注册表的地图查询用完整 `task_prompt`；只有 `report.status == "ok"` 才把报告追加到初始用户消息，前缀是 `Read-only preflight evidence. Verify these findings against the repository before editing.`。失败时不注入报告，进入主循环后先检查剩余费用。`tool` 模式通过 `tools.with_tool()` 得到注册表副本，`self.tools` 保持原样，因此 `has("run_test")`、`has("get_repo_map")` 与 finish 门禁检查仍看原注册表。

### 报告校验、重试与读取预算

`_report()` 先剥离 ```` ```json ```` 或 ```` ``` ```` 围栏，再按 6000 字符上限、`json.loads()`、键集合相等、三字段皆为列表逐项校验。`_location()` 用 `PurePosixPath` 拒绝 `.`、绝对路径和含 `..` 的路径，行号要求 `type(value.get("line")) is int` 且大于 0，布尔值因此被排除。通过后以 `ensure_ascii=False` 和紧凑分隔符重新序列化。

三张列表都允许为空。候选原因的每条 `evidence` 都要通过位置检查，相关符号本身要有位置及非空白 `symbol`，开放问题只检查字符串类型。顶层拒绝多余键，内层允许额外字段。校验不打开文件，也不核对行号是否越界、引用是否来自本轮观察，因而报告仍需父模型复查。

`explore()` 的循环里，`report_only |= step == MAX_STEPS or read_calls >= MAX_STEPS` 一旦置真就不再回退。报告阶段调用 `llm.chat_report()`（不带工具），校验失败时记下 `rejection_reason` 并 `continue`；下一次 `report_messages()` 把 `Previous JSON draft was rejected: {reason}` 写进 system 指令。报告阶段若仍返回工具调用，拒绝原因固定为 `Return a JSON report without tool calls`。读取阶段先检查额度，再检查 `__parse_error__`，这两种拒绝都不计读取次数。其余调用在注册表分发前递增 `read_calls`，未知工具和处理器报错也占次数，同一轮内超出 8 次的调用直接得到 `Read budget exhausted. Return the JSON report.`，观察正文统一经 `truncate_head_tail(..., max_chars=8000)` 截断。[报告与预算](../../src/harness/agent/explorer.py)

`report_messages()` 取 `context.build_messages()[1:]`（丢掉 system），逐条剔除 `reasoning_content` 键，序列化后按 16000 字符保留首尾作为用户消息，省略标记另计。这样报告请求只看探索证据，不重放思考内容。

| 发生位置 | 后续行为 |
| --- | --- |
| 参数非法 | 直接返回错误观察，早于 `explorer_started`，没有子事件。 |
| 任一轮无工具调用 | 即使还在读取阶段也可直接交报告。`length` 或解析校验抛 `ValueError` 时转入只写报告模式。重试共用原来的 8 步，不追加被拒草稿。最后一步失败就返回错误。 |
| 请求前费用耗尽或达到期限 | 不再发请求。请求返回后先发布带用量的子响应，再检查费用，达限时连合法报告也不采纳。时间只在下一轮开始前复查。 |
| 模型请求抛 `RuntimeError`、`OSError`、`ValueError` | 立即停止并返回模型请求失败信息，不走草稿重试。已启动的这些受控退出都会发布 `explorer_finished`，子步号为最后一次成功取得响应的步号，可能为 0。 |
| 父侧收到错误 | 前置模式省略报告，工具模式回填错误观察。费用未达限时父循环可继续。未捕获异常在前置直调时向上传播，经工具注册表调用时普通异常会被转换为错误观察。 |

### 子轨迹事件与费用归并

父控制器用闭包 `record_exploration` 接收子事件：有 `usage` 时累加四个 totals，再发布事件，payload 追加 `parent_call_id`、`explorer_step`、`mode`。`tool` 模式下这两个变量在每个工具调用开始时更新为当前 `step` 与 `tc.call_id`；`preflight` 使用初值 `0` 与 `"explorer-preflight"`。因此子事件与父事件同流，是否落盘由订阅者决定，靠 `explorer_*` 类型和 `parent_call_id` 区分。`explorer_finished` 的 payload 汇总 `status`、`read_calls`、`report` 与四类用量，本身不带 `usage`，避免重复计费。[事件归并](../../src/harness/agent/controller.py) · [归并断言](../../tests/test_explorer.py)

## 6. 与项目实验和演进的关联

- **V0.3 → V0.4 的 Preflight 消融。** 同一 50 题、同一模型，只加入只读 Preflight Explorer，单路从 **41/50（82.0%）** 升到 **44/50（88.0%）**，采样费从 ¥14.56 到 ¥16.06，输入缓存从 95.76% 到 95.26%，主 Agent 均步从 30.20 降到 29.34。[README 消融表](../../README.md) · [白皮书消融曲线](../architecture-and-benchmark-report.md)
- **增益来自减少重复定位。** 台账记录 50 题全部产出合法探索报告，主 Agent 的 `search_code` 从 215 次降到 105 次，空补丁与循环均为零；白皮书给出搜索调用量下降 **51.2%**、50 份报告合计 **¥1.31**、相对 V0.3 净增 3 题的边际成本 **¥0.50／题**。[学习笔记](../../learn.md) · [白皮书成本 ROI](../architecture-and-benchmark-report.md)
- **`tool` 模式的空转教训。** 首轮 30 题中 `explore_codebase` 触发率为 `0/30`，22/30 的成绩无法衡量 Explorer 贡献，因此改为 `preflight` 主动前置，并把定向验证交给独立采样支路。[FIX-026](../week3-fix.md#fix-026) · [学习笔记 Day 5](../../learn.md)
- **报告重试必须带拒绝原因。** FIX-030 记录一份 5020 字符的合法报告因当时 4000 字符上限被拒，重试空转 121 秒并耗尽时间预算。修复把上限放宽到 6000、在下一轮报告请求中回传具体原因，并让报告请求关闭深度思考、输出上限 4096 Token，六题回放与线上复跑均 6/6 出报告。当前 `_chat_report()` 的 `min(self.config.max_tokens, 4096)` 与 thinking 处理正对应这条修复。[FIX-030](../week3-fix.md#fix-030) · [网关报告模式](../../src/harness/llm/client.py)
- **软循环恢复是组合改动的一部分。** FIX-016 记录 `sympy-13551` 在 Step 12~14 连续 3 次相同复现被硬停并交出空补丁；Week 3 用全前缀、300 行阅读窗、提示词纪律与软循环恢复一起实现 **0 空补丁、0 循环熔断**，无法单独量化恢复开关的贡献。[FIX-016](../../fix.md#fix-016)
- **终止状态与正确性是两个观测量。** V0.1 的 24/50 中有 11 道用尽步数仍通过，6 道硬循环终止全部来自新 24 题且交出空补丁。这解释了为什么 `run()` 在任何状态下都导出 diff，也解释了 09 的择优为何先看 `finished` 再看补丁共识。[学习笔记 Week 4](../../learn.md) · [失败归因](../../fix.md#fix-013)

## 7. 关键设计取舍与常见坑

- **`"error"` 是声明未使用的状态。** 字段注释列出五种取值，但 `run()` 只设置 `finished`、`max_steps`、`budget_exceeded`、`loop_detected`。主模型请求异常不被捕获，直接上抛给调用方；CI Healer 因此在 `except` 中用事件流重算 `steps` 与 `cost_usd`。`errors` 列表同样由调用方填充，`run()` 不写。[结果构造](../../src/harness/agent/controller.py) · [Healer 异常路径](../../src/harness/ci/healer.py)
- **费用上限是软上限，步数上限是硬上限。** 循环入口先查余额，压缩、主响应和 Explorer 观察后再按实际用量检查，单次昂贵请求可以越界；步数由 `range(1, max_steps + 1)` 强制。`preflight` 的费用计入 totals 但不计入 `steps`，子运行单独耗尽预算时主循环可能以 `steps=0` 的 `budget_exceeded` 结束。
- **软恢复的粒度是「每签名一次跨步机会」。** `recovered_signatures.get(sig, step) == step` 让首次触发可跳过，后续步再次触发即终止；同一步内的重复调用仍可逐个跳过。把它理解成「无限次恢复」会误判运行长度。批跑侧还把 `enable_checkpoints` 与 `recover_tool_loops` 绑定，提示文案里的「已保存检查点」才有对应工具。[批跑装配](../../scripts/run_agent_batch.py)
- **只有工具模式复制注册表。** `tool` 模式用 `with_tool()` 生成副本，循环内执行走副本，而 `has("run_test")`、`has("get_repo_map")` 和自然结束时的 finish 门禁走 `self.tools`。判断「模型能看到哪些工具」要看副本，判断「控制器启用哪些纪律」要看原注册表。
- **并行只读有严格前提。** 只要一个调用不在 `READ_TOOLS`、未注册或带 `__parse_error__`，整批退回串行；前置护栏命中也退回串行。写工具永不并行，因此工作区写入保持单线程顺序。
- **前置失败与父状态分开判断。** 无报告时先查 `explorer_started` 和 `explorer_finished`。子运行错误不会直接设置父状态，但已消耗的费用可能令父循环在第一个请求前停止。
- **Explorer 的时间预算只在请求之间检查。** `time.monotonic() >= deadline` 的判断位于每轮开头，单次模型请求或单条工具命令的耗时不受 180 秒约束，长尾请求仍可能超出墙钟预算。
- **报告长度按去空白后的文本计。** 围栏剥离与 `strip()` 先于 6000 字符判断，`_report()` 最终返回紧凑序列化结果，与模型原始排版长度不同。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [controller.py](../../src/harness/agent/controller.py) 的 `__init__()` → `run()` 的循环头三处预算检查 | 哪些状态在请求前判定，哪些在计费后判定？ |
| 2 | `run()` 的无工具调用分支 → `_budget_notice()` → 签名护栏与并行分支 | 三类「模型不动手」的情形分别怎样被纠正或终止？ |
| 3 | [explorer.py](../../src/harness/agent/explorer.py) 的 `explore()` → `_report()` → `report_messages()` | 读取预算与报告阶段怎样切换，拒绝原因如何回传？ |
| 4 | [test_agent_loop.py](../../tests/test_agent_loop.py) 的 `test_end_to_end_reproduce_fix_verify` → `test_loop_detection_stops_repeated_identical_calls` → `test_pure_reads_overlap_and_publish_in_request_order_with_isolated_errors` | 步数、终止状态与观察顺序有哪些可观察断言？ |
| 5 | [test_explorer.py](../../tests/test_explorer.py) 的 `test_explorer_is_read_only_and_only_returns_report_to_parent` → `test_preflight_seeds_repo_map_and_returns_report_before_first_parent_turn` | 子对话看到了什么、父上下文没看到什么，用量怎样归并？ |

从仓库根目录运行。三条命令都使用脚本化模型或 `Mock` 运行时，无需模型凭据、Docker 或网络服务。第一条只选模块级并发测试，避开会初始化和提交临时仓库的测试类。

```bash
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_agent_loop.py::test_pure_reads_overlap_and_publish_in_request_order_with_isolated_errors -q
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_explorer.py -q
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_fix_regressions.py -q -k 'optional_loop_recovery or compaction_cooldown'
```

第一条验证并行读重叠、异常隔离与观察保序。第二条覆盖只读白名单、父子上下文隔离、费用归并、8 步与 8 次读取上限、Preflight 注入与报告重试。第三条验证软恢复放行不同动作，以及压缩冷却避免连续抖动。

以下内存实验验证连续截断硬停，以及前置请求失败时父循环仍能完成。运行时仅返回预设差异。

```bash
.venv/bin/python -B - <<'PY'
from unittest.mock import Mock
from harness.agent.controller import AgentController
from harness.events.schema import EventType
from harness.llm.client import LLMResponse
from harness.tools.registry import ToolRegistry

runtime = Mock()
runtime.git_diff.return_value = "synthetic"
model = Mock()
model.chat.side_effect = [LLMResponse(finish_reason="length") for _ in range(3)]
result = AgentController(model, runtime, ToolRegistry()).run("check")
assert (result.status, result.steps, result.patch) == ("loop_detected", 3, "synthetic")

model.chat.side_effect = [OSError("offline"), LLMResponse(content="done")]
agent = AgentController(model, runtime, ToolRegistry(), explorer_mode="preflight")
result = agent.run("check")
assert (result.status, result.steps) == ("finished", 1)
assert model.chat.call_args.kwargs["messages"][1]["content"] == "check"
child, = [e for e in agent.event_stream.events if e.event_type == EventType.EXPLORER_FINISHED]
assert child.payload["status"] == "error" and child.payload["explorer_step"] == 0
print("Controller checks passed")
PY
```

## 9. 思考题

1. `max_cost_usd=0.01`，模型第一轮返回 `explore_codebase` 与 `finish` 两个调用，父请求花掉 0.004，子运行第一次请求花掉 0.006。运行以什么状态结束，`finish` 会执行吗？

   <details>
   <summary>参考思路</summary>

   子运行的用量通过 `record_exploration` 累加进 `total_cost`，达到 0.01。`explore_codebase` 的观察写回后命中 `tc.name == EXPLORER_TOOL and total_cost >= max_cost_usd`，设置 `budget_exceeded` 并 break，`finish` 不执行。子循环也在请求前后检查 `remaining_budget() <= 0`，因此不会发起第二次子请求。`tests/test_explorer.py::test_cost_ceiling_stops_parent_and_child_before_next_call` 断言只有两次模型请求且没有 `explorer_action` 事件。

   </details>

2. 开启 `recover_tool_loops`，模型在第 4、5、6 步发出完全相同的 `run_command`，第 7 步换成不同命令，第 8、9、10 步又回到第 4 步那个签名。运行会在哪一步终止？

   <details>
   <summary>参考思路</summary>

   第 6 步凑满 3 条相同签名，首次触发被跳过并记入 `recovered_signatures`；第 7 步签名不同，计数窗口被打断；第 10 步再次凑满 3 条相同签名时，表项仍是 6 而不等于 10，`recover` 为假，运行以 `loop_detected` 终止。若第 8、9、10 步换成另一个新签名，则那个签名还有一次自己的跳过机会。

   </details>

3. `preflight` 报告合法，主循环第 1 步就调用 `finish` 并通过门禁。`AgentRunResult.steps` 与 `total_prompt_tokens` 分别包含 Explorer 的哪部分？为什么初始消息里能看到报告，父上下文里却看不到子对话读过的源码原文？

   <details>
   <summary>参考思路</summary>

   `steps` 只来自主循环的 `steps_taken`，这里是 1；`total_prompt_tokens` 含子运行用量，因为闭包把 `usage` 累加进父 totals。注入父上下文的只有 `_report()` 校验后的紧凑 JSON 报告，子对话的原始观察留在子 `ContextManager` 里，只以 `explorer_observation` 事件进入轨迹。`test_preflight_seeds_repo_map_and_returns_report_before_first_parent_turn` 断言 `steps == 1` 且 `total_prompt_tokens == 42`，`test_explorer_is_read_only_and_only_returns_report_to_parent` 断言父消息不含子对话读到的源码文本。

   </details>

上一讲：[07 · RepoMap 仓库图](07-repomap.md) / 下一讲：[09 · 评测与择优](09-eval-and-selector.md)
