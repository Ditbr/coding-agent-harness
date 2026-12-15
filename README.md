# Coding Agent Harness

一个面向真实代码仓库的 Python Agent 框架。用 ReAct 与结构化 ACI 定位和修复问题，把仓库操作交给本地或 Docker 沙箱，并用独立复验、离线基准和可回放轨迹衡量修复质量。GitHub Actions 失败也能进入同一套修复闭环。

| 维度 | 实测速览 |
| --- | --- |
| 运行时 | **Python 3.11+** · **0** 个必选运行时依赖 |
| SWE-bench Verified 50 题 | 单路 **44/50 = 88.0%** · 异构 Oracle **47/50 = 94.0%** |
| Held-out 50 零调参盲测 | **42/50 = 84.0%** · 100 题累计 **86/100** · **0** 代码/Prompt 改动 |
| 输入缓存 | 高通过配置 **95.3%–97.68%**，分别来自 50 题 V0.4 与 30 题全前缀单路 |
| GitHub Actions 自愈 | **3/3** Draft PR 转绿 · 合计 **¥0.0579** · 受管容器 **0** 残留 |
| 运行时安全与性能 | `win-docker` 两档各 **6/6**、**0** 残留 · 万文件仓库最高 **10.67×** P50 加速 |
| 质量门禁 | mypy 严格模式 **58 个源文件、0 错误** · 本地语句覆盖率 **92.62%** |

