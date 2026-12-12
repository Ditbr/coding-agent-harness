# 02 · 事件流与可观测性
[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

`EventStream` 记录控制器主动发布的事件。`AgentController` 把主循环模型响应、工具动作、工具观察、压缩结果与部分错误都封装成 `Event` 发布到 `EventStream`；订阅者各自决定如何消费：`JsonlTrajectoryLogger` 逐行落盘成 JSONL 轨迹，桌面服务把事件脱敏后推进 job 状态，CI 自愈在落盘前先替换密钥。看板不参与运行，它事后解析同一份 JSONL 重建逐步时间线。[事件 Schema](../../src/harness/events/schema.py) · [事件流与日志器](../../src/harness/events/stream.py)

上游是 01 讲的配置系统（`trajectories_dir` 决定轨迹落点），同层的 `TokenUsage` 与 `ToolCallRequest` 被 03 讲的 LLM 客户端直接复用；下游是 08 讲控制器（事件生产者）和 12 讲看板（事件消费者）。读完本讲，应能回答：13 种事件类型各在什么时机发布、`publish()` 的分发语义是什么、JSONL 为什么写完一行立刻可读、文件被轮转或删除后日志器如何自愈、看板怎样把一条扁平事件流还原成主时间线与 Explorer 子时间线。

## 2. 文件地图

| 文件 | 行数约数 | 核心类型/函数 | 职责 |
| --- | --- | --- | --- |
| [`src/harness/events/schema.py`](../../src/harness/events/schema.py) | 103 | `EventType`、`TokenUsage`、`ToolCallRequest`、`Action`、`Observation`、`Event`、`utc_now_iso()` | 定义事件与载荷的类型契约及 JSON 序列化。 |
| [`src/harness/events/stream.py`](../../src/harness/events/stream.py) | 108 | `EventSubscriber`、`EventStream`、`JsonlTrajectoryLogger` | 追加式发布订阅，以及带文件身份检测的 JSONL 持久化。 |
| [`src/harness/events/__init__.py`](../../src/harness/events/__init__.py) | 22 | `__all__` 重导出 | 对外暴露 8 个符号，调用方可从 `harness.events` 导入。 |
| [`tests/test_context_and_events.py`](../../tests/test_context_and_events.py) | 175 | `test_event_stream_and_jsonl_persistence` 等 | 验证发布→落盘→读回闭环与 usage 字段保真。 |
| [`tests/test_performance_optimizations.py`](../../tests/test_performance_optimizations.py) | 237 | `test_trajectory_reuses_append_handle_and_is_immediately_visible`、`test_trajectory_follows_path_replacement_and_recreation` | 验证句柄复用、行级可见性与文件替换自愈。 |

整个包约 230 行，零第三方依赖，序列化、文件身份检测与同步均由标准库完成。

## 3. 核心数据结构与接口契约

### `EventType`：13 种事件

`EventType(str, Enum)` 继承 `str`，因此 `EventType.ACTION == "action"` 成立，JSON 里存的是小写字符串值。[Schema 源码](../../src/harness/events/schema.py)

| 分组 | 成员（值） | 发布时机 |
| --- | --- | --- |
| 主循环 | `TASK_STARTED`（`task_started`） | `run()` 入口，`step=0`，载荷含 `task_preview`（任务文本前 300 字符）。 |
| 主循环 | `LLM_RESPONSE`（`llm_response`） | 主循环 `chat()` 成功且上下文回放完成后，载荷含 `content`、`tool_calls`、`finish_reason`，`usage` 挂在事件上。 |
| 主循环 | `ACTION`（`action`） | 主循环处理调用前，可能尚未通过护栏，载荷是 `Action.to_dict()`。 |
| 主循环 | `OBSERVATION`（`observation`） | 普通结果或参数拒绝后，载荷是 `Observation.to_dict()`。 |
| 主循环 | `COMPACTION`（`compaction`） | 语义压缩成功，载荷含 `summary`、`estimated_tokens_before`、`estimated_tokens_after`。 |
| 主循环 | `CHECKPOINT`（`checkpoint`） | 枚举预留，看板可读并归入 actions。当前 `src/harness` 没有该类型的发布点，CLI 的 `rt.checkpoint()` 也不会生成此事件。 |
| 主循环 | `TASK_FINISHED`（`task_finished`） | 正常走到 `git_diff()` 之后，载荷含 `status`、`summary`、`patch_chars`。 |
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
| `JsonlTrajectoryLogger.load(path)`（静态） | 逐行 `strip()`，跳过空行并收集 `json.loads` 结果。类型注解为 `list[dict[str, Any]]`，运行时不校验对象形状，坏行会中断。 |

## 4. 核心流程精讲

```mermaid
flowchart TB
    controller["AgentController.run"] --> stream["publish 先追加事件，再按序同步调用订阅者"]
    stream -->|"CLI 或批跑"| logger["JsonlTrajectoryLogger 先序列化一行"]
    stream -->|"桌面普通事件"| desktop["脱敏并更新 job"] --> logger
    stream -->|"CI 配置了输出目录"| healer["替换敏感载荷"] --> logger
    logger --> lock["获取 RLock"] --> cached{"有缓存句柄？"}
    cached -->|"有"| identity{"当前路径与句柄身份一致？"}
    identity -->|"否或路径消失"| release["close 旧句柄"] --> opened["追加打开，再 fstat"]
    cached -->|"无"| opened
    opened --> regular{"普通文件？"}
    regular -->|"是"| save["缓存句柄与身份"] --> write["写入一行"]
    identity -->|"是"| write
    regular -->|"否"| once["写一行后关闭"]
    write --> file["JSONL 轨迹"]
    once --> file
    file -.-> loader["看板按 step 与 parent_call_id 还原时间线"]
```

`publish()` 直接遍历订阅列表。若第二个回调抛错，内存仍有这条事件，第一个回调的副作用保留，第三个回调不会执行。重复发布会再次追加。`events` 只冻结列表成员，`Event.to_dict()` 也直接引用 `payload`，原地修改会影响后续回调与内存快照，已序列化的行不会随之改变。`RLock` 只保护单个日志器的句柄操作，事件流本身没有并发排序保证。[事件流源码](../../src/harness/events/stream.py)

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
- **路径已重建**时，`stat()` 通常成功，比较新旧文件身份决定是否重开。原地截断若身份不变，则沿用追加句柄。
- **路径仍缺失**时，`FileNotFoundError` 使 `identity = None`，关闭后以追加模式重建文件。父目录只在构造时创建，目录也丢失时重开可能失败。

`test_trajectory_follows_path_replacement_and_recreation` 覆盖改名后在原路径创建新文件，再删除该文件的情形。检查与写入之间仍有时间差，恰在此期间发生轮转时，本行可能仍写入旧文件。[性能测试](../../tests/test_performance_optimizations.py)

### 5.3 非常规文件的防御分支

`json.dumps(..., ensure_ascii=False)` 在锁外执行，载荷无法编码时还没有尝试打开轨迹。打开后若 `fstat` 失败或非常规文件的一次性写入失败，`except BaseException` 会关闭新句柄并上抛。非常规文件成功写完也立即关闭，打开 FIFO 本身仍可能阻塞。普通文件的 `self._file.write(line)` 在这段保护之外，写失败会向上传播，缓存句柄不会自动清空。`close()` 在锁内先清空引用与身份再关闭，可重复调用，订阅关系仍在。

### 5.4 控制器如何生产事件

主循环的 `LLM_RESPONSE` 只含文本、解析后的调用列表与结束原因，另带 `usage`。控制器不会把 `raw_message` 中的 `reasoning_content` 一并发布。追踪一条调用时要同时看 `call_id`、事件类型和观察状态。

| 分支 | 可见事件 |
| --- | --- |
| 普通串行 / 并行只读 | 串行通常按 `ACTION → OBSERVATION` 交替。多调用均为已注册的 `READ_TOOLS`、无解析错误且整批不触发重复护栏时才并行，最多 8 个工作线程。先发布多条 `ACTION`，再按调用顺序记录结果。 |
| 调用参数含 `__parse_error__` | 跳过真实工具执行，生成 `OBSERVATION(status="error")`。显式 `finish` 被拒也可表现为错误观察。 |
| 重复调用护栏 | 合成错误观察写回上下文，流里发 `ERROR`，该调用没有普通 `OBSERVATION`。无调用时的隐式 `finish` 检查被拒也发 `ERROR`。 |
| 压缩 / 预算 | 摘要调用只发 `COMPACTION` 或带 `phase="compaction"` 的 `ERROR`，有响应才有对应 usage。累计费用达上限可直接转 `budget_exceeded`，无需 `ERROR`。 |
| 异常退出 | `TASK_FINISHED` 位于循环后的正常路径。模型、订阅者或最终差异读取抛出未处理异常时，轨迹可能缺尾。 |

Explorer 子流程不直接持有 `EventStream`，而是通过控制器注入的 `record_exploration` 回调发布：回调把子流程 usage 累加进主运行总量，并在载荷上补 `parent_call_id`、`explorer_step`、`mode` 三个路由字段。Preflight 模式的 `parent_call_id` 是常量 `"explorer-preflight"`，tool 模式则是触发它的那次 `explore_codebase` 调用 ID。[控制器源码](../../src/harness/agent/controller.py) · [Explorer](../../src/harness/agent/explorer.py)

### 5.5 四类装配入口的订阅方式

| 入口 | 订阅与落盘 |
| --- | --- |
| `coding-harness solve` | `stream.subscribe(JsonlTrajectoryLogger(trajectories_dir / f"{attempt_id}.jsonl"))`，Best-of-K 每轮独立文件。[入口源码](../../src/harness/__main__.py) |
| 批跑脚本 | `run_instance()` 内同样订阅日志器，输出到 `output/trajectories/{instance_id}.jsonl`，同名文件已存在时追加 8 位 UUID 后缀；外层用 `llm.bind_key()` 保持任务级密钥亲和。[批跑入口](../../scripts/run_agent_batch.py) |
| 桌面服务 | 订阅自定义 `record()`：先经 `job.redactor` 脱敏载荷，累计 usage 到 job，`ERROR` 与状态为 `error` 的主线观察进入 `job.errors`，`job.events` 上限 `_JOB_EVENT_LIMIT = 2000`（超出丢弃最旧并计 `discarded_events`）；桌面终态在资源清理后另行记录；清洗后的事件再交给 `JsonlTrajectoryLogger` 落盘到 `trajectories_dir / "desktop" / f"{job.id}.jsonl"`。[桌面服务](../../src/harness/desktop/service.py) |
| CI 自愈 | 仅 `request.out_dir is not None` 时订阅 `log_event()`：`logger(replace(event, payload=_redact(event.payload, secrets)))`，落盘前先替换密钥等敏感值，轨迹路径写进 `report.artifacts["trajectory"]`。[Healer](../../src/harness/ci/healer.py) |

**写入异常落在哪一层？** CLI 和批跑直接订阅原始日志器，日志器本身不脱敏。桌面 `record()` 先更新 job 再写普通事件，写入异常可到工作线程外层，`error()` 补写错误时才抑制 `OSError`。原始终态已进入流，桌面跳过它，在清理后直接调用 `_record()` 生成最终记录，写入或关闭时的 `OSError` 追加到 `job.errors`。CI 的 `log_event()` 直接写 `out_dir/trajectories/{instance_id}.jsonl`，没有局部容错。控制器抛出 `Exception` 时 `_run_agent()` 从流中取最大步号并累加已有费用，再上抛给 `heal()` 生成错误报告。

### 5.6 看板如何消费轨迹

[`parse_trajectory_file()`](../../src/harness/dashboard/loader.py) 与 `JsonlTrajectoryLogger.load()` 的容错策略不同。看板按二进制行解码，跳过空行，对坏 UTF-8、坏 JSON、非对象、未知类型和非法 `step` 记录 `parse_warnings` 后继续。步号要求 `type(value) is int` 且非负，布尔值也被拒绝。

- `_MAIN_EVENTS` 只含模型响应、动作、观察、压缩、错误、检查点。任务起止不产生步骤。主线按 `step` 聚合，不按 `run_id` 拆分。CLI 重用同一 `attempt_id` 会追加到旧文件，可能把两次运行的同号步骤合并。
- Explorer 按 `parent_call_id` 路由，收到开始事件或找不到活跃项时新建，子步号缺失或类型不符时退回外层步号。结束时按字段优先使用载荷 `total_*`，其次是结束事件 usage，再其次是子步累加。
- `_finish_steps()` 按步号排序。子流程用量参与累计输入与缓存数，不改父步 `usage` 或 `step_cache_hit_rate`。例如主步命中 20/100，子流程命中 80/100，若此前无用量，累计为 100/200，主步仍为 20%。只有子流程的步号也能贡献累计值，但不会凭空创建主步。[看板测试](../../tests/test_dashboard_loader.py)

`_safe_event_data()` 递归过滤动作、观察、压缩和错误载荷中的指定键。模型正文和报告文本另行读取，不能据此认为任意文本都已脱敏。

## 6. 与项目实验/演进的关联

- **Week 7 的 10,000 文件基准**把 `event_stream_jsonl` 列为六条热路径之一：合成 10,000 个事件写入 JSONL，优化后 P50 从 234.56 ms 降到 64.55 ms、P95 从 278.69 ms 降到 64.78 ms（3.63× / 4.30×），前后输出 SHA-256 一致。优化内容正是本讲的句柄复用与行缓冲，外加文件替换自愈。[架构与基准报告 · 10,000 文件 Before/After](../architecture-and-benchmark-report.md) · [基准脚本](../../scripts/benchmark_large_repo.py)
- **学习笔记 Week 7–8 收口**将同一结论概括为「JSONL 轨迹复用按行缓冲的追加句柄，写完一行即可读取，发现文件被替换或删除则重新打开」，与目录遍历、搜索预筛、RepoMap 指纹复用并列为大仓库热路径优化。[学习笔记](../../learn.md)
- **看板归档抽检**依赖本模块的解析契约：Week 5 抽检记录三个样本轨迹「均无解析告警」，并能从事件流读出步数与 Explorer 子运行数（全前缀样本 25 步 0 子运行、Preflight 样本 20 步 1 子运行）。这说明 `parse_warnings` 与子时间线路由在真实归档上可复核。[学习笔记](../../learn.md) · [看板加载器](../../src/harness/dashboard/loader.py)

## 7. 关键设计取舍与常见坑

- **区分三种计数。** `len(stream)` 是已追加事件数，桌面 `job.events` 最多保留 2000 条，轨迹行数取决于实际写入成功的次数。三者可能不同。
- **按调用 ID 配对。** 同一秒、同一步都可能有多个动作，时间戳只有 UTC 秒级精度。并行批次中相邻两行也可能都是动作。
- **缺少终态要单独统计。** `ERROR` 可以恢复，`OBSERVATION` 也可能带错误。判定任务结果应优先读取终态 `status`，缺尾的轨迹仅凭最后一条事件无法确认结果。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`schema.py`](../../src/harness/events/schema.py)：`EventType` → 各 dataclass → `Event.to_dict()` | JSONL 一行的 7 个键分别从哪来？`output_chars` 为什么不在字段表里？ |
| 2 | [`stream.py`](../../src/harness/events/stream.py)：`EventStream.publish()` → `JsonlTrajectoryLogger.__call__()` → `close()` / `load()` | 句柄何时打开、何时重开？身份比较的两个系统调用各在哪一步？ |
| 3 | [`controller.py`](../../src/harness/agent/controller.py)：`run()` 中所有 `event_stream.publish` 调用点 | 哪些分支发 `ERROR` 但运行继续？Explorer 事件的三个路由字段在哪注入？ |
| 4 | [`loader.py`](../../src/harness/dashboard/loader.py)：`parse_trajectory_file()` → `_apply_event()` → `_finish_steps()` | 扁平事件流怎样还原成逐步视图？Explorer 用量如何并入父步骤？ |
| 5 | [`test_performance_optimizations.py`](../../tests/test_performance_optimizations.py) 的两个 trajectory 测试 | 「只 open 一次」「首行立刻可读」「轮转自愈」分别对应哪些断言？ |

