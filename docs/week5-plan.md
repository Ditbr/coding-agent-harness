# Week 5（第五阶段）执行计划：生产级异步并发沙箱池 + 交互式轨迹回放与消融对比看板

> 本阶段目标（最高完整度版）：**把批跑与评测底座升级为生产级异步并发沙箱池（配额预算 + 仓库错峰 + 僵尸容器 GC + 隧道健康自愈 + 白天分段优雅停机），并落地零前端构建依赖的交互式轨迹回放与消融对比看板（支持本地懒加载服务 + 离线静态导出），同时为 Week 6 GitHub Webhook 异步队列与 Week 8 技术白皮书提供直接底座。**
>
> 关联文档：[总执行计划](../plan.md) · [Week 4 计划](week4-plan.md) · [Week 3 计划](week3-plan.md) · [项目进展](progress.md) · [全局问题台账](../fix.md) · [Week 5 开发日志](devlog-week5.md)
>
> 2026-12-05 · ✅ 已收官

---

## 一、设计背景与核心价值

1. **补齐当前执行面的 4 个生产缺口**：
   - 现有 `run_agent_batch.py` / `run_swebench_eval.py` / `run_best_of_k.py` 各自以 `ThreadPoolExecutor` 裸起容器，缺少**统一的内存/CPU 配额账本与单仓库并发上限**；
   - 中断或异常退出后远端 `win-docker` 易残留停止/孤儿容器（Week 3 实测曾累计 26 个已停止容器、约 `794 MB`），需要**带专属标签的精准僵尸 GC 与 `SIGINT/SIGTERM` 优雅退场**（尤其契合白天分段 `--resume` 关机节奏）；
   - 长批跑中途若 `Mac → ECS → Win` 反向 SSH 隧道闪断，仅靠单容器启动重试容易并发雪崩，需要**共享隧道健康探针 + 熔断放行 + 自动重连钩子**；
   - Week 6 的 GitHub Webhook CI 自愈服务需要直接把失败事件投递进 **`asyncio` 沙箱池**异步排队，而非阻塞请求线程。
2. **让 30 题 / 50 题实验资产可观测、可诊断、可展示**：
   - 现有 `runs/` 已积累完整 `inputs.json`、`results.jsonl`、`predictions.jsonl`、`summary.json`、`selection_summary.json` 与 `trajectories/*.jsonl`（含 `reasoning_content` 与 `explorer_*` 嵌套事件），亟需一个**无需 Node/Webpack 构建链、完全可离线运行**的交互式看板，用于快速定位 E1~E6 失败根因、并排比较不同模型/版本 Diff，并直接为 Week 8 README 与白皮书产出高质量可视化图表。

---

## 二、本阶段验收标准（Definition of Done）

- [x] **异步并发沙箱池上线（`src/harness/runtime/pool.py`）**：
  - 支持 `max_containers` 并发槽位、`memory_budget` / `cpu_budget` 资源账本、单仓库并发上限 `max_per_repo`（动态防止 `matplotlib` 等重编译仓库互殴）；
  - 提供原生 `async with pool.acquire(...)` 和批跑脚本使用的同步桥接 `SyncSandboxPool`。Week 6 Webhook 服务将复用原生异步接口。
  - 容器统一打标 `coding-harness.managed=true`，实时产出 `PoolMetrics` 快照。
- [x] **僵尸容器 GC + 优雅停机 + 隧道健康自愈（`src/harness/runtime/health.py`）**：
  - 在批次前后或通过 CLI 清理带 `coding-harness.managed=true` 的退出/超租约孤儿容器（**绝不触碰非托管容器、绝不执行镜像全量清理**）；
  - 捕获 `SIGINT`/`SIGTERM` 时停止派发新任务、等待已完成单题原子落盘、回收本进程全部活跃容器并打印 `--resume` 续跑提示；
  - 共享 `TunnelHealthMonitor` 探测远端 Docker 可用性，故障时暂缓新容器启动并支持触发 `scripts/win_docker_tunnel.sh restart` 自动恢复；
  - CLI 新增 `coding-harness pool status` 与 `coding-harness pool gc [--dry-run] [--max-age 1800]`。
