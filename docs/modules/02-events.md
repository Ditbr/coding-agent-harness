# 02 · 事件流与可观测性

[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

事件流是一次 Agent 运行的唯一事实来源。`AgentController` 把每次模型响应、工具动作、工具观察、压缩与错误都封装成 `Event` 发布到 `EventStream`；订阅者各自决定如何消费：`JsonlTrajectoryLogger` 逐行落盘成 JSONL 轨迹，桌面服务把事件脱敏后推进 job 状态，CI 自愈在落盘前先替换密钥。看板不参与运行，它事后解析同一份 JSONL 重建逐步时间线。[事件 Schema](../../src/harness/events/schema.py) · [事件流与日志器](../../src/harness/events/stream.py)

上游是 01 讲的配置系统（`trajectories_dir` 决定轨迹落点），同层的 `TokenUsage` 与 `ToolCallRequest` 被 03 讲的 LLM 客户端直接复用；下游是 08 讲控制器（事件生产者）和 12 讲看板（事件消费者）。读完本讲，应能回答：13 种事件类型各在什么时机发布、`publish()` 的分发语义是什么、JSONL 为什么写完一行立刻可读、文件被轮转或删除后日志器如何自愈、看板怎样把一条扁平事件流还原成主时间线与 Explorer 子时间线。

## 2. 文件地图

| 文件 | 行数约数 | 核心类型/函数 | 职责 |
| --- | --- | --- | --- |
| [`src/harness/events/schema.py`](../../src/harness/events/schema.py) | 103 | `EventType`、`TokenUsage`、`ToolCallRequest`、`Action`、`Observation`、`Event`、`utc_now_iso()` | 定义事件与载荷的类型契约及 JSON 序列化。 |
| [`src/harness/events/stream.py`](../../src/harness/events/stream.py) | 108 | `EventSubscriber`、`EventStream`、`JsonlTrajectoryLogger` | 追加式发布订阅，以及带文件身份检测的 JSONL 持久化。 |
| [`src/harness/events/__init__.py`](../../src/harness/events/__init__.py) | 22 | `__all__` 重导出 | 对外暴露 8 个符号，调用方统一从 `harness.events` 导入。 |
| [`tests/test_context_and_events.py`](../../tests/test_context_and_events.py) | 175 | `test_event_stream_and_jsonl_persistence` 等 | 验证发布→落盘→读回闭环与 usage 字段保真。 |
| [`tests/test_performance_optimizations.py`](../../tests/test_performance_optimizations.py) | 237 | `test_trajectory_reuses_append_handle_and_is_immediately_visible`、`test_trajectory_follows_path_replacement_and_recreation` | 验证句柄复用、行级可见性与文件替换自愈。 |

整个包约 230 行，零第三方依赖，只用标准库 `json`、`threading`、`pathlib` 与 `dataclasses`。

## 3. 核心数据结构与接口契约

### `EventType`：13 种事件

`EventType(str, Enum)` 继承 `str`，因此 `EventType.ACTION == "action"` 成立，JSON 里存的是小写字符串值。[Schema 源码](../../src/harness/events/schema.py)

| 分组 | 成员（值） | 发布时机 |
| --- | --- | --- |
| 主循环 | `TASK_STARTED`（`task_started`） | `run()` 入口，`step=0`，载荷含 `task_preview`（任务文本前 300 字符）。 |
| 主循环 | `LLM_RESPONSE`（`llm_response`） | 每次模型响应后，载荷含 `content`、`tool_calls`、`finish_reason`，`usage` 挂在事件上。 |
| 主循环 | `ACTION`（`action`） | 每个工具调用执行前，载荷是 `Action.to_dict()`。 |
| 主循环 | `OBSERVATION`（`observation`） | 每个工具结果产生后，载荷是 `Observation.to_dict()`。 |
| 主循环 | `COMPACTION`（`compaction`） | 语义压缩成功，载荷含 `summary`、`estimated_tokens_before`、`estimated_tokens_after`。 |
| 主循环 | `CHECKPOINT`（`checkpoint`） | 检查点事件，由工具层发布，看板将其并入 actions 展示。 |
| 主循环 | `TASK_FINISHED`（`task_finished`） | 运行收尾，载荷含 `status`、`summary`、`patch_chars`。 |
| 主循环 | `ERROR`（`error`） | 循环护栏、空响应/截断纠偏、finish 门禁拒绝、压缩推迟（`phase="compaction"`）等。 |
| Explorer | `EXPLORER_STARTED` / `EXPLORER_LLM_RESPONSE` / `EXPLORER_ACTION` / `EXPLORER_OBSERVATION` / `EXPLORER_FINISHED` | 只读子流程的对应阶段，载荷额外带 `parent_call_id`、`explorer_step`、`mode`。 |

注意 `ERROR` 不等于运行失败：纠偏提示、压缩推迟都以 `ERROR` 记录但运行继续；真正的终态由 `TASK_FINISHED` 的 `status` 表达。[控制器源码](../../src/harness/agent/controller.py)

### 载荷与事件数据类

全部使用 `@dataclass(slots=True)`，默认值如下。[Schema 源码](../../src/harness/events/schema.py)

| 类型 | 字段与默认值 | 说明 |
| --- | --- | --- |
| `TokenUsage` | `prompt_tokens=0`、`cached_tokens=0`、`completion_tokens=0`、`cost_usd=0.0`、`latency_ms=0` | 03 讲客户端解析网关 usage 后填充，是计费与缓存命中率的原始数据。 |
| `ToolCallRequest` | `call_id`、`name`（必填），`arguments={}`（`default_factory=dict`） | 模型工具调用的内部表示，`call_id` 用于观察回写。 |
| `Action` | `tool`（必填），`args={}`、`call_id=""`、`thought=""` | `ACTION` 事件载荷；`thought` 存模型当轮文本。 |
| `Observation` | `tool`、`status`、`content`（必填），`call_id=""`、`truncated=False`、`exit_code=None`、`metadata={}` | `status` 约定 `"ok"` 或 `"error"`；`metadata` 携带 `finished` 等控制信号。 |
| `Event` | `run_id`、`instance_id`、`step`、`event_type`（必填），`payload={}`、`usage=None`、`timestamp=utc_now_iso()` | `timestamp` 默认工厂生成 UTC 秒级字符串，格式 `%Y-%m-%dT%H:%M:%SZ`。 |

两个序列化细节值得记住：

- `Observation.output_chars` 是 `len(self.content)` 的只读属性，`to_dict()` 在 `asdict()` 结果上**额外注入** `output_chars` 键，消费方不必重算。
- `Event.to_dict()` 输出固定 7 键：`run_id`、`instance_id`、`step`、`timestamp`、`event_type`（枚举的 `.value`）、`payload`、`usage`（`None` 或 `TokenUsage.to_dict()`）。这就是 JSONL 每行的形状。

### `EventStream` 与 `JsonlTrajectoryLogger`

| 接口 | 行为 |
| --- | --- |
| `EventSubscriber = Callable[[Event], None]` | 订阅者就是普通可调用对象，日志器靠 `__call__` 直接成为订阅者。 |
| `EventStream.subscribe(callback)` | 追加到订阅者列表，无去重、无注销接口。 |
| `EventStream.publish(event)` | 先 `self._events.append(event)`，再按订阅顺序同步调用每个回调。 |
| `EventStream.events` | 返回 `tuple(self._events)` 快照；`__len__` 返回事件数。 |
| `JsonlTrajectoryLogger(output_path)` | 构造时 `mkdir(parents=True, exist_ok=True)`，但**不打开文件**；首个事件才懒打开。 |
| `logger(event)` | 加 `RLock`，检测文件身份，必要时重开，然后写入一行 JSON。 |
| `logger.close()` | 释放句柄并清空身份记录；下一个事件会重新打开**当前路径**。 |
| `with logger:` / `__del__` | 上下文退出或析构时兜底 `close()`。 |
| `JsonlTrajectoryLogger.load(path)`（静态） | 逐行 `strip()`，跳过空行，`json.loads` 成 `list[dict]`。 |

## 4. 核心流程精讲

```mermaid
flowchart TB
    controller["AgentController.run 逐步发布 Event"]
    stream["EventStream.publish：先追加内存列表，再按序同步回调"]
    logger["JsonlTrajectoryLogger.__call__"]
    lock["获取 RLock"]
    identity{"已持有句柄？stat 当前路径的 (st_dev, st_ino) 与记录一致？"}
    reopen["close 旧句柄，按当前路径重新 open('a', buffering=1)"]
    regular{"fstat 是普通文件？"}
    once["非常规文件：with 一次性写入后返回，不缓存句柄"]
    write["写入 json.dumps(event.to_dict(), ensure_ascii=False) + 换行"]
    file[("trajectories/{instance_id}.jsonl")]
    desktop["桌面订阅者：脱敏、累计 usage、推进 job 状态"]
    healer["CI 订阅者：先 _redact(payload, secrets) 再落盘"]
    loader["看板 parse_trajectory_file：按 step 聚合主时间线"]
    explorer["parent_call_id 路由出 Explorer 子时间线"]

    controller --> stream
    stream --> logger
    stream --> desktop
    stream --> healer
    logger --> lock --> identity
    identity -->|"不一致或文件消失"| reopen --> regular
    identity -->|"一致"| write
    identity -->|"无句柄"| regular
    regular -->|"是"| write
    regular -->|"否"| once
    write --> file
    once --> file
    file -.->|"运行结束后离线读取"| loader --> explorer
```

分发是**同步、无隔离**的：`publish()` 里没有 try/except，订阅者抛异常会沿调用栈传回控制器。这是有意的设计——落盘失败应当让运行显式失败，而不是静默丢轨迹；需要容错的消费方（桌面、CI）在自己的回调里包裹异常处理。[事件流源码](../../src/harness/events/stream.py) · [桌面服务](../../src/harness/desktop/service.py)

## 5. 关键实现细节逐条剖析

### 5.1 行缓冲 + 句柄复用：写完一行立刻可读

`open("a", encoding="utf-8", buffering=1)` 的 `buffering=1` 是行缓冲：每写入一个换行符就 flush 到操作系统。配合追加模式与复用的句柄，得到两个可观察性质，均被性能测试断言：

1. 发布第 1 个事件后立刻 `load(path)` 就能读到它，不必等 `close()`；
2. 连续发布 1000 个事件，`Path.open` 只被调用 1 次，且句柄保持打开。

```python
if self._file is None:
    file = self.output_path.open("a", encoding="utf-8", buffering=1)
    try:
        opened = os.fstat(file.fileno())
        if not stat.S_ISREG(opened.st_mode):
            with file:
                file.write(line)
            return
    except BaseException:
        file.close()
        raise
    self._file = file
    self._identity = opened.st_dev, opened.st_ino
```

`ensure_ascii=False` 让中文以 UTF-8 原样落盘而不是 `\uXXXX` 转义，轨迹可直接 grep。注意这里没有 `fsync`：行缓冲保证进程内可见性，不承诺掉电持久性。[日志器源码](../../src/harness/events/stream.py)

### 5.2 文件身份检测：轮转与删除后的自愈

持有句柄期间，每个事件都先 `self.output_path.stat()`，比较 `(st_dev, st_ino)` 与打开时 `fstat` 记录的身份。三种情形：

- **路径被 rename 轮转**：旧句柄仍指向旧 inode，stat 得到新 inode（或 `FileNotFoundError`），身份不一致 → `close()` 旧句柄，重开当前路径。旧文件保留已写内容，新事件进入新文件。
- **路径被删除后重建**：`FileNotFoundError` 使 `identity = None`，同样触发重开。
- **路径被删除且未重建**：重开时追加模式会重新创建文件。

`test_trajectory_follows_path_replacement_and_recreation` 依次验证 rename、覆盖写、unlink 三种操作后事件都落在正确的文件里。身份检测的代价是每事件一次 `stat()`，换来的是无需外部协调的轮转安全。[日志器源码](../../src/harness/events/stream.py) · [性能测试](../../tests/test_performance_optimizations.py)

### 5.3 非常规文件的防御分支

`fstat` 后用 `stat.S_ISREG` 判断：若路径指向 FIFO、设备文件等非常规对象，就用 `with file:` 一次性写入并返回，**不缓存句柄**——避免长期持有特殊文件句柄带来的阻塞或语义问题。打开后任何 `BaseException` 都会先 `file.close()` 再上抛，不泄漏句柄。

### 5.4 控制器如何生产事件

`AgentController.run()` 的事件序列是固定的骨架：`TASK_STARTED`（step 0）→ 每步 `LLM_RESPONSE`（带 usage）→ 每个调用 `ACTION` → 每个结果 `OBSERVATION` → 终态 `TASK_FINISHED`。分支路径全部走 `ERROR`：连续重复工具调用触发循环护栏、`finish_reason="length"` 或空响应的纠偏、finish 验证门禁拒绝、压缩推迟。压缩成功则发 `COMPACTION`，`usage` 记录摘要请求本身的开销。[控制器源码](../../src/harness/agent/controller.py)

Explorer 子流程不直接持有 `EventStream`，而是通过控制器注入的 `record_exploration` 回调发布：回调把子流程 usage 累加进主运行总量，并在载荷上补 `parent_call_id`、`explorer_step`、`mode` 三个路由字段。Preflight 模式的 `parent_call_id` 是常量 `"explorer-preflight"`，tool 模式则是触发它的那次 `explore_codebase` 调用 ID。[控制器源码](../../src/harness/agent/controller.py) · [Explorer](../../src/harness/agent/explorer.py)

### 5.5 三类装配入口的订阅方式

| 入口 | 订阅与落盘 |
| --- | --- |
| `coding-harness solve` | `stream.subscribe(JsonlTrajectoryLogger(trajectories_dir / f"{attempt_id}.jsonl"))`，Best-of-K 每轮独立文件。[入口源码](../../src/harness/__main__.py) |
| 批跑脚本 | `run_instance()` 内同样订阅日志器，输出到 `output / trajectory`；外层用 `llm.bind_key()` 保持任务级密钥亲和。[批跑入口](../../scripts/run_agent_batch.py) |
| 桌面服务 | 订阅自定义 `record()`：先经 `job.redactor` 脱敏载荷，累计 usage 到 job，错误进 `job.errors`，`job.events` 上限 `_JOB_EVENT_LIMIT = 2000`（超出丢弃最旧并计 `discarded_events`）；`TASK_FINISHED` 被刻意推迟到资源清理后发布；清洗后的事件再交给 `JsonlTrajectoryLogger` 落盘到 `trajectories_dir / "desktop" / f"{job.id}.jsonl"`。[桌面服务](../../src/harness/desktop/service.py) |
| CI 自愈 | 订阅 `log_event()`：`logger(replace(event, payload=_redact(event.payload, secrets)))`，落盘前先替换密钥等敏感值，轨迹路径写进 `report.artifacts["trajectory"]`。[Healer](../../src/harness/ci/healer.py) |

### 5.6 看板如何消费轨迹

`parse_trajectory_file()` 逐行解析，把事件分成 `_MAIN_EVENTS` 与 `_EXPLORER_EVENTS` 两组：主事件按 `step` 聚合成 `TrajectoryStep`（reasoning/content、actions、observations、compaction、errors、usage 累加）；Explorer 事件按 `parent_call_id` 路由进独立的 `_ExplorerEvents`，用载荷里的 `explorer_step` 作为子步骤号，`EXPLORER_FINISHED` 携带报告与总用量。最后把每个 Explorer 的用量并入其父步骤，计算逐步与累计缓存命中率。非法 `event_type` 或非负整数 `step` 之外的行记入 `parse_warnings` 而不中断解析。[看板加载器](../../src/harness/dashboard/loader.py)

展示层还有一道零泄露过滤：`_safe_event_data()` 递归删除 `_TEST_DETAIL_FIELDS` 集合命中的键（评分真值与测试明细类字段），保证看板只呈现场景证据，不呈现评分输入。这是 Harness 把评分字段隔离在展示链路之外的一环，与评测侧的 `AgentTask` 投影互为补充。[看板加载器](../../src/harness/dashboard/loader.py)

## 6. 与项目实验/演进的关联

- **Week 7 的 10,000 文件基准**把 `event_stream_jsonl` 列为六条热路径之一：合成 10,000 个事件写入 JSONL，优化后 P50 从 234.56 ms 降到 64.55 ms、P95 从 278.69 ms 降到 64.78 ms（3.63× / 4.30×），前后输出 SHA-256 一致。优化内容正是本讲的句柄复用与行缓冲，外加文件替换自愈。[架构与基准报告 · 10,000 文件 Before/After](../architecture-and-benchmark-report.md) · [基准脚本](../../scripts/benchmark_large_repo.py)
- **学习笔记 Week 7–8 收口**将同一结论概括为「JSONL 轨迹复用按行缓冲的追加句柄，写完一行即可读取，发现文件被替换或删除则重新打开」，与目录遍历、搜索预筛、RepoMap 指纹复用并列为大仓库热路径优化。[学习笔记](../../learn.md)
- **看板归档抽检**依赖本模块的解析契约：Week 5 抽检记录三个样本轨迹「均无解析告警」，并能从事件流读出步数与 Explorer 子运行数（全前缀样本 25 步 0 子运行、Preflight 样本 20 步 1 子运行）。这说明 `parse_warnings` 与子时间线路由在真实归档上可复核。[学习笔记](../../learn.md) · [看板加载器](../../src/harness/dashboard/loader.py)

## 7. 关键设计取舍与常见坑

- **同步分发、无异常隔离。** `publish()` 不捕获订阅者异常，落盘失败会终止运行。好处是故障显式、时序确定；代价是任何订阅者都可能拖垮主循环，所以桌面与 CI 把容错逻辑放在自己的回调里（`suppress(OSError)`、错误进 job），而不是改事件流本身。
- **内存列表只增不减。** `EventStream._events` 保存全部事件供运行内复盘（如测试里按 `event_type` 过滤），没有裁剪接口；桌面只在 job 展示层限 2000 条。长运行的内存上限由步数预算间接约束，而不是事件流自身。
- **每事件一次 stat 换轮转安全。** 身份检测让日志器在文件被 rename/unlink 后自动跟随当前路径，代价是每事件一次系统调用。基准证明这比「每行重开文件」的旧实现快数倍；不要为了省 stat 而退回逐行 open/close。
- **行缓冲不等于 fsync。** `buffering=1` 保证写入行立刻对同机读者可见，但进程崩溃前未落盘的行、或掉电时 OS 页缓存里的行仍可能丢失。轨迹是观测产物而非事务日志，这个取舍是合理的；若要做审计级持久化需另加 fsync。
- **`ERROR` 事件 ≠ 失败终态。** 纠偏、护栏提示、压缩推迟都发 `ERROR`。统计失败率要看 `TASK_FINISHED.payload["status"]`，直接数 `ERROR` 行会把可恢复分支误计为失败。
- **时间戳是秒级 UTC，不承担排序职责。** 同一秒内多个事件 timestamp 相同，顺序由追加顺序与 `step` 决定；看板按 `step` 聚合而不是按时间排序。另外 `Event.to_dict()` 不序列化 `Observation.output_chars` 之外的派生值，消费方拿到的 `payload` 就是发布时的字典引用——订阅者若原地修改 payload 会影响内存中的事件（桌面与 CI 都用 `replace()` 生成新事件来避免这一点）。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`schema.py`](../../src/harness/events/schema.py)：`EventType` → 各 dataclass → `Event.to_dict()` | JSONL 一行的 7 个键分别从哪来？`output_chars` 为什么不在字段表里？ |
| 2 | [`stream.py`](../../src/harness/events/stream.py)：`EventStream.publish()` → `JsonlTrajectoryLogger.__call__()` → `close()` / `load()` | 句柄何时打开、何时重开？身份比较的两个系统调用各在哪一步？ |
| 3 | [`controller.py`](../../src/harness/agent/controller.py)：`run()` 中所有 `event_stream.publish` 调用点 | 哪些分支发 `ERROR` 但运行继续？Explorer 事件的三个路由字段在哪注入？ |
| 4 | [`loader.py`](../../src/harness/dashboard/loader.py)：`parse_trajectory_file()` → `_apply_event()` → `_finish_steps()` | 扁平事件流怎样还原成逐步视图？Explorer 用量如何并入父步骤？ |
| 5 | [`test_performance_optimizations.py`](../../tests/test_performance_optimizations.py) 的两个 trajectory 测试 | 「只 open 一次」「首行立刻可读」「轮转自愈」分别对应哪些断言？ |