从仓库根目录使用已安装项目的 `.venv`。以下实验用内存流模拟普通文件，替换目录创建与文件系统调用，全程不落盘。

```bash
env -i .venv/bin/python -IB -c '
import io, stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from harness.events import Event, EventType, EventStream, JsonlTrajectoryLogger, TokenUsage
class Buffer(io.StringIO):
    def fileno(self):
        return 0
info = SimpleNamespace(st_dev=1, st_ino=2, st_mode=stat.S_IFREG)
stream, seen = EventStream(), []
def fail(event):
    raise OSError("demo")
with patch.object(Path, "mkdir"), patch.object(Path, "open", return_value=Buffer()) as opened, \
     patch.object(Path, "stat", return_value=info), patch("os.fstat", return_value=info), \
     JsonlTrajectoryLogger(Path("demo.jsonl")) as logger:
    stream.subscribe(logger)
    stream.subscribe(fail)
    stream.subscribe(seen.append)
    for step in range(2):
        try:
            stream.publish(Event("demo", "local", step, EventType.LLM_RESPONSE, usage=TokenUsage(cached_tokens=3)))
        except OSError as exc:
            assert str(exc) == "demo"
    assert len(stream) == 2 and not seen and opened.call_count == 1
    with patch.object(Path, "open", return_value=io.StringIO(opened.return_value.getvalue())):
        assert logger.load(logger.output_path) == [e.to_dict() for e in stream.events]
assert opened.return_value.closed
with patch.object(Path, "mkdir"), patch.object(Path, "open", side_effect=lambda *a, **kw: Buffer()) as opened, \
     patch.object(Path, "stat", side_effect=[SimpleNamespace(st_dev=1, st_ino=3), FileNotFoundError()]), \
     patch("os.fstat", return_value=info), JsonlTrajectoryLogger(Path("rotated.jsonl")) as logger:
    for step in range(3):
        logger(Event("demo", "local", step, EventType.ACTION))
    assert opened.call_count == 3
'
```