- [x] **交互式轨迹回放与消融对比看板上线（`src/harness/dashboard/`）**：
  - 零外部前端构建依赖、无 CDN 强依赖（纯 Python + 内置现代 HTML/CSS/JS + 纯 SVG 图表，100% 离线可用）；
  - 完整实现三大视图：**① 多版本消融总览页**（Pass@1 / 缓存 / CNY 成本 / 帕累托图 / E1~E6 堆叠演变 / 分仓库热力图）、**② 逐题并排对比页**（Unified Diff 高亮 + F2P/P2P + Best-of-K 候选择优理由）、**③ ReAct 时间线回放页**（逐步 `reasoning_content` / Action / Observation / 嵌套 Explorer 子树 / Token 与 Cache 实时曲线）；
  - CLI 新增 `coding-harness dashboard serve`（默认绑定 `127.0.0.1`、大轨迹按需懒加载）与 `coding-harness dashboard export`（静态包导出）。
- [x] **本地质量与验证闭环**
  - 新增纯 Mock 单元测试覆盖沙箱池并发/配额/错峰/GC/隧道熔断、看板数据加载/XSS 转义/API 路由/静态导出，全仓 `ruff check src tests scripts` 0 警告、`pytest -q` 为 **253 passed, 36 subtests passed**；
  - 在远端 `win-docker` 完成 1 次真实沙箱池并发+孤儿 GC+优雅中断实测，看板索引 105 个真实 Run，四类 Week 4 样本与五组静态导出通过验收；
  - 完成 `docs/devlog-week5.md` 与计划、进展、台账和 README 同步，收官提交保留在本地。

---

## 三、模块架构设计总览

```text
src/harness/
├── runtime/
│   ├── docker.py          # 扩展标准化 managed labels & lease 元数据
│   ├── pool.py            # [新增] Async SandboxPool + SyncSandboxPool + Repo-Aware 配额调度 + Metrics
│   └── health.py          # [新增] TunnelHealthMonitor（心跳/熔断/自愈）+ ZombieReaper（精准标签 GC）
├── dashboard/
│   ├── __init__.py        # [新增]
│   ├── loader.py          # [新增] 兼容 Week 2~4 全部 runs/ 产物的只读扫描与标准化聚合引擎
│   ├── server.py          # [新增] stdlib http.server 轻量本地只读服务 + JSON API（大轨迹懒加载）
│   ├── exporter.py        # [新增] 选定实验组的自包含离线静态 HTML/JSON 包导出器
│   └── assets/
│       └── index.html     # [新增] 单页零构建前端（SVG 消融图表 + Diff 并排对比 + ReAct 轨迹回放）
└── __main__.py            # 扩展 `pool status/gc` 与 `dashboard serve/export` 子命令
```

---

## 四、Day 1 ~ Day 7 每日拆解计划

### Day 1 · 沙箱标准标签体系与异步并发配额池核心（`src/harness/runtime/pool.py`）

- [x] **扩展 `DockerSandboxRuntime` 托管标签（`src/harness/runtime/docker.py`）**：
  - 在 `build_run_args()` 中注入标准化 Labels：
    - `coding-harness.managed=true`
    - `coding-harness.pool=<pool_id>`
    - `coding-harness.instance=<instance_id>`
    - `coding-harness.repo=<repo_slug>`
    - `coding-harness.created_at=<unix_ts>`
  - 确保现有 `tests/test_sandbox.py` 与 `tests/test_docker_startup.py` 全部保持绿灯。
- [x] **实现 `SandboxPool` 与 `SyncSandboxPool`（`src/harness/runtime/pool.py`）**：
  - **资源账本**：解析 `SANDBOX_MEMORY_LIMIT`（如 `4g`、`2048m`）与 `SANDBOX_CPU_CORES`，按 `max_containers`、`memory_budget_mb`、`cpu_budget` 三重约束准入；
  - **仓库错峰感知准入（Repo-Aware Staggering）**：支持 `max_per_repo`（默认 `2`，针对 `matplotlib` 等重 C++ 编译仓可配置 `1`），当同仓槽位已满时优先调度其他仓库的等待任务，避免队头阻塞；
  - **租约追踪与指标快照**：维护活跃租约表（`container_name → SandboxLease`），暴露 `metrics()` 返回 `active`、`queued`、`acquired_total`、`release_errors`、`avg_wait_ms`、`peak_memory_mb`；
  - **同步适配层 `SyncSandboxPool`**：在独立后台事件循环线程中驱动 `SandboxPool`，让现有同步批跑脚本以 `with pool.acquire(...) as rt:` 零改造成本复用同一套调度引擎。

---

### Day 2 · 僵尸容器 GC、白天分段优雅停机与隧道健康自愈（`src/harness/runtime/health.py`）

