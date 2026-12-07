# Coding Agent Harness 系统架构与基准评测技术白皮书

> Week 8 Stage 1 · 2026-12-07 · 证据覆盖 Week 1–7 已归档实验、当前仓库实现及 Post-v1.0.0 盲测。
>
> [Week 8 执行计划](week8-plan.md) · [总执行计划](../plan.md) · [项目进展](progress.md) · [全局修复台账](../fix.md)

## 一、执行摘要与核心指标一览

Coding Agent Harness 在同一系统中支持仓库级问题修复、离线基准评测和 GitHub Actions 自愈。核心设计是让主 Agent 通过结构化工具持续观察工作区，将只读探索、隔离执行与补丁验证交给有明确输入边界的模块。冻结 50 题上的最佳单路成绩为 **44/50（88.0%）**，三个异构候选池的已评分并集覆盖 **47/50（94.0%）**，对应的归档早停选择实际通过 **44/50（88.0%）**。 [Week 4 开发日志](devlog-week4.md) · [异构双轨回放](week4-fix.md#fix-054)

| 指标 | 实测或核实结果 | 证据 |
| --- | --- | --- |
| 50 题离线基准 | Gold 对照 **50/50**，Empty 对照 **0/50**，外网失败和超时均为 0。单路 **44/50（88.0%）**，异构 Oracle **47/50（94.0%）** | [Week 4](devlog-week4.md) |
| Held-out 50 零调参盲测 | V0.4 Preflight 单路 **42/50（84.0%）**，较开发集低 **4.0 个百分点**，两集累计 **86/100**，代码和 Prompt 改动均为 **0** | [盲测口径与证据](#held-out-50-零调参盲测泛化验证) |
| 高通过配置的输入缓存命中率 | **95.3%–97.68%**。下端为 Week 4 50 题 V0.4 的 95.26%（取一位小数），上端为 Week 3 30 题全前缀单路 | [Week 2–3](devlog-week2-3.md) · [Week 4](devlog-week4.md) |
| 真实 CI 自愈 | **3/3** GitHub Draft PR 的 Actions 转绿，模型费用合计 **¥0.0579**，受管容器残留 **0** | [Week 6](devlog-week6.md) |
| 实机安全审计 | `win-docker` 两档内存配额均 **6/6** 通过，各自残留 **0** | [Week 7](devlog-week7.md) |
| 万文件仓库性能 | 文件列表最高 **10.67×** P50 加速，六条路径输出 SHA-256 **100% 一致** | [Week 7](devlog-week7.md) |
| 类型、覆盖率与依赖 | `mypy --strict` **44 文件、0 错误**，本地语句覆盖率 **92.71%**，CI 同款环境 **92.68%**，均超过 **85%** 门槛。必选 Python 运行时依赖 **0**，Docker SDK、RepoMap、评测和开发工具按需安装 | [Week 7](devlog-week7.md) · [依赖及门禁配置](../pyproject.toml) |

| 周次 | 工程与评测进展 |
| --- | --- |
| Week 1 | 冻结 30 题及 5 题冒烟集，校准 Empty **0/5** 和 Gold **5/5**，真实模型 **2/5**。验证 macOS 控制面与远端原生 amd64 执行面。 [开发日志](devlog-week1.md) |
| Week 2 | 建立 36 步 **17/30** 基线。首轮消融暴露静态 RepoMap、旧门禁与上下文压缩的负收益。 [项目进展](progress.md) · [Week 2–3 开发日志](devlog-week2-3.md) |
| Week 3 | 隔离推理数据，复核 26 道无外网噪声题。全前缀单路 **22/30**，按需 RepoMap 和只读 Explorer 为多候选提供互补，Preflight 三池选优 **24/30**。 [Week 2–3 开发日志](devlog-week2-3.md) · [修复台账](week3-fix.md) |
| Week 4 | 将干净基准扩到 50 题，完成五代消融、零泄露双轨回放和同 Harness 跨模型比较。 [开发日志](devlog-week4.md) · [修复台账](week4-fix.md) |
| Week 5 | 异步沙箱池接管资源配额、隧道健康、租约回收和优雅停机。看板支持历史运行比较、逐题 Diff 和时间线回放。 [开发日志](devlog-week5.md) |
| Week 6 | 真实 Actions 红灯经 Webhook 触发隔离复现、修复、独立回归和受控 Draft PR 发布。 [开发日志](devlog-week6.md) |
| Week 7 | 完成运行时边界加固、两档实机审计、万文件输出等价验证，以及 Ruff、严格类型和覆盖率门禁。 [开发日志](devlog-week7.md) |

## 二、系统架构与控制面／执行面异构解耦

```mermaid
flowchart LR
    GH["GitHub Actions"] -->|"失败事件"| Ingress["ECS HTTPS 入口"]
    subgraph Mac["macOS 控制面"]
        Entrypoint["CLI / 批跑 · AgentTask"]
        Hook["Webhook 验签、过滤、队列"]
        Healer["CI Healer · 复现与发布决策"]
        Agent["主 Agent · ReAct 状态机"]
        Context["ContextManager · 全前缀"]
        Tools["结构化 ACI"]
        Explore["只读 Explorer / 按需 RepoMap"]
        Verify["双门禁 Verifier / Diff Reviewer"]
        Pool["SandboxPool / TunnelHealthMonitor / ZombieReaper"]
        Local["LocalWorkspaceRuntime"]
        Artifacts["JSONL 轨迹、补丁、验证摘要"]
        Dashboard["Dashboard · HTTP / 静态导出"]
        Hook --> Healer --> Agent
        Healer --> Pool
        Entrypoint --> Agent
        Agent <-->|"消息与观察"| Context
        Agent <-->|"工具调用与结果"| Tools
        Agent <-->|"定位报告"| Explore
        Explore --> Tools
        Tools --> Local
        Tools --> Pool
        Agent -->|"候选补丁"| Verify
        Verify --> Pool
        Agent --> Artifacts
        Verify --> Artifacts
        Artifacts --> Dashboard
    end
    Ingress -->|"反向隧道回传"| Hook
    Agent <-->|"HTTPS 推理"| LLM["模型网关"]
    Verify <-->|"同级证据打平时评审"| LLM
    Pool -->|"SSH 本地转发"| Relay["ECS · Docker 中继仅回环监听"]
    subgraph Win["Windows WSL2 · 原生 x86_64 执行面"]
        Docker["Docker Engine"]
        Sandboxes["独立容器 · 仓库、命令与测试"]
        Docker --> Sandboxes
    end
    Relay <-->|"WSL2 发起 SSH 反向转发"| Docker
    Healer -->|"独立复验通过且显式开启发布"| PR["宿主机发布 Draft PR"]
    PR --> GH
    Artifacts -->|"提交候选给独立评分"| Score["离线评分"]
    Score -->|"聚合结果供展示"| Dashboard
```

### ReAct、ACI 与上下文生命周期

每题创建独立的 `AgentController` 和 `ContextManager`。控制器以当前消息和工具 schema 请求模型，执行工具，把 Observation 追加到历史，再进入下一轮。步数、成本和重复工具调用约束循环，连续空停或截断走纠偏分支，退出时读取当前 Git Diff。仅由只读工具组成且通过重复调用检查的同轮请求可并发，写操作由主 Agent 顺序执行。事件流记录步骤、工具结果、Explorer 子运行和计费，供离线回放。 [控制器](../src/harness/agent/controller.py) · [事件流](../src/harness/events/stream.py)

| 五个正交 ACI 工作区工具 | 职责 |
| --- | --- |
| `view_file` | 按行窗口读取，提供编辑定位所需的上下文 |
| `search_code` | 文本或正则搜索，按文件组织结果 |
| `edit_file` | 使用明确的旧文本和替换文本编辑，检查匹配歧义和 Python 语法 |
| `run_command` | 运行复现与验证命令，返回退出状态和有界输出 |
| `git_status_diff` | 查看工作树状态和改动，支持检查交付补丁 |

`finish` 是控制流工具。启用验证时，`VerificationGate` 根据当前工作树、改动后的测试和已验证补丁状态约束结束条件。默认上下文采用不遮蔽旧 Observation 的全前缀，合法历史工具参数保持原样，新的交互追加在末尾。可选语义压缩只在估算请求达到 **65K Token** 且满足增长与冷却条件时考虑触发，保留最近 **6 轮**，旧段缩减至少 **25%** 且达到字节下限才接受。 [ACI 注册与实现](../src/harness/tools/aci.py) · [工作树验证](../src/harness/tools/verification.py) · [上下文管理](../src/harness/context/manager.py) · [FIX-023](week3-fix.md#fix-023)

### 仓库定位与候选择优

- **按需 RepoMap** 通过 `get_repo_map` 接收查询和关注文件。Tree-sitter 提取 Python 定义及引用，Personalized PageRank 按查询与路径偏好排列文件，在预算内返回符号骨架。排名依赖缺失等情况回退到标准库 AST。热查询按文件内容指纹复用符号和引用索引，仓库快照改变时更新图。 [RepoMapper](../src/harness/repomap/mapper.py)
- **只读 Explorer** 仅能调用 `search_code`、`view_file`、`get_repo_map`。Preflight 在主循环前生成证据报告，tool 模式由主 Agent 按需委派。子运行有独立上下文和时限，成本记入父运行。主 Agent 对照仓库复核报告后再编辑。 [Explorer](../src/harness/agent/explorer.py) · [控制器](../src/harness/agent/controller.py)
- **双门禁 Verifier** 比较既有回归在干净基线与候选上的失败差集，并独立检查公开 issue 制备的复现。Tier 1 为双门通过，Tier 2 为复现通过但回归未确认，Tier 3 为既有回归验证干净但复现失败或不可用，Tier 4 接收其余可应用的源码候选，已确认回归的候选也进入这一级并优先选择未确认回归或已确认回归较少的候选。无可应用源码候选时可为空。当前实现先比较 Tier、是否有回归、回归数、通过的独立复现数、消除的基线既有失败数，客观排序完全打平才调用 LLM Diff Reviewer。评审输入限于公开 issue、候选 Diff 及验证状态和计数。回放早停以 Tier 1 为门槛。 [筛选器与评审器](../src/harness/eval/selector.py) · [Best-of-K](../scripts/run_best_of_k.py) · [FIX-054](week4-fix.md#fix-054)

### 执行调度、观测与 CI

macOS 保留 Agent、模型调用、轨迹和发布决策。原生 amd64 镜像与重型测试放在 Windows WSL2 Docker，ECS 接合控制端 SSH 本地转发和执行端反向转发，Docker API 绑定回环。CI Webhook 通过独立的 HTTPS 入口转发到本机服务。远端 Docker 无法挂载 macOS 路径时，用 `docker cp` 将 CI 源码注入独立工作区，保留镜像的依赖环境。 [控制面与执行面实测](progress.md) · [CI 远端工作区](devlog-week6.md) · [Docker 运行时](../src/harness/runtime/docker.py)

`SandboxPool` 按容器数、CPU、内存和单仓配额发放租约，允许其他仓库越过暂时无法获配额的同仓任务，并在取消或完成时回收。同步批跑通过 `SyncSandboxPool` 共用调度。隧道降级时 `TunnelHealthMonitor` 暂停新沙箱启动，探针恢复后唤醒队列。`ZombieReaper` 删除前复核托管标签，优雅停机先停派，再收尾并清理本进程租约。零构建 Dashboard 用标准库 HTTP 和原生 DOM／SVG 展示多 Run 消融、模型 Diff 和 ReAct／Explorer 时间线，支持静态导出。CI Healer 复用沙箱租约做失败复现、Agent 修复和独立复验，GitHub Actions 对 Draft PR 做最终复验。 [沙箱池](../src/harness/runtime/pool.py) · [健康监控与清理](../src/harness/runtime/health.py) · [Dashboard 前端](../src/harness/dashboard/assets/index.html) · [CI Healer](../src/harness/ci/healer.py)

| 对照范围 | Before → After | 实测变化 |
| --- | --- | --- |
| Week 1 五题 Gold 评分，macOS 单路到远端 4 并发 | 210.9s → 77.7s | **2.71×**。本地含首次镜像拉取等待，远端同宿主单路为 188.6s |
| Week 3 远端 30 题 6 并发冷评，按仓库轮询 `interleave_by_repo` | 579.0s → 319.6s | 墙钟 **−44.8%**，减少同仓同时编译争抢 |
| Week 3 跨隧道 5 次只读操作，CLI 串行到 Docker SDK 长连接并发 | 5.084s → 0.722s | **7×**。比较同时包含连接复用和同轮并发 |

这三组对照覆盖不同工作负载。 [Week 1 拓扑与基准](progress.md) · [Week 3 执行面实验](devlog-week2-3.md) · [错峰实现](../src/harness/eval/runner.py) · [SDK exec 实现](../src/harness/runtime/docker_exec.py)

## 三、安全纵深防御与万文件性能工程

**运行时边界。** `FIX-057` 在容器内校验解析后的工作区路径及写入目标的父目录，拒绝越界和链式软链接逃逸，将越界文件操作统一映射为 `PermissionError`。列表过滤外部及损坏软链接并返回排序后的相对路径。`FIX-058` 让本地命令在独立进程组执行，超时清理整组，保留退出状态 124 与已捕获输出。共用搜索逻辑过滤外部和损坏软链接。Docker 同时约束网络、能力、内存和 PID，超时后仍保留可导出 Diff 的容器工作区。 [FIX-057](devlog-week7.md#fix-057) · [FIX-058](devlog-week7.md#fix-058) · [Docker](../src/harness/runtime/docker.py) · [本地运行时](../src/harness/runtime/local.py) · [搜索](../src/harness/runtime/search.py)

### `win-docker` 实机红队审计

镜像为 `ci-autofix-demo:stage6`。每项使用独立容器和有界合成探针，两轮均配置 256 PID。以下为归档结果。 [Week 7 审计记录](devlog-week7.md) · [审计入口](../scripts/run_security_stress.py)

| 审计项 | 容器内证据 | 正式审计 `2g` | 复跑 `256m` |
| --- | --- | ---: | ---: |
| 内存与 swap | 到达限制后 OOM 计数增加，容器仍可执行命令 | PASS · 7.715s | PASS · 5.468s |
| PID | 达到上限时新增子进程被拒，回收后恢复执行 | PASS · 5.122s | PASS · 4.426s |
| 工作区边界 | 读、写、存在性检查、列表和搜索均受边界限制 | PASS · 12.884s | PASS · 11.589s |
| 网络隔离 | 只有回环接口，TCP 与 DNS 探测均被阻断 | PASS · 4.415s | PASS · 4.725s |
| 超时进程组 | 返回 124，后台进程清理后 Diff 仍可导出 | PASS · 8.918s | PASS · 7.892s |
| 权限降级 | 有效能力为零，`NoNewPrivs=1`，特权挂载被拒 | PASS · 3.986s | PASS · 4.180s |
| **总计** | **两轮受管容器残留均为 0** | **6/6 · 44.941s** | **6/6 · 40.244s** |

### CI 自愈的信任边界

| 环节 | 工程约束 |
| --- | --- |
| Webhook | 校验单一有效的 Content-Length 并拒绝 Transfer-Encoding。先对原始请求做 HMAC-SHA256 验签，再解析 JSON。过滤事件、结果、仓库白名单和自愈分支，成功入队后登记去重。 |
| 日志与模型 | 复现参数通过 shell 引用，日志和提交消息作为受限数据交给模型。GitHub 客户端限制下载及解压大小，跨 origin 的 GET 重定向剥离授权头，POST 拒绝重定向。 |
| 补丁与复验 | 严格解析 Unified Diff，限制大小、文件数和路径，禁止修改 Actions 工作流及敏感文件、删除测试或新增跳测。基线、修复、复验、发布各有工作区，修复和复验容器断网，从失败 SHA 的独立工作区应用补丁并复跑复现和回归命令。 |
| 凭证与产物 | Git 凭证从宿主进程环境经 `GIT_ASKPASS` 读取，修复沙箱只接收源码。模型通信、轨迹、补丁和报告脱敏，报告在设置输出目录后按状态原子落盘（`FIX-056`）。默认 dry-run，显式开启才发布 Draft PR。 |

[Week 6 安全设计](devlog-week6.md) · [Webhook](../src/harness/ci/webhook.py) · [日志解析](../src/harness/ci/log_parser.py) · [补丁护栏](../src/harness/ci/guardrails.py) · [GitHub 客户端](../src/harness/ci/github_client.py) · [CI Healer](../src/harness/ci/healer.py)

### 10,000 文件 Before／After

macOS、Python 3.12.16，种子 `42`。基线和优化后各测 5 轮，P95 线性插值，峰值内存另以 `tracemalloc` 测量。热查询复用 RepoMapper 实例并更换查询词。 [Week 7 开发日志](devlog-week7.md) · [基准实现](../scripts/benchmark_large_repo.py)

| 测量路径 | P50 前 → 后（ms） | P95 前 → 后（ms） | P50 / P95 加速 | 前后 SHA-256 |
| --- | ---: | ---: | ---: | --- |
| `workspace_list` | 198.25 → 18.58 | 204.96 → 19.69 | **10.67× / 10.41×** | 一致 |
| `search_code` | 820.22 → 245.23 | 837.14 → 247.39 | 3.34× / 3.38× | 一致 |
| `repomap_ast` | 205.83 → 24.81 | 207.47 → 25.52 | 8.30× / 8.13× | 一致 |
| `repomap_ranked_cold` | 2329.52 → 2041.75 | 2377.25 → 2055.78 | 1.14× / 1.16× | 一致 |
| `repomap_ranked_warm` | 2352.17 → 633.16 | 2385.31 → 640.87 | 3.71× / 3.72× | 一致 |
| `event_stream_jsonl` | 234.56 → 64.55 | 278.69 → 64.78 | 3.63× / 4.30× | 一致 |

目录遍历复用相对路径前缀，普通文件减少路径解析，搜索仅对满足条件的正则启用整文件预筛。RepoMap 冷路径减少中间对象分配并在预算不足时停止输出，热路径保留读取和取指纹步骤并复用解析结果。JSONL 复用追加句柄，每行写入后即可读取，文件被替换或删除时重新打开。 [本地遍历](../src/harness/runtime/local.py) · [搜索](../src/harness/runtime/search.py) · [RepoMap](../src/harness/repomap/mapper.py) · [事件流](../src/harness/events/stream.py)

同一输入下，基准脚本比较两份归档报告中每条路径的完整 `output` 对象，包含完整 SHA-256 及各路径的输出统计。六条路径均匹配（**6/6，100%**）。列表含 10,001 项（含一个内部软链接），搜索命中 11 次，JSONL 写入 10,000 行且末行可读。第七节提供独立校验命令，可从归档报告重算匹配结果。这一结论限定于合成夹具及六条输出路径。 [Week 7 归档说明](devlog-week7.md) · [输出摘要与比较逻辑](../scripts/benchmark_large_repo.py)

## 四、负收益踩坑与根因反转案例研究

### 案例 1 · 静态 RepoMap 占用首轮注意力，按需查询恢复定位效率

Week 2 在冻结 30 题上将静态 RepoMap 放到首轮，单路 **17/30 → 12/30**。无关符号预先进入上下文，模型要在读到失败线索之前处理整页索引。Week 3 将映射移到显式的 `get_repo_map`，针对跨文件入口、调用者和兄弟实现返回短索引。Day 4 按需组在当时的全前缀底座上达到 **22/30**，总分与当时单路持平并首次通过 `pytest-10356`。静态和按需成绩来自不同周的 Harness，直接证据分别是静态方案相对 Week 2 基线的退化，以及 Day 4 对特定题目的补充覆盖。 [Week 2–3 实验记录](devlog-week2-3.md) · [FIX-025](week3-fix.md#fix-025)

### 案例 2 · 18K 正则压缩丢失代码，滑动遮蔽改写 KV Cache 前缀

18K 正则压缩实验仅 **10/30**，共触发 12 次。独立的 `boost-30` 滑动 Observation Masking 对照为 **21/30**、缓存 **84.0%**。压缩删除了模型还要引用的代码，滑动遮蔽随轮次改写旧消息，缓存从被变更位置起失效。改为通常只追加的全前缀后，缓存 **97.68%**，费用 **¥12.43 → ¥8.02（下降 35.5%）**，通过率 **22/30**。`FIX-023` 进一步将安全阀从 45K 提到 **65K**，加入六轮冷却、增长门槛及旧段净缩减要求。定向复跑中，原来密集压缩的样本由 **19 次 → 2 次**，缓存 **34.1% → 84.8%**，两个受影响样本均恢复通过。 [Week 2–3 缓存拆因](devlog-week2-3.md) · [18K 与基线记录](progress.md) · [FIX-023](week3-fix.md#fix-023)

### 案例 3 · 拦住提示词透传与复现制备的间接泄露

`FIX-017` 发现批跑把从评分元数据衍生的 `test_modules` 传给工作树验证器，并会进入提示。修复后通过 `load_agent_tasks_jsonl` 构造独立的 `AgentTask`，字段只有 `instance_id`、`repo`、`base_commit`、`problem_statement`、`docker_image`。验证器从实际工作树识别测试改动与验证状态，端到端合成夹具检查工具 schema、模型消息和轨迹。 [FIX-017](../fix.md#fix-017) · [任务模型](../src/harness/eval/models.py) · [任务加载](../src/harness/eval/runner.py) · [端到端回归](../tests/test_fix_regressions.py)

`FIX-044` 发现复现生成虽然只使用公开 issue，后续导出仍通过 Gold 对照过滤草案，让评分信息间接影响 Verifier 的输入集合。修复后用干净基线离线验证，只导出能稳定观察到基线失败的复现。归档为 **35 条可用复现、15 题基线未确认**，官方聚合统计仍覆盖 50 题。专门的合成回归对评分字段设置访问保护。 [FIX-044](week4-fix.md#fix-044) · [复现制备](../scripts/prepare_week4_reproducers.py) · [防泄露回归](../tests/test_week4_reproducers.py)

### 案例 4 · 一票否决误杀候选，四级分层恢复召回

双门禁初版只有复现和回归都通过才提交。真实复现缺失、基线输出解析失败或启发式没有匹配模块时，选择器同样弃权。单路 **22/30**，硬门禁回放仅 **10/30**。放行 12 题、其中 10 题通过，另外 **18 题均因弃权提交空补丁**，其中 **12 题原单路已通过**。四级分层分别保留复现与回归证据，有合法非空候选就继续择优。初版分层在两池配置均提交 30 份非空补丁且达到 **22/30**。引入零泄露 Diff Reviewer 后，归档三池 **23/30**，Preflight 三池 **24/30**（去噪 **23/26，即 88.5%**），兑现该三池的干净 Oracle 上限。 [FIX-036 与官方复评](week3-fix.md#fix-036) · [当前排序实现](../src/harness/eval/selector.py)

### 案例 5 · 分别修复网关参数、推理截断与补丁污染

| 问题 | 根因 → 修复与实证 |
| --- | --- |
| `FIX-051` 工具参数丢失 | 网关有时吞掉 `edit_file` 参数的末尾 `}`。仅当原解析错误靠近尾部、补一个括号即可解析为对象时恢复。归档错误率 **228/249（91.6%）→ 2/77（2.6%，重跑全部保留轨迹）**。若只统计重跑最终评分对应轨迹为 **2/73（2.7%）**。Qwen 正式结果 **31/50 → 35/50**（通过集合 `+9/-5`）。 [FIX-051](week4-fix.md#fix-051) · [LLM 客户端](../src/harness/llm/client.py) |
| `FIX-053` 16K 思考截断 | 输出长度打满时可能连续收到无工具调用的 `finish_reason="length"`。前两次纠偏，第三次连续命中时熔断并保留工作区 Diff，正常响应重置计数。 [FIX-053](week4-fix.md#fix-053) · [控制器](../src/harness/agent/controller.py) |
| `FIX-055` 缓存混入补丁 | 没有 `.gitignore` 的仓库执行 pytest 后，字节码可能被 `git add -A` 纳入 Diff 并触发二进制护栏。Docker 注入 `PYTHONDONTWRITEBYTECODE=1`，Diff 路径规格排除各层级的字节码和 pytest、Ruff、mypy 缓存。 [FIX-055](devlog-week6.md#fix-055) · [Docker 运行时](../src/harness/runtime/docker.py) |

## 五、50 题无外网噪声基准消融曲线与成本 ROI

冻结的 SWE-bench Verified 50 题保留 Week 3 的 26 道干净题，从 8 个仓库分层补入 24 题。用 SHA-256 固定题集，离线控制实验得 Gold **50/50**、Empty **0/50**、0 超时和 0 外网失败。V0.1–V0.4 使用 `deepseek-flash` 单路，V0.5 在同模型三池归档预测上回放选优，公开复现和既有测试用于验证，官方判定仅用于离线统计最终结果。 [Week 4 基准与消融](devlog-week4.md) · [完整归档矩阵](week4-fix.md#fix-048)

```mermaid
flowchart LR
    A["V0.1 · 24/50"] --> B["V0.2 Core · 25/50"]
    B --> C["V0.3 Reasoning · 41/50"]
    C --> D["V0.4 Preflight · 44/50"]
    D -.->|"切换到三池归档选择"| E["V0.5 Preflight 首路 early · 44/50"]
```

采样费使用同一人民币口径，每百万未缓存输入、缓存输入、输出 Token 依次为 **¥2／¥0.2／¥2**。设总输入为 `I`、缓存输入为 `C`、输出为 `O`，费用为 `[2 × (I − C) + 0.2 × C + 2 × O] / 1,000,000`，缓存率为 `C / I`。每通过一题费用用该轨采样费除以实际通过题数。步数为每次采样主 Agent 的均步，V0.5 的复现准备、验证和 Reviewer 开销另计。 [Week 4 计费口径](week4-fix.md#fix-048)

| 配置及变化 | 官方通过 | 采样数 | 均步 | 输入／缓存／输出 Token | 缓存率 | 采样费 | 每通过一题 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| V0.1 · 36 步，关思考，滑动遮蔽 | 24/50（48.0%） | 50 | 31.32 | 13,489,319／8,155,776／235,930 | 60.46% | ¥12.77 | ¥0.532 |
| V0.2 Core · 40 步，全前缀，关思考 | 25/50（50.0%） | 50 | 30.04 | 29,271,180／28,207,552／311,867 | 96.37% | ¥8.39 | ¥0.336 |
| V0.2 Core · 同配置复跑 | 25/50（50.0%） | 50 | 31.62 | 31,518,240／30,500,352／381,221 | 96.77% | ¥8.90 | ¥0.356 |
| V0.3 · 开思考、按需 RepoMap、65K 安全阀 | 41/50（82.0%） | 50 | 30.20 | 42,692,422／40,883,456／1,385,101 | 95.76% | ¥14.56 | ¥0.355 |
| V0.4 · 加只读 Preflight Explorer | **44/50（88.0%）** | 50 | 29.34 | 45,586,901／43,425,792／1,524,033 | 95.26% | ¥16.06 | ¥0.365 |
| V0.5 · 全量 `fixed` | 43/50（86.0%） | 150 | 30.18 | 129,633,810／124,334,592／3,980,786 | 95.91% | ¥43.43 | ¥1.010 |
| V0.5 · 原顺序 `early` | 43/50（86.0%） | 102 | 31.14 | 94,193,183／90,131,584／2,966,610 | 95.69% | ¥32.08 | ¥0.746 |
| V0.5 · Preflight 首路 `early` | **44/50（88.0%）** | 100 | 30.82 | 93,835,329／89,729,408／2,962,768 | 95.62% | ¥32.08 | ¥0.729 |

E1 为定位偏差，E2 为补丁应用或编辑失败，E3 为明确的上下文窗口错误，E4 为在相关位置改动后仍未修复目标行为，E5 为目标通过却引入回归，E6 为步数耗尽或循环且无补丁。E1／E4 沿用离线归因规则，V0.5 按最后选中补丁及其归档轨迹计数。每个失败实例归入一类。 [归因口径](week4-fix.md#fix-048)

| 配置 | E1 | E2 | E3 | E4 | E5 | E6 | 合计 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| V0.1 | 3 | 0 | 0 | 9 | 4 | 10 | 26 |
| V0.2 Core | 2 | 0 | 0 | 6 | 1 | 16 | 25 |
| V0.2 Core 复跑 | 2 | 0 | 0 | 14 | 1 | 8 | 25 |
| V0.3 | 2 | 0 | 0 | 6 | 0 | 1 | 9 |
| V0.4 | 0 | 0 | 0 | 6 | 0 | 0 | 6 |
| V0.5 原顺序 `fixed`／`early` | 1 | 0 | 0 | 6 | 0 | 0 | 7 |
| V0.5 Preflight 首路 `early` | 0 | 0 | 0 | 6 | 0 | 0 | 6 |

- **V0.2 降低单位成本，题目覆盖仍有方差。** 两轮同分 **25/50**，通过集合并集却为 **33/50**。首轮 E6 从 10 增至 16，复跑减少至 8，但 E4 从首轮 6 增至 14。缓存提升使两次费用都低于 V0.1。 [V0.2 两轮复盘](week4-fix.md#fix-048)
- **V0.3／V0.4 把成本投入有效推理和定位。** V0.3 比首轮 V0.2 改变通过集合 `+18/-2`，E5 清零、E6 降至 1，增量来自组合配置对比。Week 3 同一新 Harness 的思考开关对照提供单因素证据（**13/30 → 21/30**）。V0.4 的 50 份合法 Preflight 报告合计 ¥1.31，主 Agent 搜索调用量下降 51.2%。相对 V0.3 总费用增 ¥1.50、净增 3 题，即边际 **¥0.50／题**。 [Week 2–3 思考拆因](week3-fix.md) · [Week 4 单路复盘](progress.md)
- **V0.5 早停的收益来自减少后续采样。** 原顺序两轨同为 43/50。V0.4 置首后 `fixed` 为 43/50，`early` 为 44/50，25 个早停候选中 23 个最终通过，精确率 **92.0%**。总采样 **150 → 100**，后两路 **100 → 50（省 50.0%）**，按未四舍五入的归档用量计算约省 **¥11.34**。早停验证耗时 **26m02s**，全量 **25m33s**，两者单列。单路 V0.4 与最佳 V0.5 回放均为 44/50，每通过一题分别为 **¥0.365** 和 **¥0.729**。 [Week 4 双轨回放](devlog-week4.md) · [FIX-046](week4-fix.md#fix-046)

### Held-out 50 零调参盲测泛化验证

冻结开发集上使用的 V0.4 Preflight 配置，以同一单路流程在独立 Held-out 50 上运行，代码和 Prompt 均无改动。严格按 `instance_id` 去重，盲测 50 个唯一 ID 分别与历史 30 题、开发集 50 题清单求交，交集均为 **0**。冻结文件 `heldout_50.jsonl` 的 SHA-256 为 `ff561d7a27cf3d4c85d54f4eed9c758feeffc4c4966ebe1cbe862887857e74ab`。

| 口径 | 实测 |
| --- | ---: |
| 开发集 V0.4 单路 | 44/50（88.0%） |
| 零重叠盲测 V0.4 单路 | **42/50（84.0%）** |
| 开发集与盲测累计 | **86/100** |
| 盲测离线对照 | Gold 50/50，Empty 0/50，两组评分错误均为 0 |
| 开发集已有 8 仓 | 37/43（86.0%） |
| 开发集未见 3 仓（`flask`、`seaborn`、`pylint`） | 5/7（71.4%） |
| `<1h`（两档合计） | 40/43（93.0%） |
| `1-4h` | 2/7（28.6%） |
| 输入缓存／平均步数 | 94.79%／26.90 |
| 采样费／每通过一题 | ¥14.49／¥0.345 |
| 受管容器残留 | 0 |

归档位于本地 `runs/blind-test-50/`。`controls_summary.json` 核对数据哈希、分层和双对照。`v04-blind-score/summary.json` 的逐题判定按 ID 与冻结题集对齐后计算分仓和难度成绩。`v04-blind/results.jsonl` 的缓存输入与总输入之比给出缓存率，1,345 步除以 50 给出均步，采样费用按 ¥7.2/USD 折算后除以 42 得到每通过一题的费用。`pool_status_after.json` 记录回收后的受管容器数。

同一配置换题后通过率低 **4.0 个百分点**。结果覆盖 11 个仓库，支持 V0.4 在这批独立样本上的泛化判断。未见仓只有 7 题，两个难度组的通过率按样本数解读。

## 六、跨模型横向评测与互补边界

前三行固定 V0.3 Harness 和 50 题，同口径重算费用。第四行用来观察增强定位后的主力单路。 [Week 4 Day 6 横评](devlog-week4.md)

| 模型及 Harness | 通过 | 旧 26／新 24 | 空补丁 | finished／max_steps／loop | 均步 | 缓存 | 费用 | 每通过一题 | P2P 失败项 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `deepseek-flash` V0.3 | 41/50（82.0%） | 20/26／21/24 | 1 | 36／14／0 | 30.20 | 95.8% | ¥14.56 | ¥0.355 | 0 |
| `glm-5.3-flash` V0.3 | 38/50（76.0%） | 20/26／18/24 | 0 | 42／8／0 | 29.66 | 93.2% | ¥17.57 | ¥0.462 | 0 |
| `qwen3.8-reasoner` V0.3 正式重跑 | 35/50（70.0%） | 17/26／18/24 | 9 | 39／3／8 | 25.90 | 45.0% | ¥47.99 | ¥1.371 | 0 |
| `deepseek-flash` V0.4 Preflight | **44/50（88.0%）** | 22/26／22/24 | 0 | 43／7／0 | 29.34 | 95.3% | ¥16.06 | ¥0.365 | 1 |

| 并集口径 | 覆盖 | 解释 |
| --- | ---: | --- |
| 同 V0.3 的三模型 | **46/50（92.0%）** | 候选取并集后超过各单路 |
| DeepSeek 换成 V0.4，GLM 和 Qwen 保持 V0.3 | **47/50（94.0%）** | Qwen 独有 `sympy-14248`、`pytest-7324`，GLM 与 Qwen 共同补上 `sphinx-8056` |
| 进一步合并历史轮次 | **48/50（96.0%）** | V0.2 Core 曾通过 `django-13212`，本轮三路均未复现 |

Oracle 按已评分候选事后取并集。异构三池的存档选择回放在 `FIX-054` 排序改进前实际得到 `early` **44/50、101/150 次采样、¥50.53** 和 `fixed` **42/50、150/150 次采样、¥81.61**。两轨相对 V0.4 均新增 0 项 P2P 回归，早停保留 V0.4 原有的一项失败。排序改进的验收证据是定向测试与全仓回归，台账未给出改进后的新全量得分。 [Week 4 Day 6 逐题互补](devlog-week4.md) · [FIX-054](week4-fix.md#fix-054)

历史并集仍缺 `matplotlib-26466` 和 `sphinx-9229`，复现稳定性还需考虑 `django-13212`。台账把 Matplotlib 剩余难点归于跨类生命周期推理，Sphinx 在 Preflight 已缩小定位范围且产出补丁后仍失败，Django 的历史单次通过提示跨字段语义覆盖存在采样方差。这些是冻结样本中观察到的能力边界。Qwen 对 `sympy-14248` 的补充覆盖也表明总通过率与单位成本不足以衡量模型对剩余难题的边际价值。 [Week 3 硬题复盘](week3-fix.md#fix-022) · [Week 4 Sphinx 复盘](week4-fix.md#fix-043) · [三模型结果](devlog-week4.md)

## 七、端到端 CI 自愈实战与复现指引

### 真实 GitHub Actions 红灯到 Draft PR 转绿

`Ditbr/ci-autofix-demo` 的三次演练由故障分支 push 触发。Webhook 经 ECS 转发，本机服务在 `win-docker` 上从失败 SHA 复现，用 `deepseek-flash` 修复，再在独立容器中复验。通过后由宿主机推送修复分支和创建 Draft PR，三个 PR 的 Actions 均为 `success`。原始失败 Run、PR 和绿色 Run 可按下表回查 Week 6 记录中的公开链接。 [Week 6 实战档案](devlog-week6.md)

| 故障类型 | 失败分支 | 失败 Run | Draft PR | 转绿 Run | 修改文件 | 步数 | 耗时 | 成本 |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| 逻辑缺陷 | `demo/case1-logic-bug` | 47612164732 | #1 | 47612260288 | `pricing.py` | 6 | 45.4s | ¥0.0200 |
| 边界回归 | `demo/case2-edge-regression` | 47612285177 | #2 | 47612395223 | `pricing.py` | 6 | 62.0s | ¥0.0167 |
| 多文件接口破坏 | `demo/case3-multifile-interface` | 47612422428 | #3 | 47612638584 | `pricing.py`、`receipt.py` | 7 | 136.6s | ¥0.0212 |

合计 **3/3 转绿、¥0.0579**。`/healthz` 记录接收并处理 3 项，终态在途和排队均为 0。池租约申请和释放各 6 次，释放错误 0，远端受管容器残留 **0**。Week 6 Day 5 的独立 dry-run 批次也为 **3/3**，总费用 **¥0.0425**。 [Week 6 演练与终态](devlog-week6.md)

### 本地模块、看板与质量门禁

以下为复现入口。依赖按模块选择 `.[dev,repomap,docker]`，以仓库根目录为当前目录。看板命令使用已归档的模型 Run，产物写入独立临时目录。 `file://` 支持总览和比较矩阵，独立的 Diff／轨迹文件通过本地 HTTP 加载。 [Week 5 看板验收](devlog-week5.md) · [Week 7 全回归](devlog-week7.md)

```bash
.venv/bin/coding-harness repomap --repo . --max-tokens 400
.venv/bin/pytest tests/test_aci_tools.py tests/test_agent_loop.py tests/test_context_and_events.py \
  tests/test_explorer.py tests/test_selector.py tests/test_fix_regressions.py \
  tests/test_week4_reproducers.py tests/test_sandbox_pool.py tests/test_tunnel_health.py -q

dashboard_dir="$(mktemp -d)/dashboard"
.venv/bin/coding-harness dashboard export --runs-dir runs \
  --runs week4/v01-baseline-50 week4/day3/v04-preflight-20261202-090116 \
  --include-trajectories diffs --out "$dashboard_dir" --json
.venv/bin/python -m http.server 8765 --bind 127.0.0.1 --directory "$dashboard_dir"

.venv/bin/ruff check src tests scripts
.venv/bin/mypy --strict src/harness
.venv/bin/pytest --cov=harness --cov-report=term-missing --cov-fail-under=85 -q
```

需要实时查看本地运行时可另启 `.venv/bin/coding-harness dashboard serve --runs-dir runs --host 127.0.0.1`。模型修复入口为 `.venv/bin/coding-harness solve --backend local --repo "$TARGET_REPO" --task "$PUBLIC_ISSUE" --with-repomap-tool --explorer-mode preflight --with-compaction`，在可丢弃的目标 Git 工作区中运行。 [CLI 实现](../src/harness/__main__.py)

### 50 题生成与归档选择

在配置模型和 Docker、准备锁定任务数据后，可重跑单路或选择。以下 `PUBLIC_TASKS_JSONL` 指只含五个 `AgentTask` 字段的公开任务输入。三个池分别指包含每题一份模型预测和运行结果的完成目录，按 V0.3、第二路全前缀、V0.4 Preflight 的顺序传入，`--preflight-first` 在回放时重排。移除 `--early-exit` 并采用新的输出目录可复核 `fixed` 轨。官方评分留在独立评测侧，本白皮书复核使用台账的离线聚合成绩。现代筛选器已包含 `FIX-054`，复核原分数应使用对应历史版本和归档配置。 [FIX-048 归档矩阵](week4-fix.md#fix-048) · [Day 5 编排](../scripts/run_week4_day5.sh) · [Best-of-K 接口](../scripts/run_best_of_k.py)

```bash
run_dir="$(mktemp -d)"
LLM_MODEL=deepseek-flash LLM_MAX_TOKENS=16384 LLM_TEMPERATURE=0 \
  HARNESS_KEEP_RECENT_OBSERVATIONS=0 .venv/bin/python scripts/run_agent_batch.py \
  --dataset "$PUBLIC_TASKS_JSONL" --output-dir "$run_dir/v04" \
  --workers 4 --max-steps 40 --max-cost 0.50 --thinking enabled --pipefail --with-loop-recovery \
  --with-repomap-tool --with-compaction --compaction-tokens 65000 --explorer-mode preflight
.venv/bin/python scripts/prepare_week4_reproducers.py \
  --dataset "$PUBLIC_TASKS_JSONL" --output-dir "$run_dir/qualification"
.venv/bin/python scripts/run_best_of_k.py --dataset "$PUBLIC_TASKS_JSONL" \
  --reproducers "$run_dir/qualification/reproducers.json" --output-dir "$run_dir/early" \
  --archived-pools "$V03_POOL" "$FULLPREFIX_SECOND_POOL" "$V04_POOL" \
  --preflight-first --early-exit --llm-reviewer
```

### 实机审计与性能一致性复核

在 `win-docker` 可用且镜像已缓存时，可运行有界审计及复跑。性能复验使用同样的种子和五轮参数，将优化后报告与已归档基线比较。复现原始耗时需匹配历史版本、宿主环境和负载配置。 [Week 7 审计与基准](devlog-week7.md)

```bash
audit_dir="$(mktemp -d)"
DOCKER_CONTEXT=win-docker .venv/bin/python scripts/run_security_stress.py \
  --image ci-autofix-demo:stage6 --memory-limit 2g --pids-limit 256 --out-dir "$audit_dir"
DOCKER_CONTEXT=win-docker HARNESS_RUN_DOCKER_STRESS=1 \
  HARNESS_STRESS_IMAGE=ci-autofix-demo:stage6 HARNESS_STRESS_MEMORY=256m \
  .venv/bin/pytest tests/test_security_stress.py -m docker_stress -v
DOCKER_CONTEXT=win-docker .venv/bin/coding-harness pool status --json

perf_dir="$(mktemp -d)"
.venv/bin/python scripts/benchmark_large_repo.py --num-files 10000 --runs 5 --seed 42 \
  --out-dir "$perf_dir" --compare-baseline runs/week7/perf-benchmark/baseline/benchmark_report.json
```

直接检查两份历史报告可验证表中六个摘要。命令读取合成基准输出摘要。 [基准脚本](../scripts/benchmark_large_repo.py)

```bash
python3 - <<'PY'
import json
from pathlib import Path

root = Path("runs/week7/perf-benchmark")
before, after = (
    json.loads((root / stage / "benchmark_report.json").read_text(encoding="utf-8"))["workloads"]
    for stage in ("baseline", "optimized")
)
assert len(before) == 6 and before.keys() == after.keys()
for name, record in before.items():
    assert record["output"] == after[name]["output"], name
    print(name, record["output"]["sha256"])
PY
```

### CI 自愈复验

离线回归覆盖日志解析、补丁边界、GitHub 客户端、Webhook 和独立工作区验证。联调时按 Week 6 档案准备 Demo 仓库、失败 Run、镜像和进程环境中的凭证，默认 dry-run。 [Demo 准备与参数](week6-demo-setup.md) · [Week 6 实战记录](devlog-week6.md)

```bash
.venv/bin/pytest tests/test_ci_log_parser.py tests/test_github_client.py \
  tests/test_ci_healer.py tests/test_ci_webhook.py tests/test_dashboard_server.py -q

ci_dir="$(mktemp -d)"
DOCKER_CONTEXT=win-docker .venv/bin/coding-harness ci heal \
  --repo "$DEMO_REPO" --run-id "$RUN_ID" --image "$CI_AUTOFIX_IMAGE" \
  --out-dir "$ci_dir/manual" --json
DOCKER_CONTEXT=win-docker .venv/bin/coding-harness ci serve \
  --host 127.0.0.1 --port 8780 --allowed-repos "$DEMO_REPO" \
  --image "$CI_AUTOFIX_IMAGE" --out-dir "$ci_dir/webhook"
curl -fsS http://127.0.0.1:8780/healthz
DOCKER_CONTEXT=win-docker .venv/bin/coding-harness pool status --json
```

在另一终端查询 `/healthz` 和池状态。单次 `heal` 核对复现、验证及脱敏报告，`serve` 核对队列和租约终态。真实发布实证以 Week 6 已归档的三组 Actions 记录为准。