从仓库根目录使用已安装项目的 `.venv`。以下命令只写临时目录或执行隔离单测，无需模型凭据，不启动 Docker 与网络服务。

```bash
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_context_and_events.py -q -k event_stream
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_performance_optimizations.py -q -k trajectory
.venv/bin/python -B -c '
import tempfile
from pathlib import Path
from harness.events import Event, EventType, EventStream, JsonlTrajectoryLogger
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "demo.jsonl"
    stream = EventStream()
    with JsonlTrajectoryLogger(path) as logger:
        stream.subscribe(logger)
        stream.publish(Event("run-demo", "local", 1, EventType.ACTION, payload={"tool": "view_file"}))
    print(JsonlTrajectoryLogger.load(path))
'
```

第一条验证发布→落盘→读回闭环及 `usage.cached_tokens` 保真；第二条验证句柄复用、行级可见性与文件替换/删除自愈（`-k trajectory` 跳过同文件中依赖 Tree-sitter 或子进程基准的其他用例）；第三条在临时目录亲手走一遍订阅与读回，观察输出字典的 7 个键与 `usage: None`。三条命令均已实际运行通过。

### 思考题

1. 运行中途把轨迹文件 `mv` 到别的名字，再在原路径写入一行别的内容，随后继续发布事件。旧文件和新文件各含什么？日志器靠什么发现变化？

   <details>
   <summary>参考思路</summary>

   旧文件保留 rename 前已写入的事件；新文件含外部写入的那一行加上后续事件。日志器每个事件都 `stat()` 当前路径并与打开时 `fstat` 记录的 `(st_dev, st_ino)` 比较，rename 后路径指向新 inode，身份不一致触发 `close()` 并按当前路径重开。`test_trajectory_follows_path_replacement_and_recreation` 逐步断言了这两个文件的内容。

   </details>