- [x] **精准僵尸容器清道夫（`ZombieReaper`）**：
  - 用 Docker 标签过滤枚举受管容器，删除前二次校验托管标签。
  - 满足以下任一条件且不在当前活跃租约表内时执行清理（支持 `--dry-run` 预演）：
    1. 状态为 `exited` / `dead` / `created`（异常中断遗留）；
    2. 运行时长超过 `max_lease_seconds`（默认 `1800s`，可配置）且不属于当前活进程池。
  - 强约束：**绝不触碰未打 `coding-harness.managed=true` 标签的任何容器，绝不删除任何镜像**。
- [x] **远端隧道共享健康探针与自愈（`TunnelHealthMonitor`）**：
  - 独立心跳探针（默认每 `30s` 执行一次轻量 `docker info --format '{{.ServerVersion}}'`，失败时切换 `5s/10s/20s` 退避）；
  - 连续失败达到阈值（默认 `2` 次）触发 `DEGRADED` 熔断：池内暂停启动新容器，避免所有并发 worker 一起撞墙报错；
  - 支持注册自愈命令钩子（如 `HARNESS_TUNNEL_RECOVER_CMD="bash scripts/win_docker_tunnel.sh restart"`，默认关闭、按需显式开启），探测恢复 `HEALTHY` 后自动唤醒等待队列。
- [x] **优雅停机处理器（契合方案 A 白天随时关机）**：
  - 统一封装 `GracefulStopController`：首次 `SIGINT`/`SIGTERM` 标记 `stopping=True`、停止派发新题、等待当前在跑容器收尾并完成本进程租约清理、打印清晰的 `--resume` 续跑命令；二次 `SIGINT` 立刻强杀本进程所有租约容器并退出，实现**零孤儿容器残留**。
- [x] **CLI 运维子命令（`src/harness/__main__.py`）**：
  - 新增 `coding-harness pool status`（展示 Docker 连通性、受管容器运行/退出数、占用概览）与 `coding-harness pool gc [--dry-run] [--max-age 1800]`。

---

### Day 3 · 批跑与评测脚本接入沙箱池 + 全量单测与远端压测

- [x] **平滑接入批跑与评测脚本**：
  - `scripts/run_agent_batch.py` 接入 `SyncSandboxPool` 和 `GracefulStopController`，`scripts/run_best_of_k.py` 向生成子批次透传调度参数。官方评分仍用 `ThreadPoolExecutor`，已接入停派与可选 GC。
  - 保持所有既有命令行参数 100% 向后兼容，新增可选参数 `--memory-budget`（如 `16g`）、`--max-per-repo`、`--gc-orphans`、`--tunnel-recover`。
- [x] **补齐单元测试与真实远端集成验证**：
  - `tests/test_sandbox_pool.py`：Mock 验证并发上限、内存/CPU 配额阻塞与唤醒、同仓错峰不发生队头阻塞、异常释放不泄漏槽位、同步桥接线程安全；
  - `tests/test_tunnel_health.py`：Mock 验证心跳状态机（`HEALTHY ↔ DEGRADED`）、自愈钩子节流防风暴、僵尸 GC 仅删除受管容器（非受管容器 100% 豁免）；
  - **远端 `win-docker` 实测**：
    1. 实际用 6 个任务验证调度，并发峰值 3、单仓峰值 1，`peak_memory_mb=6144`、`release_errors=0`。原定 10 任务竞争 4 槽位的配置未实测。
    2. 手动构造 2 个带受管标签的退出孤儿容器 + 1 个无标签测试容器，验证 `coding-harness pool gc` 精准只删 2 个受管容器；
    3. 首次 `SIGINT` 停派 3–4 题、完成 1–2 题，终态受管容器 0 残留。`--resume` 指纹兼容性有回归测试覆盖。真实二次信号强停和断隧道注入未纳入远端实测。

---

### Day 4 · 看板数据采集与标准化聚合引擎（`src/harness/dashboard/loader.py`）

- [x] **零侵入兼容扫描 Week 2 ~ Week 4 全部 `runs/` 目录**：
  - 自动发现包含 `results.jsonl` / `predictions.jsonl` / `summary.json` / `decisions.json` 等产物的实验目录，兼容历史缺省字段（如早期未记录 `cached_tokens` 或无官方评分的 run）；
  - 统一汇总核心结构：
    - `RunOverview`：实验名、时间、模型、可推断的配置标签、存档评分口径下的 Pass@1、非空数、循环熔断数、平均步数、Prompt/Cached/Completion Tokens、Cache 命中率、CNY 总费用与每通过题费用、E1~E6 分布、按仓库聚合通过率；
    - `InstanceCompareRow`：跨 Run 对齐每道 `instance_id` 的状态（`PASS`/`FAIL`/`EMPTY`/`ERROR`）、F2P/P2P 通过比、步数、费用、耗时、Patch Diff 与 Best-of-K 择优明细（Tier 1~4、回归数、复现结果、LLM Reviewer 理由）；
    - `TrajectoryView`：按需解析单个 `trajectories/<instance_id>.jsonl`，自动把主 Agent 事件按 Step 分组，并将 `explorer_started` → `explorer_finished` 归组为嵌套子块，同时计算每步累计 Token、单步 Cache 命中率、`run_command` 耗时与 Compaction 触发点。
