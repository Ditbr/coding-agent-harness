# 12 · 看板与桌面工作台

[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

这一讲覆盖两个只读/交互界面，它们共享同一套 Python 后端能力。看板（`harness.dashboard`）扫描评测运行目录，把 Run 总览、逐题对比和轨迹回放做成零构建的本地 HTTP 服务或自包含静态导出；桌面工作台（`harness.desktop` + `desktop/`）在同一回环端口上叠加 Studio API，由 Electron 主进程为每个工作区拉起一个 `coding-harness desktop serve` 子进程，提供交互式 Solve、文件管理、沙箱终端与设置中心。上游是第 02 讲的 JSONL 轨迹、第 08 讲的控制器、第 09 讲的评测产物和第 10 讲的 MCP 管理器。[看板包出口](../../src/harness/dashboard/__init__.py) · [桌面包出口](../../src/harness/desktop/__init__.py)

读完本讲，应能回答：看板如何在不解码模型补丁的前提下统计补丁长度；桌面 API 怎样区分"必须带 Token"和"配置了 Token 才校验"的路由；一个指向工作区外的符号链接在哪一层被挡住；Electron 渲染进程如何通过受限 IPC 和同源代理访问指定工作区。

## 2. 文件地图

| 文件 | 核心类型或函数 | 职责 |
| --- | --- | --- |
| [`src/harness/dashboard/loader.py`](../../src/harness/dashboard/loader.py) | `DashboardStore`、`RunOverview`、`TrajectoryView`、`parse_trajectory_file` | 扫描 Run、聚合指标、按需加载补丁与轨迹。 |
| [`src/harness/dashboard/exporter.py`](../../src/harness/dashboard/exporter.py) | `export_dashboard`、`ExportSummary` | 构建静态导出、加锁替换、转义内嵌 JSON。 |
| [`src/harness/dashboard/server.py`](../../src/harness/dashboard/server.py) | `create_dashboard_server`、`serve_dashboard` | 提供只读 GET/HEAD HTTP 服务。 |
| [`src/harness/dashboard/assets/index.html`](../../src/harness/dashboard/assets/index.html) | Overview、Compare、Replay | 原生 DOM/SVG 前端、双语、多主题。 |
| [`src/harness/desktop/server.py`](../../src/harness/desktop/server.py) | `create_desktop_server`、`serve_desktop` | 提供 Studio 和 Dashboard 路由，处理 Host、令牌校验和 SSE。 |
| [`src/harness/desktop/service.py`](../../src/harness/desktop/service.py) | `DesktopStudioService`、`_Redactor`、`_SolveWorkspaceRuntime` | 管理设置、任务、文件、终端与脱敏。 |
| [`src/harness/desktop/budget.py`](../../src/harness/desktop/budget.py) · [`src/harness/desktop/history.py`](../../src/harness/desktop/history.py) | `BudgetLedger`、`DesktopHistoryStore` | 保存跨工作区预算账本和分区会话历史。 |
| [`desktop/main.js`](../../desktop/main.js) | `launchBackend`、`proxyStudio`、`registerIpc` | Electron 主进程管理各工作区后端、协议代理与 IPC。 |
| [`desktop/preload.js`](../../desktop/preload.js) | `contextBridge.exposeInMainWorld` | 暴露主帧 IPC 方法与浏览器、后端会话、更新三类状态订阅。 |
| [`desktop/renderer/app.js`](../../desktop/renderer/app.js) | `api`、`readEvents`、`applySession` | 管理会话流、侧栏、设置与工作区切换。 |
| [`desktop/renderer/i18n.js`](../../desktop/renderer/i18n.js) · [`desktop/renderer/index.html`](../../desktop/renderer/index.html) | `window.HarnessI18n`、五个标签面板 | 定义工作台骨架与双语字典。 |
| [`desktop/updater.js`](../../desktop/updater.js) · [`desktop/diagnostics.js`](../../desktop/diagnostics.js) | `createUpdater`、`makePreview`、`writeDiagnostics` | 处理更新策略、诊断脱敏预览与 ZIP。 |

桌面 Node 测试用 `vm.runInNewContext` 注入 Electron 和 DOM 替身。两项集成测试启动真实后端，覆盖单实例握手、父管道回收和多工作区路由。 [桌面 Node 测试](../../desktop/test/desktop.test.mjs) · [服务端测试](../../tests/test_desktop_server.py) · [预算测试](../../tests/test_desktop_budget.py) · [历史测试](../../tests/test_desktop_history.py)

## 3. 核心数据结构与接口契约

### 看板数据模型（均为 `@dataclass(slots=True)`）

| 类型 | 关键字段 | 说明 |
| --- | --- | --- |
| `RunOverview` | `run_id`、`label`、`group`、`kind`、`model`、`created_at`、`config_tags`、`total`、`resolved`、`pass_at_1`、`non_empty`、`empty_patches`、`loop_exits`、`avg_steps`、`prompt_tokens`、`cached_tokens`、`completion_tokens`、`cache_hit_rate`、`cost_usd`、`cost_cny`、`cost_per_resolved_cny`、`error_taxonomy`、`by_repo`、`has_score`/`has_trajectories`/`has_selection` | 一个 Run 的全部汇总指标；`kind` 为 `selection`/`agent`/`score_only`/`control`。 |
| `InstanceCompareRow` | `instance_id`、`repo`、`per_run` | 逐题对比行；缺席的 Run 用 `status="MISSING"` 占位。 |
| `TrajectoryStep` | `step`、`timestamp`、`reasoning`、`content`、`actions`、`observations`、`compaction`、`errors`、`usage`、`cumulative_prompt_tokens`、`cumulative_cached_tokens`、`step_cache_hit_rate`、`command_latency_ms` | 主时间线的一步。 |
| `ExplorerRunView` | `step`、`mode`、`steps`、`files_read`、`report`、`usage`、`events_count` | 一次 Explorer 子运行，按 `parent_call_id` 分组。 |
| `TrajectoryView` | `steps`、`explorer_runs`、`parse_warnings` | 坏行只记告警不中断解析。 |
| `InstanceDetail` | `run_id`、`instance_id`、`repo`、`summary`、`model_patch`、`selection`、`trajectory` | 单题详情，打开时才读补丁与轨迹。 |

逐题 `summary` 的 `status` 由 `_row()` 按优先级推导：评分 `resolved` → `PASS`；评分类错误 → `ERROR`；空补丁类 → `EMPTY`；明确未解决 → `FAIL`；无评分 → `UNSCORED`。F2P/P2P 只输出 `f2p_passed`/`f2p_total`/`p2p_passed`/`p2p_total` 计数。注意 `_ERRORS` 精确包含 `error`、`evaluation_error`、`timeout`、`runtime_error`、`patch_apply_error`。第 09 讲评分脚本产生的 `patch_apply_failed` 和 `missing_prediction` 不在其中，若补丁长度非零或未知且 `resolved=False`，会落入 FAIL。看板状态不能替代评分脚本的基础设施错误统计。[源码](../../src/harness/dashboard/loader.py)

### 桌面服务契约

`DesktopStudioService(repo=".", runs_dir="runs", *, llm_factory=None, settings_path=None, probe_fn=None, max_concurrent_jobs=4, load_workspace_dotenv=True, restricted=False, no_persist_secrets=False, approval_timeout=120.0)`。关键常量：`_FILE_LIMIT=512 KiB`、`_OUTPUT_LIMIT=128 KiB`、`_SEARCH_LIMIT=200`、`_DIFF_INTERVAL=1.0`、`_FINISHED_JOB_LIMIT=50`、`_JOB_EVENT_LIMIT=2000`、`_SETTINGS_LIMIT=256 KiB`、`_PROBE_LIMIT=64 KiB`、`_PROBE_TIMEOUT=15`。`_Job` 记录 `status`（`running`/`cancelling`/`cancelled` 及控制器终态）、步数、三类 Token、`cost_usd`、`patch`、`events` 环形缓冲与 `discarded_events` 计数。设置按 `llm`/`harness`/`context`/`sandbox` 四节校验，`_SETTING_FIELDS` 为每个字段绑定校验器（如 `temperature` 0–2、`max_tokens` 64–200000、`max_steps` 1–100、`thinking` 枚举 `""/disabled/enabled`）。[源码](../../src/harness/desktop/service.py)

### 设置四节与校验范围（`_SETTING_FIELDS`）

| 节 | 代表字段与范围 |
| --- | --- |
| `llm` | `base_url`、`model`、`temperature` 0–2；`max_tokens` 64–200000（整数）；`timeout_seconds` 5–600；`thinking` 枚举 `""/disabled/enabled`；`api_key`/`api_keys` 走专用校验；`usd_to_cny` 严格大于 0，三个 `*_cost_per_1m_cny` 费率非负。 |
| `harness` | `max_steps` 1–100；`max_cost_usd` >0；可选的 `daily_max_cost_usd` 和 `monthly_max_cost_usd`；`max_consecutive_duplicates` ≥1；`recover_tool_loops` 布尔。 |
| `context` | `keep_recent_observations`/`mask_threshold_chars` ≥0；`compaction_trigger_tokens` ≥1000；`repo_map_max_tokens` 100–20000；`auto_compact` 布尔。 |
| `sandbox` | `backend` 枚举 `local/docker`；`cpu_cores` >0；`pids_limit`/`cmd_timeout_seconds`/`max_output_chars` ≥1；`docker_image`、`memory_limit` 为非空字符串，`pipefail` 为布尔值，`docker_context` 允许空串。 |

环境变量覆盖按节加前缀（`LLM_*`、`HARNESS_*`、`SANDBOX_*`，context 节用 `HARNESS_` 前缀），`cmd_timeout_seconds` 特判为 `SANDBOX_CMD_TIMEOUT`。[源码](../../src/harness/desktop/service.py)

`_Job.snapshot(*, brief=False)` 是任务列表/详情/SSE 终止事件共用的输出契约，所有文本字段先经 redactor：

| 字段 | 说明 |
| --- | --- |
| `job_id`、`repo`、`task`、`model`、`status` | 标识与状态；`status` 为 `running`/`cancelling`/`cancelled` 或控制器终态。 |
| `created_at`、`finished_at` | 起止时间戳。 |
| `steps`、`prompt_tokens`、`cached_tokens`、`completion_tokens` | 步数与三类 Token 累计。 |
| `cost_usd`、`cost_cny` | 保留 6 位小数；CNY 按 `usd_to_cny` 费率换算。 |
| `cache_hit_rate` | `cached/prompt`，无 prompt Token 时为 `None`。 |
| `summary`、`errors` | 摘要与错误列表（返回副本）。 |
| `patch` | 仅 `brief=False` 时附带最终 worktree diff。 |

## 4. 核心流程精讲

### 看板：扫描 → 索引 → 按需加载

```mermaid
flowchart TB
    scan["_discover：os.walk 跳过内部目录、点目录与符号链接"]
    pair["四轮配对：selection 目录 → 嵌套 agent/gen → 平铺 results/-score → 仅评分"]
    index["_build_entry：results/grades/predictions/selections 按 instance_id 对齐"]
    meta["predictions 流式解析：只记 patch_chars 与字节 offset，不解码 model_patch"]
    overview["RunOverview 聚合：状态、Token、费用、错误分类、标签"]
    api["GET /api/runs 与 /api/compare 只返回索引"]
    detail["GET /api/instance：seek(offset) 读单行补丁 + parse_trajectory_file"]
    export["export_dashboard：暂存目录写 overview/compare/明细/manifest + 内嵌 JSON"]
    publish["_publish：锁目录 + 备份替换与失败回滚"]

    scan --> pair --> index --> meta --> overview
    overview --> api --> detail
    overview --> export --> publish
```

`DashboardStore.__init__` 一次性建索引，`list_runs`/`get_run`/`compare_runs` 返回总览深拷贝或逐题行的浅拷贝；`load_instance_detail` 才按偏移读补丁、解析轨迹。`_trajectory_path` 只接受相对 `.jsonl` 路径，且 `_checked_path` 要求 resolve 后仍在该 Run 根目录内。[源码](../../src/harness/dashboard/loader.py)

### 怎么复算一行总览

1. `_build_entry()` 取 results、grades、predictions、selections 的 ID 并集。逐题补丁长度优先取结果字段，缺失才用预测索引。PASS 优先级最高，其次是评分类错误或生成端 `status="error"`，再判空、未解与未评分。跨 Run 再取并集，某 Run 没有这道题才记 MISSING。择优层级按 `selected` 匹配候选编号，不能从 PASS 反推。
2. 总题数、解决数和通过率优先采用评分摘要。缺总数用并集大小，缺解决数且有逐题评分才数 `resolved is True`，缺通过率且分母有效才相除。分仓计数直接来自逐题行，未必和不完整的摘要一致。平均步数忽略缺值。补丁长度未知时只用 PASS/FAIL 推定非空，不能用总数减 EMPTY 代替。
3. 缓存率为 results 中缓存 Token 总量除以提示 Token 总量。两题分别命中 90/100 和 0/900，总览为 9%，逐题百分比平均却会得到 45%。有可用的 `sampling.profiles[].cost_usd` 时优先对这些值求和，否则才汇总 results 的 `total_cost_usd`。两者不能叠加。汇率取建索引时的 `usd_to_cny_rate()`，零提示量或零解决数时相应比率为 `None`。

### 桌面：一次 Solve 请求的完整链路

```mermaid
sequenceDiagram
    participant R as "renderer app.js"
    participant P as "preload 桥"
    participant M as "Electron 主进程"
    participant B as "Python 后端"
    participant W as "Solve worker 线程"

    R->>P: "getSession 请求工作区会话"
    P->>M: "受限 IPC 调用"
    M-->>P: "返回会话与工作区列表"
    P-->>R: "返回当前会话"
    R->>M: "fetch harness-studio://workbench/api/studio/solve/start"
    M->>M: "studioRoute 白名单 + token timingSafeEqual + initiatorOrigin 校验"
    M->>B: "http.request 转发，附 X-Harness-Token"
    B->>B: "Host 回环校验 + hmac.compare_digest + body 帧校验"
    B->>W: "start_solve 建 _Job 并启动线程，返回 202"
    R->>M: "GET solve/jobs/id/events，附上续传游标"
    M->>B: "转发 SSE 请求"
    W->>W: "运行控制器，事件脱敏后入缓冲"
    B-->>M: "事件流与空闲心跳"
    M-->>R: "转发事件流"
    R->>M: "可选 POST solve/jobs/id/cancel"
    M->>B: "转发取消请求"
    B->>W: "设置停止标记，在检查点响应取消"
    W-->>B: "清理资源并记录终态"
    B-->>M: "done 与最终快照"
    M-->>R: "转发终态并结束连接"
```

### SSE 事件协议

`_sse` 先把 `Last-Event-ID` 校验为 1–18 位数字（缺省 `"0"`），再调 `studio._subscribe_job(job_id, after=cursor, heartbeat=10.0)` 拿迭代器。帧格式：普通事件 `id: <sequence>\ndata: <事件 JSON>\n\n`；空闲 10 秒发注释帧 `: heartbeat\n\n` 保活；任务结束后发 `event: done\ndata: <最终快照>\n\n` 并关闭连接。响应头 `Cache-Control: no-cache, no-store`，HEAD 请求只返回响应头。`_events()` 从 `max(cursor, discarded_events) + 1` 开始编号。若已丢弃 100 条，客户端从 80 续传，首条是 101，内存流不会从轨迹文件补发缺口。

事件入库在 `_record`：payload 先整体脱敏；`TASK_STARTED` 附 300 字符的 `task_preview`；每个事件的 usage 累加进任务的 Token 与费用；`ERROR` 事件或 `status="error"` 的观察把消息收进 `job.errors`；带 `metadata.finished` 的观察更新 `summary`。缓冲超过 2000 条时删最旧并 `discarded_events += 1`，逻辑序号不回退。`TASK_FINISHED` 被刻意跳过常规记录路径，等资源清理完成后才发布，终态快照会包含收尾时记录的错误。取消或异常时会尝试重取 diff，读取或写轨迹失败仍可结束任务。[服务端](../../src/harness/desktop/server.py) · [服务层](../../src/harness/desktop/service.py)

## 5. 关键实现细节逐条剖析

### 看板加载器

- **四轮目录配对。** `_discover` 先收集含 `results.jsonl`/`decisions.json`/`summary.json` 等产物的目录，再按优先级消费：包含 `decisions.json` 的 `selection` 目录优先，跳过同一 Run 的 `*-selection` 中间阶段、`agent` 和根目录旧副本，依次在 `score/`、Run 根、`official/` 找评分摘要；嵌套 `agent`（及带兄弟 score 的 `gen` 别名）；平铺目录先查自身再查 `score/`，最后查未消费的 `<name>-score` 兄弟（Week 1 归档特判 `agent-final` → `scored-final`）；最后剩纯评分目录。`_SKIPPED` 跳过 `instances`、`logs`、`trajectories`、`verification-cache`、`tmp`、`__pycache__`。
- **错误归因的回退顺序。** `_taxonomy()` 先找摘要的 `error_taxonomy`，再找配对的归因 JSON、按组名和标签匹配的共享归因，最后尝试旧版同级 `-attribution.md` 计数表。逐题归因按 `category` 计数，已聚合的表只取严格整数值。仅有预测文件不会单独注册为 Run。
- **补丁度量与展示过滤。** `_prediction_row` 手写 JSON 扫描：遇到 `model_patch` 键时用 `_JSON_STRING` 正则量出字符串跨度、按 `_JSON_ESCAPE` 扣掉转义开销得到 `patch_chars`，**不解码也不保留补丁内容**；只保留 `instance_id`、`model_name_or_path` 与行字节 `offset`。`mode == "gold"` 的 Run 直接跳过预测文件。轨迹事件载荷经 `_safe_event_data` 递归剔除 `_TEST_DETAIL_FIELDS`（`patch`、`test_patch`、`fail_to_pass`、`pass_to_pass` 等 14 个键，大小写不敏感），这类过滤只认结构化键，自由文本和模型补丁仍可能含敏感内容。
- **轨迹回放模型。** `parse_trajectory_file` 按 `EventType` 把主事件折叠进 `TrajectoryStep`，Explorer 事件按 `parent_call_id` 归入独立 `ExplorerRunView`；`_finish_steps` 计算累计 Token 与单步缓存命中率，并把 Explorer 用量叠加回主时间线对应步。`_command_latency` 从 `run_command` 观察的 metadata 或 `exit_code=... duration_ms=...` 内容前缀提取时延。
- **配置标签推断。** `config_tags` 从 run_id 小写子串识别 `preflight`/`compaction`/`repomap`/`guardrails`/`fullprefix`/`reasoning`/`explorer`/`nothink`；存在 `sampling.json`、run_id 匹配 `best-of-(\d+|k)` 或任一 selection 的 candidates 多于一个时加 `best-of-k`；run_id 含 `early-exit`、sampling 或任一行 `early_exit is True` 时加 `early-exit`。`kind` 由产物决定：有 decisions 为 `selection`，有 results 为 `agent`，否则 `score_only`；`mode` 为 `gold`/`empty` 时归为 `control`。
- **静态导出。** `export_dashboard` 的 `include_trajectories` 四种模式决定写哪些逐题明细文件（每个 `(run, instance)` 一份 JSON）：

  | 模式 | 行为 |
  | --- | --- |
  | `none` | 不写明细，只有总览与对比。 |
  | `diffs`（默认） | 只写跨 Run 判定有差异的题（`per_run` 状态集合大小 >1），缺席 Run 的 `MISSING` 跳过。 |
  | `top` | 按（有差异、失败类状态 `FAIL/ERROR/EMPTY`、有轨迹）排序取前 `max_trajectories=30` 份明细。 |
  | `all` | 全部非缺席的 `(run, instance)` 组合。 |

  未指定 `run_ids` 时默认排除 `control` 类 Run（全为 control 才回退全选）；`_slug` 用可读前缀（小写消毒后截 64 字符）+ SHA-256 前 16 位避免 run_id 冲突。导出目录与 runs 目录**双向**都不能互为子目录，且输出目录自身不能是符号链接。构建在 `out_dir` 旁的暂存目录完成，`_publish` 先建 `.name.dashboard-lock` 锁目录，旧目录移为备份再替换，失败回滚。内嵌 JSON 的转义分两步：`<(?!/)` 替换为 `\u003c`（防脚本/注释开启），再把 `</` 替换为 `<\/`（防闭合），写入 `<!-- DASHBOARD_STATIC_DATA -->` 标记处的 `<script type="application/json">`。[源码](../../src/harness/dashboard/exporter.py)
  `index.html` 只内嵌 overview、compare 与 manifest。双击文件能看总览和矩阵，详情经 `manifest.instances[run_id][iid]` 定位到 `data/instances/<slug>/<iid>.json`，前端遇到 `file:` 会提示通过 HTTP 访问导出目录。静态站点无需运行 Python 看板 API。只有 `top` 受数量上限约束，平局按题号、Run ID 排序。若 A 为 PASS、B 为 MISSING，`diffs` 只写 A 的明细。即使 A 没有轨迹，也计入 `instances_exported`，只有轨迹非空对象才增加 `trajectories_exported`。

  发布锁只保护替换阶段。旧目录先移走，新目录再移入，中间可能短暂缺少目标目录。替换失败时尝试恢复备份。不能把两次重命名当作一次整体事务。
- **看板 HTTP 边界。** 默认 `127.0.0.1:8765`，非回环 host 必须显式 `allow_remote=True`。只实现 GET/HEAD，`__getattr__` 把其余 `do_*` 方法统一导向 `405`。请求目标取自原始 `requestline`（绕开基类对 `//` 的归一化），`_check_path` 拒绝 `..`、反斜杠与控制字符，`_BAD_ESCAPE` 拒绝非法 `%` 转义。HTML 响应带 CSP（`default-src 'self'`，允许内联脚本/样式，`frame-ancestors 'none'`）。[源码](../../src/harness/dashboard/server.py)

### 桌面后端

- **路由与鉴权分层。** `_dispatch` 先解析 `_target` 再 `_check_host`：Host 若出现须恰好一个且属于 `127.0.0.1`/`localhost`/`[::1]`（可带实际端口），HTTP/1.1 缺 Host 直接 `400`。Studio 路由中 `files/*`、`terminal/*`、`settings`、`settings/test` **始终要求** `X-Harness-Token`（`hmac.compare_digest`）；其余 Studio 路由仅在配置了 Token 时校验；Dashboard 路由不要求 Token。未配置 Token 时，POST 可省略 Origin。若携带则必须唯一，且精确匹配 `http://` 加回环主机和实际端口。配置 Token 后不执行这段 Origin 检查。请求体上限 `_MAX_BODY=256 KiB`，`files/write` 为 `_MAX_WRITE_BODY=560 KiB`；拒绝 `Transfer-Encoding` 与畸形头，socket 超时 15s。`ValueError`/`PermissionError` 的响应文本经 `_Redactor` 脱敏，未知异常一律 `500` 不带内部细节。[源码](../../src/harness/desktop/server.py)

桌面只允许绑定 `127.0.0.1`、`::1` 和 `localhost`，最后一个实际固定到 IPv4 回环。路径解析后，非法 Host 或 Origin 返回 403，缺少或重复认证头、令牌不匹配或强制认证却未配置返回 401。鉴权后才读请求体，要求单一十进制 Content-Length，超限 413、读取超时 408、短读或非对象 JSON 400，零字节作为空对象。任务冲突返回 409。下表未写前缀的 Studio 路由均相对于 `/api/studio/`。

| 方法 | 路由 | 处理 |
| --- | --- | --- |
| GET/HEAD | `/`、`/index.html`、`/dashboard`、`/dashboard/` | 看板 HTML（CSP 的 `frame-ancestors` 改为 `harness-studio://workbench`）。 |
| GET/HEAD | `/api/runs`、`/api/compare`、`/api/instance`、`/api/runs/<id>/instances[/<iid>]`、`/api/runs/<id>/trajectories/<iid>` | 复用 `DashboardStore`；run_id 可含斜杠，用 `/instances/` 与 `/trajectories/` 中 `rfind` 更大者切分。 |
| GET/HEAD | `/api/studio/status`、`settings`、`solve/jobs`、`solve/jobs/<id>`、`pool/status`、`mcp/config-example` | 状态、设置快照、任务列表/详情、池状态、MCP 示例配置。 |
| GET/HEAD | `/api/studio/solve/jobs/<id>/events` | SSE：`Last-Event-ID` 限 1–18 位数字，心跳 `_HEARTBEAT=10.0` 秒，结束发 `event: done` 附快照。 |
| GET/HEAD | `/api/studio/files/list`、`files/read`、`terminal/status` | 工作区只读访问。 |
| POST | `/api/studio/solve/start` | `202` + 任务快照；`repo`、`max_steps`、`max_cost_usd`、`thinking`、`with_compaction`、`with_loop_recovery` 不得显式传 `null`，`explorer_mode` 可为 `null`、`preflight` 或 `tool`。 |
| POST | `solve/jobs/<id>/cancel`、`settings`、`settings/test`、`mcp/discover`、`pool/gc` | 取消、设置更新、连接探测、MCP 发现、容器回收。 |
| POST | `files/write`、`files/mkdir`、`files/rename`、`files/delete`、`terminal/exec`、`terminal/cancel` | 工作区写操作与终端，文件变更与终端执行要求信任，取消无此检查。 |

- **文件边界：逐分量 openat。** 文件 API 调用 `_workspace_parts(..., dotenv=True)`，拒绝绝对路径、反斜杠、NUL 与 `..`，保护 `.git` 与 `.env*`。`_workspace_directory` 从工作区根 fd 出发，每个分量用 `O_RDONLY|O_DIRECTORY|O_NOFOLLOW` 相对父 fd 打开——路径中任何符号链接都会失败。`read_file` 再以 `O_NOFOLLOW|O_NONBLOCK` 打开文件并 `fstat` 校验：必须是常规文件且 `st_nlink == 1`（**硬链接同样拒绝**），大小 ≤512 KiB。写入走临时文件 + `fsync` + `os.replace` 并保留原 mode；重命名用 `renameatx_np(RENAME_EXCL)`（macOS）或 `renameat2(RENAME_NOREPLACE)`（Linux）原子防覆盖；删除先整树后序遍历检查保护路径，再第二遍真正删除。
- **终端沙箱。** `_terminal_argv` 在 macOS 用 `sandbox-exec` 的 `(deny default)` profile：只读系统路径与工作区，只写工作区与 `/dev/null`，spawn 后先用 `pwd -P` 复核物理 cwd 再执行命令；Linux 用 `bwrap --unshare-all --die-with-parent`，系统目录只读绑定。子进程环境只有 `PATH=os.defpath`、`HOME`/`TMPDIR`=工作区、`LANG`，并经 `_clean_subprocess_env` 剔除名字含 `KEY|TOKEN|SECRET|PASSWORD|AUTH` 的变量。超时 1–300 秒（默认 60），输出捕获上限 128 KiB；取消先对进程组 `SIGTERM`，0.25 秒后 `SIGKILL`。缺少平台沙箱时普通命令拒绝执行。独立的字面量 `cd` 由服务逐分量检查并更新 cwd，不启动 shell。同一时刻只允许一个终端命令，否则 `SolveConflictError`（HTTP 409）。
- **凭据脱敏。** `_secrets()` 汇集会话 Token、LLM 密钥池、base_url 中的 userinfo/查询参数，以及环境中名字匹配密钥模式且长度 ≥8 的值。`_Redactor` 为每个密钥生成原文、URL 编码（`quote`/`quote_plus`）与两种 JSON 转义变体，按长度降序拼正则；`terminal_output` 在截断边界处额外扫描跨越边界的密钥变体，避免截断把密钥劈成两半漏出。设置更新时活跃任务与终端的 redactor 会热刷新。
- **Solve 并发与取消。** `start_solve` 在 `_changed` 条件锁内检查 `_closing` 与 `max_concurrent_jobs`（默认 4），每个工作区一把 `WeakValueDictionary` 管理的 Git 锁。`_SolveWorkspaceRuntime` 继承本地运行时：保护 `.git`/`.env*`/设置文件，`start_solve` 强制 `backend="local"`。`run_command` 清洗环境并移除 `BASH_ENV` 后运行 Bash，按配置启用 `pipefail`，不走终端的 `_terminal_argv` 沙箱。文件 API 的保护规则不能外推到任意 shell 命令，超时退出码 124。取消用 `_SolveCancelled(BaseException)` 穿透 Agent/Explorer 中捕获 `Exception` 的工具处理器；`_CancellableLLM`/`_CancellableTools` 在每次调用前检查停止事件。事件缓冲保留最近 2000 条，`discarded_events` 让 SSE 序号连续；终态事件在资源清理后发布，取消或出错时以最终 worktree diff 收尾。轨迹写入 `trajectories_dir/desktop/<job_id>.jsonl`。
- **设置持久化。** `_settings_file` 要求路径非符号链接、不含保护分量，且在任一父 Git 仓库中 `ls-files` 确认未被跟踪；`_read_settings` 要求常规文件、`st_nlink==1`、mode 恰为 `0600`；`_write_settings` mkstemp + `fchmod 0600` + `fsync` + `os.replace`。合并顺序为内置默认 ← 环境（`ChainMap(os.environ, 工作区 dotenv)`）← 已保存覆盖；CNY 费率按 `usd_to_cny` 换算回 USD 字段。`_validate_public_settings` 禁止非密钥字段夹带密钥，首个密钥长度大于 8 且提示不会再触发脱敏时才显示末 4 位，否则已配置时显示 `configured`。`clear_api_key` 和 `clear_api_keys` 删除对应覆盖，`reset` 清空覆盖，环境默认值仍可能生效。设置文件必须在 runs 目录之外。

- **连接探测与容器池。** `settings/test` 用 `BoundedSemaphore(4)` 限制并发探测，把 base_url 的路径拼上 `/models` 发 GET：`_probe_models` 用 `ProxyHandler({})` 禁代理、`_NoRedirect` 禁跳转，响应体限 `_PROBE_LIMIT=64 KiB`，整体受 `_PROBE_TIMEOUT=15` 秒 deadline 约束，并检查目标模型是否出现在列表中；错误经 redactor 脱敏。`pool_status` 用 `TunnelHealthMonitor(failure_threshold=1).probe_once()` 探测 Docker 可达性并列出容器；`pool_gc(dry_run=True, max_age=1800)` 经 `ZombieReaper` 回收超龄容器，报告同样脱敏。两者都复用第 05 讲的池组件，桌面只做薄封装。
- **看板 HTTP 路由与错误映射。** 独立看板服务的路由：`/` 与 `/index.html` 返回 HTML；`/api/runs` 返回总览列表；`/api/compare?runs=a,b` 返回逐题矩阵；`/api/instance?run=&instance=` 返回单题详情；`/api/runs/<id>/instances/<iid>` 是 REST 风格别名。异常统一映射：`ValueError` → `400`、`KeyError` → `404`、`OSError` → `500`，JSON 响应带 `nosniff`。桌面后端在同一 `DashboardStore` 上追加 `/api/runs/<id>/instances` 列表与 `/api/runs/<id>/trajectories/<iid>` 轨迹端点。[看板服务](../../src/harness/dashboard/server.py) · [桌面服务](../../src/harness/desktop/server.py)

### 受限模式与 CLI 边界

`restricted=True` 跳过工作区 dotenv。`_require_trusted_workspace()` 在服务层拒绝写文件、创建目录、重命名、删除、执行终端命令、启动 Solve 和 MCP 发现，HTTP 返回 403。读取与列目录仍需满足令牌和路径限制。终端状态、取消、MCP 示例、连接探测及池管理没有统一信任检查。尤其 `pool/gc` 默认只预览，显式关闭 dry-run 可以触发清理。设置更新仅在需要持久化变更且文件位于工作区内时要求信任，内存或外部设置仍可更新。受限模式不能替代认证。

[CLI 入口](../../src/harness/__main__.py) 的 `dashboard serve` 可用 `--allow-remote` 开放无认证看板，`desktop serve` 没有该开关，默认端口 0，从 `--token-env` 指定的变量取令牌，默认变量名为 `HARNESS_DESKTOP_TOKEN`。`dashboard export` 要求 `--out`，`--runs` 接受已注册 ID 或解析后对应注册项的目录，按首次出现去重。三者正常结束返回 0，参数错误或入口捕获的配置、I/O 错误返回 2。

### Electron 三层隔离

**先区分工作区标识与会话凭据。** `setWorkspace()` 规范化目录，以路径 SHA-256 的前 16 位十六进制作为 ID。已打开则切换，打开中检查存活与关闭中的总数，同 ID 重开需等待旧实例清理。未信任时 `findExecutable()` 排除工作区虚拟环境及解析后指向该环境的别名。可信目录且未禁用 dotenv 才允许加载其配置。

`currentSession()` 把各工作区的 ID、API 地址、令牌和信任状态交给受信任主帧。`applySession()` 按 ID 保存视图并清理关闭项，后台刷新任务列表时显式传对应令牌。主进程按 **64 位小写十六进制令牌** 选择后端，即使切换了当前标签，旧请求也不会自动改投新工作区。关闭再打开同一目录会生成新令牌，旧令牌返回 401。来源不符返回 403，退出中返回 503。设置同步由 `withBackendSettings()` 串行协调，先写目标，再用各自令牌转发给其他实例，已关闭的同伴不计失败。

- **主进程。** 注册特权协议 `harness-studio`（standard/secure/fetch/stream），`studioRoute` 正则白名单之外的 API 路径一律 404。每个工作区（上限 `MAX_WORKSPACES=6`）spawn 一个后端：`desktop serve --host 127.0.0.1 --port 0 --settings-file <userData>/harness-config.json --token-env HARNESS_DESKTOP_TOKEN --print-ready-json`，非信任模式追加 `--restricted` 与 `--no-workspace-dotenv`。会话 Token 为 `crypto.randomBytes(32)` 的 hex；`handshake` 只接受 10 秒内、换行位置不超过 4096 个 JS 字符串码元的首行 JSON，校验 host/port/pid/url 一致。`proxyStudio` 用 `timingSafeEqual` 按 Token 定位工作区，要求 `initiatorOrigin === studioOrigin`，只转发 GET/POST，响应 Content-Type 限 json/toml/event-stream 并加 sandbox CSP。设置 POST 成功后向所有存活工作区广播同一份已校验更新，任一失败回 `502`。
- **preload。** 仅当 `process.isMainFrame` 且 URL 恰为 `harness-studio://workbench/index.html` 时暴露 `harnessDesktop`：涵盖工作区、受管凭据、预览、更新和诊断操作，状态订阅为 `onBrowserState`、`onSessionChanged`、`onUpdateState`。主进程 `ipcMain.handle` 再校验 `event.sender`、`senderFrame` 与帧 URL，双重把关。
- **工作区 `.env` 是数据，不是配置。** 主进程用 Node 内置 `util.parseEnv` 把工作区 `.env` 解析成键值对注入后端子进程环境，但跳过保护键：`PATH`/`PATHEXT`/`SYSTEMROOT`/`COMSPEC`、`NODE_*`/`ELECTRON_*`/`LD_*`/`DYLD_*`/`PYTHON*` 前缀，以及 `HARNESS_BIN`/`HARNESS_REPO`/`HARNESS_DESKTOP_TOKEN`——仓库内容不能劫持可执行文件查找、动态链接器或会话凭据。shell 环境优先于 `.env`（与 dotenv 默认行为一致）；读取失败（非 ENOENT）直接报错而不是静默降级。
- **看板前端零依赖。** `assets/index.html` 是单文件原生 DOM/SVG 应用：Overview/Compare/Replay 三视图、多主题（含 dark 别名）、中英切换；无 `innerHTML`、无外网 CDN。静态导出时把数据 JSON 写进 `<!-- DASHBOARD_STATIC_DATA -->` 标记处，`file://` 直开即可用。嵌入工作台时通过 `message` 事件接收 `harness:set-lang`/`harness:set-theme`，并校验 `event.source === window.parent` 与 origin（`harness-studio://workbench` 或同源）。[前端](../../src/harness/dashboard/assets/index.html)
- **渲染器。** 窗口 `webPreferences` 为 `contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true`；导航守卫只放行指向已知后端 origin 的 `/dashboard` 子帧。页面 CSP 限制 `connect-src` 为自身，`frame-src` 只允许 IPv4 回环 HTTP。`app.js` 的 `api()` 同源 fetch 并附 `X-Harness-Token`，SSE 断线用 `Last-Event-ID` 续传；Dashboard iframe 通过 `postMessage`（`harness:set-lang`/`harness:set-theme`）同步语言与主题，看板侧校验 `event.source === window.parent` 且 origin 为工作台或自身。内置浏览器预览是每工作区独立 partition 的沙箱 `WebContentsView`，权限请求全拒、下载拦截、仅 http/https。退出时 `before-quit` 等待设置写入、预览销毁与后端子进程回收：POSIX 按进程组及自建组的后代 `SIGTERM`，2 秒后 `SIGKILL`；Windows 用 `taskkill /T` 升级 `/F`。[主进程](../../desktop/main.js) · [preload](../../desktop/preload.js) · [渲染器](../../desktop/renderer/app.js)

## 6. 与项目实验/演进的关联

- **扫描与导出实测。** 105 个真实 Run 的验收扫描用时 167 ms（复测 232.8 ms）；五组数据的 `diffs` 导出覆盖 50 题、24 题跨组判定有差异，生成 120 份逐 Run 明细、72 条轨迹、124 个文件。前端 0 处 `innerHTML`、0 个外网 CDN，`file://` 直开可看总览与对比矩阵。[学习笔记 Week 5](../../learn.md) · [Week 5 开发日志](../devlog-week5.md)
- **零泄露边界延伸到展示层。** 跳过 Gold 预测、F2P/P2P 只展示计数、轨迹事件剔除测试细节字段，与评分链路的隔离一致。[学习笔记 Week 7](../../learn.md) · [架构报告](../architecture-and-benchmark-report.md)
- **真实归档的旗舰展示。** Week 8 从六组真实归档导出 **210** 份逐题详情与轨迹，产出两张 1440×1080 截图：总览图含六组指标与通过率/成本 Pareto 曲线，对比图含 V0.3 与 V0.4 Preflight 的判定矩阵及双侧模型 Diff。[Week 8 开发日志](../devlog-week8.md)
- **桌面 v1.3.0。** 暗色 Studio 布局、中英切换、模型设置与测试连接、工作区信任对话框均来自该版本的设计；安全边界（回环 + 令牌、`.env` 数据化解析、渲染隔离、退出回收）在指南中有对应描述。[桌面指南](../desktop-guide.md)

### 独立桌面端架构演进（Stage 1–6）

#### Stage 1 · 内嵌后端与父进程退出清理

[后端构建脚本](../../scripts/build_desktop_backend.py) 的 `build_backend()` 在临时目录用 PyInstaller `--onedir` 冻结调用 `harness.__main__.main()` 的薄入口，收集 Dashboard HTML，验证资源后替换 `desktop/build/backend/`。`write_manifest()` 记录版本、平台、架构和入口 SHA-256，`verify_bundle()` 复验入口文件及摘要。[桌面打包配置](../../desktop/package.json) 通过 `build.extraResources` 把整个目录放到应用资源的 `backend/` 下，入口为 `coding-harness`，Windows 为 `coding-harness.exe`。

[主进程](../../desktop/main.js) 的 `findExecutable()` 在打包态只调用 `bundledBackendExecutable()`，检查入口真实路径、可执行性及已有清单中的入口名和平台。构建侧的 `verify_bundle()` 负责 SHA-256 复验。开发态才查外部 CLI，受限工作区排除工作区虚拟环境。每个工作区由 `launchBackend()` 启动独立后端并以 `handshake()` 验证首行回环握手。

`launchBackend()` 打开 stdin 管道并传入 `--parent-watch-stdin`。[桌面服务入口](../../src/harness/desktop/server.py) 的 `serve_desktop()` 启动 `watch_stdin()` 线程，父进程结束导致 EOF 时关闭 HTTP 服务，经 `_DesktopServer.server_close()` 调用 `DesktopStudioService.shutdown()` 取消任务与终端并关闭历史库。主动关闭由 `stopBackend()` 结束管道，并按平台走 `stopPosix()` 的进程组回收或 `stopWindows()` 的进程树清理。

#### Stage 2 · 钥匙串、危险命令审批与防漂移撤销

[主进程](../../desktop/main.js) 在 `withBackendSettings()` 协调的设置与启动流程中执行 `migrateCredentials()`。凭据按规范化模型服务地址绑定，`credentialId()` 生成条目标识，`storeCredentials()` 用 Electron `safeStorage` 写入 `credentials.enc.json`，回读并验证解密内容后才由 `removeLegacyCredentials()` 移除 `harness-config.json` 的旧字段。密钥服务不可用、锁定或 Linux 只提供 `basic_text` 时，新凭据可仅在内存使用。启动后端时用 `HARNESS_DESKTOP_NO_PERSIST_SECRETS` 启用受管凭据模式，通过 `syncCredentials()` 和 `sendCredentials()` 向后端内存同步。

启用 `require_command_approval` 时，[服务层](../../src/harness/desktop/service.py) 的 `_approve_command()` 调用 `classify_command_risk()`，对需审批的命令生成一次性请求。Solve 通过 `approval_required` 和 `approval_resolved` 事件通知渲染器，终端审批通过 `GET /api/studio/approvals` 轮询。决定由 `POST /api/studio/approvals/{id}/decision` 提交给 `decide_approval()`，只接受 `allow_once` 或 `deny`。超时、取消和断连可终止等待。

`DesktopStudioService._run_solve()` 为 Git 工作树创建任务前检查点，`_SolveWorkspaceRuntime.end_snapshot()` 保存任务结束时的 HEAD、暂存区和工作树。`rollback_job()` 通过 `rollback_if_unchanged()` 在锁内重算并核对三者，全部一致时才调用 `LocalWorkspaceRuntime.rollback()`。任务结束后的外部改动会使撤销失效，避免覆盖用户工作。文件恢复范围为 Git 快照所记录的内容。 [服务层](../../src/harness/desktop/service.py) · [本地运行时](../../src/harness/runtime/local.py)

[预算账本](../../src/harness/desktop/budget.py) 的 `BudgetLedger` 让各工作区后端共享设置目录中的 `budget.sqlite`。服务层的 `_SolveBudget` 检查单任务额度，`OpenAICompatibleClient` 在每次模型请求尝试前预留费用。`BudgetLedger.reserve()` 在 `BEGIN IMMEDIATE` 事务中以整数微美元检查 UTC 日、月限额，`settle()` 和 `release()` 通过请求 ID 更新尚未结算的记录。对账标记或账本损坏会阻断模型请求。 [桌面服务](../../src/harness/desktop/service.py) · [模型客户端](../../src/harness/llm/client.py)

#### Stage 3 · 原生包、验签与平台能力

[打包配置](../../desktop/package.json) 定义 macOS `dir`、`dmg`、`zip`，Windows `nsis`，Linux `AppImage` 和 `deb`。[发布工作流](../../.github/workflows/release.yml) 在 macOS arm64、macOS x64、Windows x64、Linux x64 分别构建并核对原生后端及安装包。macOS 作业核对签名、架构、公证票据，Windows 作业核对 Authenticode，Linux 作业核对包内容与校验资产。

Windows 的 `LocalWorkspaceRuntime.run_command()` 经 `_resolve_shell_argv()` 选择可用 Shell，独立的 Studio Files 和 Terminal 面板仍受 POSIX 能力限制。终端的 `_terminal_argv()` 在 macOS 和 Linux 分别走 `sandbox-exec` 和 `bwrap`。平台签名、洁净机安装和各端能力矩阵需用最终候选版实测。 [本地运行时](../../src/harness/runtime/local.py) · [桌面服务](../../src/harness/desktop/service.py) · [发布签核单](../release-signoff-template.md)

#### Stage 4 · 易懂的界面与会话持久化

[渲染器](../../desktop/renderer/app.js) 用 `applyUiMode()` 切换标准与开发者模式，用 `errorNoticeNodes()` 把错误代码映射成双语提示和可点击操作。服务层 `_project_verification()` 根据 Node.js、Go、Rust 或文档目录给出验证指引，Python 项目仍可使用 Python 验证工具。

[历史库](../../src/harness/desktop/history.py) 与预算账本同处设置目录。独立的 `history.sqlite` 由 `DesktopHistoryStore` 管理，`workspace_key()` 对解析后的工作区路径取 SHA-256。`DesktopStudioService._record()` 将脱敏事件交给 `append_event()`，任务快照由 `upsert_job()` 保存，包含最终 Diff 与费用快照。`recover_workspace()` 将此前的运行中任务恢复为 `interrupted`，恢复项只展示历史并禁用旧撤销句柄。`clear_history()` 调用 `clear_workspace()`，保留活跃任务和费用账本。历史库进行支持的版本迁移前以 `_backup()` 保存副本，降级时尝试保留只读历史。 [桌面服务](../../src/harness/desktop/service.py)

#### Stage 5 · 分渠道更新、后端自愈和双重脱敏诊断

[更新器](../../desktop/updater.js) 的 `updatePreferences()` 解析 stable/beta 偏好和设备灰度分桶，主进程负责持久化。`createElectronAdapter()` 把 stable 映射到 `latest`，beta 映射到 `beta`。`createUpdater()` 仅接受更高的有效版本，`rollout()` 根据发布元数据或说明中的比例和暂停标记决定设备资格，安装前重新获取候选并复验摘要。下载验证还包括 Windows 发布者签名和 macOS 原生更新器签名检查。Linux AppImage 支持更新，Debian 包走手动安装。

[主进程](../../desktop/main.js) 的 `prepareUpdateInstall()` 等待写入、检查运行中的任务、提示保存草稿并回收后端，由 `backupUpgradeData()` 保全数据库及剩余 WAL，AppImage 还保留 `previous.AppImage`。`initializeUpdater()` 和 `checkUpdateStartup()` 检测回退、启动或迁移异常，必要时落实对账标记并发出恢复提示。按桌面指南可验签后手动装回上一版，再检查历史和费用。 [桌面指南](../desktop-guide.md#历史恢复与回退)

后端退出后，`backendExited()` 清空当前令牌并广播 `recovering`。`recoverWorkspace()` 先回收旧实例，再尝试重新握手。短期连续故障最多自动重启一次，最终进入 `crashed` 时可通过 `restartWorkspace()` 手动重启。`applySession()` 保存并恢复本窗口的草稿与视图，`clearStaleApprovals()` 清除失效审批，重启会签发新令牌。 [主进程](../../desktop/main.js) · [渲染器](../../desktop/renderer/app.js)

诊断采用两层脱敏。Python 的 `DesktopStudioService.record_diagnostic_stage()` 和 `DesktopStudioService.diagnostics()` 仅汇总预定义阶段与错误，并经 `_Redactor`、`redact_api_keys()`、`redact_diagnostic_text()` 处理摘要。Electron 的 `previewDiagnostics()` 只询问在线后端，由 `makePreview()` 再校验版本、枚举与字段，并用 `diagnosticRedactor()` 处理字符串。离线工作区仅保留受允许的状态和退出信息。用户可在 `#diagnostics-modal` 中预览 `manifest.json`、`summary.json`、`workspaces.json`，确认路径后 `exportDiagnostics()` 调用 `writeDiagnostics()` 局部暂存并写成 ZIP。 [Python 服务](../../src/harness/desktop/service.py) · [通用脱敏](../../src/harness/config.py) · [主进程](../../desktop/main.js) · [ZIP 实现](../../desktop/diagnostics.js)

#### Stage 6 · 标签触发构建、草稿发布与人工签核

[发布工作流](../../.github/workflows/release.yml) 的 `verify` 检查受保护的 `v*` 标签、桌面版本并运行质量门禁。`build-matrix` 在四个原生目标构建与验证后，由 `stage_target()` 暂存允许的资产。`assemble-draft` 通过 `assemble()` 核对提交、架构和更新资产，合并 macOS 更新清单，生成 `SHA256SUMS.txt` 和 `RELEASE_RECORD.json`，再上传 GitHub Releases 草稿。 [发布验证脚本](../../scripts/verify_release_bundle.py) · [校验和脚本](../../scripts/generate_release_checksums.py)

`publish-release` 依赖 `release-approval` 环境。`approval_reviewer()` 要求真人审核意见匹配封存发布记录的 SHA-256，`verify_publish()` 复验草稿下载的资产及发布记录后，工作流再公开草稿。QA 用草稿原包填写签核单，仓库的标签保护、必需审核者和发行不可变设置由发布负责人配置。 [发布验证脚本](../../scripts/verify_release_bundle.py) · [发布签核单](../release-signoff-template.md) · [上线计划](../consumer-launch-plan.md)

## 7. 关键设计取舍与常见坑

- **索引与详情分离。** 扫描阶段只保留元数据与字节偏移，补丁和轨迹按需读取，减少首屏解析量，扫描仍随文件数量和体积增长；代价是 `predictions.jsonl` 被外部改写后偏移可能失效，`load_instance_detail` 因此重读该行并复核 `instance_id`，不匹配就返回空补丁。
- **`st_nlink == 1` 挡的是硬链接。** `O_NOFOLLOW` 只防符号链接；工作区内一个指向外部敏感文件的硬链接没有链接语义，必须靠链接计数拒绝。设置文件读取同样校验。
- **看板与桌面共用 HTML，但 CSP 不同。** 独立看板 `frame-ancestors 'none'`；桌面后端把它替换为 `frame-ancestors harness-studio://workbench`，只允许工作台嵌入。直接复用字符串而不经模板引擎，是为了保持零构建。
- **Token 校验分两档。** 文件/终端/设置始终要求 Token（即使服务未配置也拒绝），防止未鉴权部署暴露写能力；其余 Studio 路由允许无 Token 的纯本地使用。Electron 侧总是生成 Token，两层校验叠加。
- **取消用 `BaseException`。** Agent 与 Explorer 的工具处理器会捕获 `Exception` 继续循环，普通异常无法可靠中止；`_SolveCancelled` 继承 `BaseException` 才能穿透。相应地，worker 的 `finally` 必须无条件发布终态事件并回收资源。
- **SSE 序号与缓冲 eviction 解耦。** 事件缓冲只留 2000 条，但 `discarded_events` 让逻辑序号单调递增，`Last-Event-ID` 续传不会因裁剪而错位；任务历史只保留最近 50 个完成任务，活跃任务永不驱逐。
- **run_id 含斜杠的路由切分。** Run ID 常形如 `week5/agent-xxx`，REST 路径 `/api/runs/<id>/instances/<iid>` 不能简单 `split("/")`。桌面后端分别找 `/instances/` 与 `/trajectories/` 的 `rfind` 位置，取更大者切分，避免 run_id 内部恰好含这些子串时切错。
- **握手校验 pid 的平台差异。** Electron `handshake` 要求 ready JSON 的 host/port/url 与 spawn 参数一致；pid 在 POSIX 必须等于子进程 pid，Windows 上允许不同（包装进程可能再派生实际后端）。只信首行、首行长度按 JS 字符串计且不超过 4096、10 秒超时，防止恶意或挂死的"后端"接管工作区。
- **设置广播的失败语义。** 主进程把一份已校验设置 POST 给所有存活工作区，任一失败即回 `502` 并提示部分更新——各工作区后端是独立进程，没有共享事务，宁可暴露不一致也不静默吞掉失败。
- **dotenv 有两套解析器，职责刻意不同。** Electron 主进程把 `.env` 当数据解析后注入后端子进程环境（保护键跳过）；Python 服务层的 `_dotenv` 把解析结果挂进 `ChainMap`，只用于设置字段合并，且受限模式完全跳过。两边都不执行 shell 语法——`.env` 里的 `$(...)` 或反引号只是字面量。两层各自把关，受限模式的"不加载工作区 dotenv"承诺才不会被其中一层破坏。
- **Electron 测试不需要 GUI。** `desktop.test.mjs` 用 `vm.runInNewContext` 给 `main.js` 注入 `app`/`protocol`/`BrowserWindow` 等替身，纯 `node --test` 即可跑；两项真实后端集成用例 spawn `.venv/bin/coding-harness desktop serve` 在回环端口验证握手、Token 强制与 SIGTERM 清理，并先剔除环境中的 `LLM_*`/`HARNESS_*`/`SANDBOX_*` 变量。需要 GUI 的是 `npm --prefix desktop start` 的手工验收，不是测试。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`loader.py`](../../src/harness/dashboard/loader.py)：`_discover` → `_prediction_row` → `_row` → `parse_trajectory_file` | 四种目录布局如何配对？补丁长度为何不用解码？Explorer 子时间线怎样归组？ |
| 2 | [`exporter.py`](../../src/harness/dashboard/exporter.py) + [`server.py`](../../src/harness/dashboard/server.py) | 静态包如何防脚本注入与发布竞争？HTTP 层拒绝了哪些路径形态？ |
| 3 | [`desktop/server.py`](../../src/harness/desktop/server.py)：`_dispatch` → `_check_host` → `_authenticate` → `_sse` | 哪些路由必须带 Token？SSE 的心跳与终止事件何时发出？ |
| 4 | [`desktop/service.py`](../../src/harness/desktop/service.py)：`_workspace_directory` → `read_file`/`write_file` → `exec_terminal` → `_run_solve` | 符号链接与硬链接各在哪一步被挡？取消如何穿透工具循环？ |
| 5 | [`desktop/main.js`](../../desktop/main.js)：`launchBackend` → `handshake` → `proxyStudio` → `registerIpc` | 后端握手校验了什么？渲染进程的请求经过几道来源检查？ |
| 6 | [`desktop/test/desktop.test.mjs`](../../desktop/test/desktop.test.mjs) 与 [`tests/test_desktop_server.py`](../../tests/test_desktop_server.py) | Node 侧如何模拟 Electron API？Python 侧的终端沙箱用例为何能自动跳过？ |

从仓库根目录运行，使用项目 `.venv` 和支持 `--test-skip-pattern` 的 Node.js。看板测试只构造临时合成产物。Desktop 选取无需 Git 工作区夹具的 CLI 参数测试，再用临时空目录验证受限模式。Node 只跑内存替身和前端测试，排除两个真实后端集成用例。

```bash
env -i PATH="$PATH" .venv/bin/python -B -m pytest -p no:cacheprovider -o tmp_path_retention_policy=none -q tests/test_dashboard_loader.py tests/test_dashboard_server.py
env -i PATH="$PATH" .venv/bin/python -B -m pytest -p no:cacheprovider -o tmp_path_retention_policy=none -q tests/test_desktop_server.py::test_desktop_cli_validation
env -i PATH="$PATH" .venv/bin/python -B -c 'from tempfile import TemporaryDirectory; from harness.desktop.service import DesktopStudioService; from unittest import TestCase; d = TemporaryDirectory(); s = DesktopStudioService(d.name, d.name, restricted=True); TestCase().assertRaises(PermissionError, s.start_solve, "demo"); s.shutdown(); d.cleanup()'
env -i PATH="$PATH" node --test --test-skip-pattern='real Harness|real workspace pool' desktop/test/desktop.test.mjs
```

第三条命令验证受限模式在调用模型前拒绝 Solve。全量 `npm --prefix desktop test` 本轮通过 63 项，包含两项真实后端集成测试和 Stage 5 渲染层回归。测试阶段无需 Electron GUI。

## 9. 思考题

1. 某 Run 的 `predictions.jsonl` 里有一行 `model_patch` 长达数 MB。`DashboardStore` 建索引时会把它读进内存吗？`patch_chars` 是怎样算出来的？

   <details>
   <summary>参考思路</summary>

   不会保留内容。`_prediction_row` 用 `_JSON_STRING` 正则量出字符串的原始跨度，减去引号与 `_JSON_ESCAPE` 匹配到的转义开销得到字符数，只记录 `instance_id`、`model_name_or_path` 和该行字节偏移。整行仍会被读入以推进解析，但补丁字符串不被解码或驻留；详情请求才 `seek(offset)` 重读单行。

   </details>

2. 桌面服务未配置 Token（`auth_token=None`）。此时 `GET /api/studio/status`、`GET /api/studio/files/read`、`POST /api/studio/solve/start` 各会发生什么？

   <details>
   <summary>参考思路</summary>

   `status` 正常返回（非强制鉴权路由且未配置 Token）。`files/read` 返回 `401`——workbench 路由 `required=True`，无 Token 即拒绝。`solve/start` 走 `_authenticate(required=False)` 放行鉴权，但 POST 无 Token 时还要通过本地 Origin 检查；省略 Origin 也能通过。后续还会校验信任状态、任务参数、并发上限及模型配置。

   </details>

3. 工作区里有一个符号链接 `link -> /etc`，以及一个指向工作区外文件的硬链接 `hard`。`files/list`、`files/read` 分别如何表现？删除含符号链接的目录会跟随链接吗？

   <details>
   <summary>参考思路</summary>

   `list` 的 `_file_entry` 用 `follow_symlinks=False` stat，符号链接非常规文件/目录，直接不显示；`read` 打开目录分量时 `O_NOFOLLOW` 使 `link/...` 路径失败，直接读 `hard` 则被 `st_nlink != 1` 拒绝。`_workspace_tree` 后序遍历不跟随符号链接，且遇到保护名提前报错；删除只作用于工作区内的真实条目。

   </details>

---

上一讲：[11 · CI 自愈](11-ci-healer.md) / 返回：[模块化学习导航](README.md)