2. 为什么桌面服务要在 `record()` 里拦截 `TASK_FINISHED`，推迟到 `finally` 清理后才发布？如果订阅者抛异常，`EventStream` 会怎样？

   <details>
   <summary>参考思路</summary>

   终态事件要携带清理后的最终状态（取消/错误判定、最终补丁字符数），提前发布会让 UI 与轨迹记录一个尚未定稿的终态；桌面在 `finally` 里自行构造并发布清洗后的 `TASK_FINISHED`，随后关闭日志器。`publish()` 不捕获异常，订阅者异常会传回控制器终止运行——这正是落盘失败应当显式失败的设计，容错由消费方自己负责。

   </details>

3. 看板怎样区分主 Agent 的第 5 步和 Explorer 子流程的第 5 步？如果某行 JSONL 的 `event_type` 拼错了会发生什么？

   <details>
   <summary>参考思路</summary>

   Explorer 事件属于 `_EXPLORER_EVENTS` 组，载荷带 `parent_call_id` 与 `explorer_step`：加载器按 `parent_call_id` 路由到独立的 `_ExplorerEvents`，用 `explorer_step` 作子步骤号，主时间线只收 `_MAIN_EVENTS`。非法 `event_type`（`EventType(...)` 抛 `ValueError`）或非法 step 的行被记入 `parse_warnings` 并跳过，其余行正常解析——单行损坏不会让整份轨迹不可读。

   </details>

---

上一讲：[01 · 总入口与配置系统](01-cli-and-config.md) / 下一讲：[03 · LLM 网关](03-llm-client.md)