[技术白皮书](docs/architecture-and-benchmark-report.md) · [面试 8+2 深挖实证库](docs/interview-prep-evidence.md) · [看板实拍](#真实看板) · [快速开始与复现](#快速开始与复现)

## 系统架构

```mermaid
flowchart TB
    CI["GitHub Actions"] -->|"失败事件"| Webhook
    subgraph Control["控制面 · macOS"]
        CLI["CLI / 批跑"] --> Agent
        Webhook["Webhook 验签与队列"] --> Healer["CI Healer"]
        Healer -->|"隔离复现、修复、独立复验"| Agent["ReAct Agent"]
        Agent <-->|"全前缀与按需压缩"| Context["Context Manager"]
        Agent <-->|"工具调用与观察"| ACI["结构化 ACI"]
        Agent --> Explorer["只读 Explorer"]
        Explorer --> Map["按需 RepoMap"]
        Explorer --> ACI
        ACI --> Local["本地工作区"]
        ACI --> Pool["SandboxPool"]
        Healer --> Pool
        Agent --> Artifacts["轨迹与模型补丁"]
        Artifacts --> Dashboard["Dashboard · HTTP / 静态导出"]
    end
    Agent <-->|"推理请求"| LLM["模型网关"]
    Pool -->|"SSH 转发"| Docker
    subgraph Execution["执行面 · Windows WSL2 / 原生 x86_64"]
        Docker["Docker Engine"] --> Workspaces["隔离容器 · 仓库、命令与测试"]
    end
    Artifacts --> Scoring["独立离线评分"]
    Scoring -->|"聚合判定"| Dashboard
    Healer -->|"复验通过并启用发布"| Draft["GitHub Draft PR"]
    Draft --> CI
```

基准任务输入由公开字段构建，评分在独立流程运行。沙箱池管理配额、租约、隧道健康和回收。CI Healer 从失败 SHA 创建独立工作区复验补丁，验证通过后可发布 Draft PR。 [架构与信任边界](docs/architecture-and-benchmark-report.md)

## SWE-bench Verified 50 题

固定 50 题采用离线评分。空补丁对照为 **0/50**，参考补丁对照为 **50/50**，外网失败和超时均为 0。下表费用为采样费用。 [Week 4 开发日志](docs/devlog-week4.md)

### V0.1 → V0.5 消融演进

| 版本 | 改动或候选策略 | 通过 | 采样数 | 输入缓存 | 采样费 |
| --- | --- | ---: | ---: | ---: | ---: |
| V0.1 | 36 步、关闭思考、滑动遮蔽 | 24/50（48.0%） | 50 | 60.46% | ¥12.77 |
| V0.2 Core | 40 步、全前缀、关闭思考 | 25/50（50.0%） | 50 | 96.37% | ¥8.39 |
| V0.2 Core 复跑 | 同配置独立复跑 | 25/50（50.0%） | 50 | 96.77% | ¥8.90 |
| V0.3 | 开启思考、按需 RepoMap、65K 安全阀 | 41/50（82.0%） | 50 | 95.76% | ¥14.56 |
| **V0.4** | **加入只读 Preflight Explorer** | **44/50（88.0%）** | 50 | 95.26% | ¥16.06 |
| V0.5 `fixed` | 三路全量采样后选择 | 43/50（86.0%） | 150 | 95.91% | ¥43.43 |
| V0.5 `early` | 原顺序，满足条件时提前退出 | 43/50（86.0%） | 102 | 95.69% | ¥32.08 |
| V0.5 Preflight 首路 `early` | Preflight 优先，满足条件时提前退出 | 44/50（88.0%） | 100 | 95.62% | ¥32.08 |

V0.4 每通过一题花费 **¥0.365**，是本组通过数最高的单路。V0.5 的三路选择实验最多追平 V0.4。 [消融口径与失败归因](docs/architecture-and-benchmark-report.md)

### Held-out 50 零调参盲测（OOD 泛化验证）

沿用冻结的 V0.4 Preflight 配置，代码和 Prompt 均无改动。盲测题目 ID 与历史 30 题、开发集 50 题均零重叠。 [盲测口径与证据](docs/architecture-and-benchmark-report.md#held-out-50-零调参盲测泛化验证)

| V0.4 单路评测 | 通过 |
| --- | ---: |
| 开发集 50 题 | 44/50 = 88.0% |
| 零重叠盲测 50 题 | **42/50 = 84.0%** |
| 两集合计 | **86/100** |

盲测 Gold 对照 **50/50**，Empty 对照 **0/50**。已有 8 仓 **37/43 = 86.0%**，全新 3 仓 `flask`、`seaborn`、`pylint` 合计 **5/7 = 71.4%**。`<1h` 题 **40/43 = 93.0%**，`1-4h` 难题 **2/7 = 28.6%**。

输入缓存 **94.79%**，均步 **26.90**，模型采样费 **¥14.49**，每通过一题 **¥0.345**，受管容器残留 **0**。

### 跨模型横向对比

| 模型与 Harness | 通过 | 输入缓存 | 采样费 |
| --- | ---: | ---: | ---: |
| `deepseek-flash` V0.3 | 41/50（82.0%） | 95.8% | ¥14.56 |
| `glm-5.3-flash` V0.3 | 38/50（76.0%） | 93.2% | ¥17.57 |
| `qwen3.8-reasoner` V0.3 正式重跑 | 35/50（70.0%） | 45.0% | ¥47.99 |
| `deepseek-flash` V0.4 Preflight | 44/50（88.0%） | 95.3% | ¥16.06 |

| 离线通过集合并集 | 覆盖 |
| --- | ---: |
| 三模型均用 V0.3 | 46/50（92.0%） |
| DeepSeek V0.4 + GLM V0.3 + Qwen V0.3 | **47/50（94.0%）** |
| 进一步纳入历史轮次 | 48/50（96.0%） |

Oracle 在离线评分后合并通过集合，刻画候选互补性。实际选择器的端到端通过率按消融表单独计量。 [同 Harness 横评与并集口径](docs/devlog-week4.md)

## 真实看板

**总览。** 真实归档中的六组 50 题 Run，包含四代 DeepSeek 配置、GLM 与 Qwen。指标表与 Pass@1／成本 Pareto 图来自 Dashboard 实际渲染。

![Harness Dashboard 总览，含六组实验指标和 Pass@1 成本 Pareto 图](docs/assets/dashboard-overview.png)

**逐题对比。** DeepSeek V0.3 与 V0.4 Preflight 的净增益矩阵，以及 `django__django-13401` 从 FAIL 到 PASS 的双侧模型 Diff。交互看板可从单题详情进入 ReAct 和 Explorer 回放。

![Harness Dashboard 逐题判定矩阵与两版模型补丁 Diff](docs/assets/dashboard-compare.png)

**轨迹回放。** Week 4 V0.4 Preflight 通过样本 `django__django-13794` 的 ReAct 步骤时间线、逐步指标和 Explorer 子轨迹摘要。

![Harness Dashboard Replay 中通过样本的 ReAct 时间线与 Explorer 子轨迹摘要](docs/assets/dashboard-replay.png)

## 真实 GitHub Actions 自愈

失败 Actions → 已签名 Webhook → 沙箱复现与修复 → 独立工作区复验 → Draft PR Actions 转绿。公开演练仓库 `Ditbr/ci-autofix-demo` 的 **3/3** 个 Draft PR 均通过 Actions，模型费用合计 **¥0.0579**，受管容器 **0** 残留。 [Week 6 实战记录](docs/devlog-week6.md)

| 故障 | 失败 Actions | 修复 Draft PR | 转绿 Actions | 模型费用 |
| --- | --- | --- | --- | ---: |
| 小计逻辑缺陷 | [47612164732](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612164732) | [#1](https://github.com/Ditbr/ci-autofix-demo/pull/1) | [47612260288](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612260288) | ¥0.0200 |
| 运费阈值边界回归 | [47612285177](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612285177) | [#2](https://github.com/Ditbr/ci-autofix-demo/pull/2) | [47612395223](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612395223) | ¥0.0167 |
| 多文件接口破坏 | [47612422428](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612422428) | [#3](https://github.com/Ditbr/ci-autofix-demo/pull/3) | [47612638584](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612638584) | ¥0.0212 |

## 安全、性能与质量

- **实机红队审计。** `win-docker` 使用 `2g` 与 `256m` 内存配额分别通过 **6/6** 项，覆盖内存与 swap、PID 上限、工作区边界、网络隔离、超时进程组和权限降级。两轮均为 **0** 受管容器残留。 [审计记录](docs/devlog-week7.md)
- **质量门禁。** Ruff 通过，mypy 严格模式检查 **58 个源文件、0 错误**。最近一次本地全仓 pytest **939 项通过、1 项跳过、42 个子测试通过**，语句覆盖率 **92.62%**，达到 **85%** 门禁。 [CI 工作流](.github/workflows/ci.yml)

在固定种子的 **10,000** 文件合成仓库上，六条优化路径的前后输出 SHA-256 **100% 一致**。以下为五轮归档测量的加速比。 [性能对照与环境](docs/architecture-and-benchmark-report.md)

| 路径 | P50 加速 | P95 加速 |
| --- | ---: | ---: |
| 工作区文件列表 `workspace_list` | **10.67×** | **10.41×** |
| 代码搜索 `search_code` | 3.34× | 3.38× |
| AST 仓库图 `repomap_ast` | 8.30× | 8.13× |
| 排序仓库图冷缓存 `repomap_ranked_cold` | 1.14× | 1.16× |
| 排序仓库图热缓存 `repomap_ranked_warm` | 3.71× | 3.72× |
| 事件流 `event_stream_jsonl` | 3.63× | 4.30× |

## 快速开始与复现

在仓库根目录用 **Python 3.11+** 执行。以下标准库单测覆盖 ACI、模拟模型修复闭环、上下文和事件流。

```bash
PYTHONPATH=src:tests python3 -m unittest -v test_aci_tools test_agent_loop test_context_and_events
PYTHONPATH=src python3 -m harness repomap --repo . --ast-only --max-tokens 400
```

按需安装开发、排序 RepoMap 和 Docker SDK 依赖。运行真实修复前将网关配置注入进程环境，准备可丢弃的目标 Git 工作区 `TARGET_REPO` 和公开问题描述 `PUBLIC_ISSUE`。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev,repomap,docker]'
.venv/bin/coding-harness solve --backend local --repo "$TARGET_REPO" --task "$PUBLIC_ISSUE" \
  --with-repomap-tool --explorer-mode preflight --with-compaction
```

### 看板与沙箱池

看板需要本地模型 Run 归档。准备只含六组生成产物和判定字段的 `DASHBOARD_RUNS_DIR`，在临时目录导出后通过回环 HTTP 加载逐题 Diff 和轨迹。 [六组 Run 与截图复现](docs/week8-plan.md#stage-3--看板导出)

```bash
dashboard_tmp="$(mktemp -d)"
(
  trap 'rm -rf -- "$dashboard_tmp"' EXIT
  .venv/bin/coding-harness dashboard export --runs-dir "$DASHBOARD_RUNS_DIR" \
    --runs week4/v01-baseline-50 week4/day3/v02-core \
    week4/day3/v03-reasoning-20261201-194301 week4/day3/v04-preflight-20261202-090116 \
    week4/day6/v03-glm-5.3-flash-50 week4/day6/v03-qwen3.8-reasoner-50 \
    --include-trajectories diffs --out "$dashboard_tmp/dashboard" --json &&
    .venv/bin/python -m http.server 8765 --bind 127.0.0.1 --directory "$dashboard_tmp/dashboard"
)
```

浏览器打开 `http://localhost:8765`，用 Ctrl+C 结束临时服务。也可用内置的 `dashboard serve` 查看准备好的归档。池命令使用当前 Docker context。

```bash
.venv/bin/coding-harness dashboard serve --runs-dir "$DASHBOARD_RUNS_DIR" --host 127.0.0.1
.venv/bin/coding-harness pool status --json
.venv/bin/coding-harness pool gc --dry-run --max-age 1800
```

### CI 自愈、实机审计与性能

先按演练指南配置 `DEMO_REPO`、`RUN_ID`、`CI_AUTOFIX_IMAGE` 与进程环境。以下 CI 命令默认 dry-run。 [Demo 演练准备](docs/week6-demo-setup.md)

```bash
ci_dir="$(mktemp -d)"
DOCKER_CONTEXT=win-docker .venv/bin/coding-harness ci heal \
  --repo "$DEMO_REPO" --run-id "$RUN_ID" --image "$CI_AUTOFIX_IMAGE" --out-dir "$ci_dir/manual"
DOCKER_CONTEXT=win-docker .venv/bin/coding-harness ci serve \
  --host 127.0.0.1 --port 8780 --allowed-repos "$DEMO_REPO" \
  --image "$CI_AUTOFIX_IMAGE" --out-dir "$ci_dir/webhook"
```

实机审计需要可用的 `win-docker` 和已缓存的演练镜像。性能命令引用本地历史基线，复验匹配同一文件数、轮次与种子。

```bash
DOCKER_CONTEXT=win-docker .venv/bin/python scripts/run_security_stress.py \
  --image ci-autofix-demo:stage6 --memory-limit 2g --pids-limit 256 --out-dir "$(mktemp -d)"
.venv/bin/python scripts/benchmark_large_repo.py --num-files 10000 --runs 5 --seed 42 \
  --out-dir "$(mktemp -d)" --compare-baseline runs/week7/perf-benchmark/baseline/benchmark_report.json

.venv/bin/ruff check src tests scripts
.venv/bin/mypy src/harness scripts/verify_release_bundle.py scripts/generate_release_checksums.py scripts/build_desktop_backend.py
.venv/bin/pytest -q --cov=harness --cov-report=term-missing --cov-fail-under=85
```

50 题单路生成、三路候选回放、256m 审计复跑与 SHA-256 复核命令见技术白皮书。 [完整复现指引](docs/architecture-and-benchmark-report.md)

## MCP 双向支持（Client & Server）

Harness 可通过 stdio 将仓库工具提供给 Claude Desktop、Cursor、Antigravity 和 Codex CLI，也可在 `solve` 中挂载外部 MCP 工具。服务端默认开放五个只读工具，可用 `--allow-write` 开放 `edit_file`。

```bash
.venv/bin/coding-harness mcp serve --repo .
.venv/bin/coding-harness mcp list --mcp-config .mcp.json.example --strict --json
.venv/bin/coding-harness solve --repo "$TARGET_REPO" --task "$PUBLIC_ISSUE" --mcp-config .mcp.json
```

用 `mcp config-example` 生成客户端配置，或基于 `.mcp.json.example` 编写供 Harness 加载的 `.mcp.json`。

## 独立桌面工作台（Electron 跨平台）

桌面安装包内置 Harness 后端，支持 macOS Apple Silicon / Intel、Windows x64 和 Linux x64。预装 Git 后可使用差异和撤销，配置兼容的模型服务后即可运行任务。工作台集成近期会话、ReAct 对话流、Git Diff 与任务输入框，并支持实时切换 `中文` / `EN`。 [下载与验签](docs/desktop-guide.md#下载与验签) · [三分钟上手 / Quickstart](docs/quickstart-3min.md)

- **Solve Studio** 发起或停止修复，实时查看事件、步数、缓存、费用与 Git Diff。
- **Dashboard** 浏览工作区的 Run 总览、对比与轨迹回放。
- **MCP Hub** 发现已配置的 MCP 工具，生成并复制客户端配置。
- **Sandbox Pool** 在安装 Docker extra 的源码环境中查看 Docker 及受管容器状态，预览或执行垃圾回收。
- **Settings** 集中管理 LLM 网关、脱敏 API Key、多密钥池、采样、人民币计费及 Harness、Context 和 Sandbox 默认参数，并可一键测试连接。Composer 支持为单次 Solve 选择其他模型。

源码开发时，从仓库根目录安装 Harness CLI 和桌面依赖，再启动工作台。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
npm --prefix desktop ci
npm --prefix desktop start
```

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [桌面工作台指南](docs/desktop-guide.md) | 下载安装、平台验签、校验和、应用更新和历史恢复 |
| [三分钟上手 / Quickstart](docs/quickstart-3min.md) | 双语首次运行演示，配置模型、完成修改并撤销 |
| [隐私政策 / Privacy Policy](docs/privacy-policy.md) · [第三方声明](THIRD_PARTY_NOTICES.txt) | 数据留存与清除、网络请求、诊断包和随包许可 |
| [发布签核单](docs/release-signoff-template.md) | 公测观察、正式版复验、人工批准与异常恢复 |
| [MCP 配置指南](docs/mcp-guide.md) | 客户端接入、外部工具挂载、安全边界与实跑命令 |
| [技术白皮书](docs/architecture-and-benchmark-report.md) | 系统架构、五个反转案例、离线评测、性能与 CI 复现 |
| [面试 8+2 深挖实证库](docs/interview-prep-evidence.md) | 十题的设计取舍、实测对照、源码定位与追问 |
| [总计划](plan.md) · [Week 8 执行计划](docs/week8-plan.md) | 八周路线与收官验收 |
| [项目进展](docs/progress.md) · [阶段结果](result.md) | 各阶段进度与评测结果 |
| [问题台账](fix.md) · [Week 3](docs/week3-fix.md) · [Week 4](docs/week4-fix.md) | 故障归因、修复与回归证据 |
| [Week 1](docs/devlog-week1.md) · [Week 2–3](docs/devlog-week2-3.md) · [Week 4](docs/devlog-week4.md) | 基线、上下文与工具消融、扩到 50 题及横评 |
| [Week 5](docs/devlog-week5.md) · [Week 6](docs/devlog-week6.md) · [Week 7](docs/devlog-week7.md) | 沙箱池与看板、真实 CI 自愈、安全与性能 |
| [Week 8](docs/devlog-week8.md) | 白皮书、面试实证、最终回归与 `v1.0.0` 本地封板 |

## 八周演进路线

- [x] **Week 1** 冻结 30 题与 5 题冒烟集，验证异构 Docker 评测闭环。
- [x] **Week 2** 建立 36 步基线，定位静态 RepoMap、旧门禁与上下文压缩的负收益。
- [x] **Week 3** 拆开推理与评分数据，引入全前缀、按需 RepoMap 和只读 Explorer。
- [x] **Week 4** 扩到 50 题，完成 V0.1–V0.5 消融、多候选回放与跨模型比较。
- [x] **Week 5** 交付异步沙箱池和交互式轨迹看板。
- [x] **Week 6** 跑通 GitHub Actions 自愈与 Draft PR 复验。
- [x] **Week 7** 完成实机安全审计、万文件性能对照与质量门禁。
- [x] **Week 8** 交付白皮书、8+2 面试实证和真实看板截图，完成最终回归、文档同步与 `v1.0.0` 本地封板。

## License

本项目采用 MIT 许可证。 [LICENSE](LICENSE)