- [x] **补齐单测 `tests/test_dashboard_loader.py`**：覆盖完整 Run、缺失 `summary.json` 降级、含 Explorer 嵌套轨迹、含 Best-of-K 选择摘要、损坏 JSONL 行容错跳过。

---

### Day 5 · 看板三大交互视图实现（`src/harness/dashboard/assets/index.html` & `server.py`）

> 技术选型原则：**零 Node/npm 构建链、零外网 CDN 依赖**——纯原生 HTML5 + CSS3 + ES6 + 内联 SVG 图表，任何环境下打开浏览器即用，绝不因外网被墙白屏。

- [x] **视图 1：多版本消融总览页（Ablation Overview）**：
  - 左侧/顶部实验组多选栏（支持按 Week 2 / Week 3 / Week 4 分组筛选及逐 Run 多选）；
  - 核心指标对比表（支持按 Pass@1、缓存命中率、CNY 费用、单通过题成本排序）；
  - 三张纯 SVG 交互图表（悬停 Tooltip 显示精确数值）：
    1. **Pass@1 × CNY 成本帕累托散点/柱状图**；
    2. **E1~E6 失败归因堆叠柱状图**（有存档归因数据时展示）；
    3. **仓库 × 版本通过率热力图**（一眼识别 `django`/`matplotlib`/`pytest`/`sympy` 等仓库的强弱项与回归点）。
- [x] **视图 2：逐题横向对比页（Instance Diff & Verdict Matrix）**：
  - 选择任意基准组（Run A）与目标组（Run B），一键筛出 **`+Net Gain`（A 挂 B 过）**、**`-Regression`（A 过 B 挂）**、**`Both Fail`**、**`Both Pass`** 及按仓库/关键词过滤；
  - 左右并排展示两版 Patch 的语法高亮 Unified Diff（新增绿/删除红/行号）、F2P/P2P 通过计数、步数与 CNY 费用差异；若为 Best-of-K 实验，展开显示 K 个候选补丁的分层、回归、复现结果与 Reviewer 理由。
- [x] **视图 3：ReAct 交互式时间线回放页（Trajectory Replay）**：
  - 顶部单题统计条 + **步进 Token / Cache 命中率 / `run_command` 耗时折线柱状联动图**（点击图表某一步直接滚动到对应 Step）；
  - 每步卡片清晰区分：`🧠 Thinking (reasoning_content)`（默认可展开/全局一键全展）、`🛠 Action (tool + formatted args)`、`📋 Observation (status / exit_code / truncated badge / 可折叠长输出)`、`🗜 Compaction 事件标牌`；
  - **Explorer 子 Agent 嵌套卡片**：直观折叠显示子 Agent 的独立步数、读取文件清单与最终定位报告；
  - 支持工具类型过滤（如只看 `edit_file` + `run_command`）、关键词高亮检索与键盘左右方向键逐帧步进。

---

### Day 6 · 本地懒加载服务、离线静态导出与安全加固（`server.py` / `exporter.py` / CLI）

- [x] **轻量本地只读服务（`src/harness/dashboard/server.py`）**：
  - 基于 Python 标准库 `http.server.ThreadingHTTPServer`，默认绑定 `127.0.0.1`，支持显式 `--host` 覆盖；
  - 提供清晰只读 JSON API：
    - `GET /api/runs`（所有扫描到的实验总览）
    - `GET /api/compare?runs=a,b`（逐题对齐矩阵）
    - `GET /api/runs/<run_id>/instances/<instance_id>`（按需懒加载单题 Patch + 轨迹事件流 + Best-of-K 明细）
  - 严格路径穿越校验（只允许访问 `runs_dir` 内注册的 `run_id` 与合法 `instance_id`），所有前端渲染严格执行 DOM `textContent` / HTML Escape，杜绝轨迹日志中的 `<script>` 片段触发 XSS。