实验验证先追加后分发、异常中断后续回调、句柄复用与 JSONL 读回，并模拟文件身份变化和路径消失，断言两次重开。真实文件的行缓冲与轮转由文件地图中的两项性能测试覆盖。

### 思考题

1. 运行中途把轨迹文件 `mv` 到别的名字，再在原路径写入一行别的内容，随后继续发布事件。旧文件和新文件各含什么？日志器靠什么发现变化？

   <details>
   <summary>参考思路</summary>

   旧文件保留 rename 前已写入的事件；新文件含外部写入的那一行加上后续事件。日志器每个事件都 `stat()` 当前路径并与打开时 `fstat` 记录的 `(st_dev, st_ino)` 比较，rename 后路径指向新 inode，身份不一致触发 `close()` 并按当前路径重开。`test_trajectory_follows_path_replacement_and_recreation` 逐步断言了这两个文件的内容。

   </details>

2. 为什么桌面服务要在 `record()` 里拦截 `TASK_FINISHED`，在 `finally` 中另行记录？如果订阅者抛异常，`EventStream` 会怎样？

   <details>
   <summary>参考思路</summary>

   终态事件要携带清理后的最终状态（取消/错误判定、最终补丁字符数），提前发布会让 UI 与轨迹记录一个尚未定稿的终态；桌面在 `finally` 里直接记录清洗后的 `TASK_FINISHED`，随后关闭日志器。`publish()` 不捕获异常，订阅者异常会传回发布者，先前回调的结果保留，后续回调跳过。

   </details>

3. 看板怎样区分主 Agent 的第 5 步和 Explorer 子流程的第 5 步？如果某行 JSONL 的 `event_type` 拼错了会发生什么？

   <details>
   <summary>参考思路</summary>

   Explorer 事件属于 `_EXPLORER_EVENTS` 组，载荷带 `parent_call_id` 与 `explorer_step`：加载器按 `parent_call_id` 路由到独立的 `_ExplorerEvents`，用 `explorer_step` 作子步骤号，主时间线只收 `_MAIN_EVENTS`。非法 `event_type`（`EventType(...)` 抛 `ValueError`）或非法 step 的行被记入 `parse_warnings` 并跳过，其余行正常解析——单行损坏不会让整份轨迹不可读。

   </details>

---

上一讲：[01 · 总入口与配置系统](01-cli-and-config.md) / 下一讲：[03 · LLM 网关](03-llm-client.md)