- [x] **离线静态包导出（`src/harness/dashboard/exporter.py`）**：
  - `coding-harness dashboard export --runs week4/v01-baseline-50 --out /tmp/harness-dashboard-week4`。输出目录须位于输入目录之外。
  - 导出精简的 `index.html` + `data/overview.json` + 可选代表性题目轨迹子集（`--include-trajectories top|diffs|all|none`，防止把几百 MB 全量轨迹打进静态目录），支持直接用于离线评审与 Week 8 截图沉淀。
- [x] **CLI 接入与完整单测**：
  - `src/harness/__main__.py` 注册 `coding-harness dashboard serve [--runs-dir runs] [--port 8765] [--open]` 与 `coding-harness dashboard export ...`；
  - 补齐 `tests/test_dashboard_server.py`（API 状态码、非法路径 400/404 拦截、XSS 载荷转义、静态导出文件完整性）。

---

### Day 7 · 真实数据端到端联调、全回归与 Week 5 阶段收口

- [x] **真实数据抽检、静态导出与浏览器验证**
  - `DashboardStore` 索引 105 个真实 Run，抽检全前缀通过题、Preflight Explorer 嵌套题、Best-of-3 择优题、困难失败题。Best-of-3 样本有择优与 Diff，归档缺少该样本时间线。
  - 五组数据的通过数与进展记录一致。`diffs` 导出覆盖 50 道题，其中 24 道有跨组判定差异。核对 120 份明细、72 条轨迹、124 个文件与清单。仓库外临时导出已清理。
  - Headless Chrome 验证动态与静态 HTTP 的总览、逐题对比与 Explorer 回放，`file://` 验证总览、对比矩阵和逐题详情的 HTTP 提示。
- [x] **本地全量回归**。Ruff 全绿，`pytest -q` 为 **253 passed, 36 subtests passed**。
- [x] **收官文档**。已同步开发日志、总计划、进展、台账、README 与本周计划，提交保留在本地。
- [ ] 全量历史 Run 总览指标逐项对照 `docs/progress.md` 与各组比较报告。本次验证覆盖选定样本与导出的一致性。
- [ ] 远端 CI 复验与双端同步。本次只做本地回归与本地提交。
- [ ] 高清看板截图留待 Week 8。

---

## 五、常用验收命令速查

```bash
# 1. 查看远端 Docker 托管容器状态 & 预演僵尸容器清理
coding-harness pool status
coding-harness pool gc --dry-run --max-age 1800

# 2. 使用沙箱池跑批（带内存预算、同仓错峰、自动 GC 与断点续跑）
python3 scripts/run_agent_batch.py \
  --dataset data/swebench_verified_50.jsonl \
  --out-dir runs/week4/v0.3-fullprefix \
  --workers 4 --memory-budget 16g --max-per-repo 1 --gc-orphans --resume

# 3. 启动本地交互式轨迹回放与消融看板（默认 127.0.0.1，大轨迹懒加载）
coding-harness dashboard serve --runs-dir runs/ --port 8765

# 4. 导出离线静态消融报告（只打包总览 + 差异题轨迹）
coding-harness dashboard export \
  --runs week4/v01-baseline-50 week4/day3/v03-reasoning-20261201-194301 week4/day3/v04-preflight-20261202-090116 \
  --include-trajectories diffs \
  --out /tmp/harness-dashboard-week4

# 5. 全量代码规范与单元测试
ruff check src tests scripts && pytest -q
```

---

## 六、本阶段工程与安全红线

1. **精准 GC 零误伤**：`ZombieReaper` 只能扫描并清理带 `coding-harness.managed=true` 标签的容器；严禁删除未受管容器或任何基础镜像。
2. **看板只读且零泄露**：看板服务默认仅监听 `127.0.0.1`，所有接口严格只读；同时严格校验 `run_id` / `instance_id` 防止路径穿越，所有代码/日志展示执行严格 XSS 转义；看板展示的离线分析绝不反向流入 Agent 推理期。
3. **无重型依赖膨胀**：核心 `pyproject.toml` 保持零新增必选第三方依赖（`pool` 使用标准库 `asyncio` + 既有 Docker CLI/SDK，`dashboard` 使用标准库 `http.server` + 原生前端），确保开箱即用与 CI 秒级绿灯。
4. **向后兼容与面向 Week 6**：现有所有脚本参数与历史 `runs/` 目录格式保持 100% 兼容；`SandboxPool` 原生 `asyncio` 接口直接为 Week 6 GitHub Webhook 异步队列服务，避免二次返工。
