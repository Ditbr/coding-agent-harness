# coding-agent-harness

Repo-level Coding & CI Self-Healing Agent Harness — 面向真实代码仓库的自主 Issue 修复与 CI 自愈智能体系统（Docker 隔离沙箱、ACI 工具层、Tree-sitter Repo Map、长上下文工程与 SWE-bench 自动化评测闭环）。

## 核心架构

```mermaid
flowchart LR
    AC["AgentController<br/>ReAct 状态机 / 预算与死循环熔断"] --> CTX["ContextManager<br/>静态前缀缓存 / Observation Masking / Compaction"]
    AC --> LLM["OpenAICompatibleClient<br/>网关接入 / 重试 / Cache 计费"]
    AC --> REG["ToolRegistry & ACI Tools<br/>view_file / search_code / edit_file(AST护栏) / run_command"]
    REG --> RT["SandboxRuntime<br/>LocalWorkspaceRuntime / DockerSandboxRuntime"]
    AC --> ES[("EventStream<br/>Append-only Pub/Sub")]
    ES --> LOG["JsonlTrajectoryLogger<br/>全链路轨迹落盘与消融分析"]
```

## 目录结构

```text
coding-agent-harness/
├── pyproject.toml                     # 项目配置与可选依赖（docker / repomap / eval / dev）
├── .env.example                       # LLM 网关、预算与沙箱环境变量模板
├── docs/
│   ├── coding-agent-study-guide.md    # 深度学习手册（论文 / 博客 / 架构 / 面试题）
│   ├── coding-agent-study-guide.docx  # 深度学习手册（Word 版）
│   ├── week1-plan.md                  # 第一阶段每日执行计划与验收清单
│   ├── week3-plan.md                  # 第三阶段每日执行计划与验收清单
│   ├── week3-fix.md                   # 第三阶段问题台账与 Day 3 消融复盘
│   ├── devlog-week1.md                # 第一阶段实测与轨迹复盘
│   └── progress.md                    # 阶段进展、异构远端执行架构与并发基准
├── learn.md                           # Week 1 技术笔记与设计取舍
├── result.md                          # Week 1 验证结果、命令与踩坑记录
├── data/                              # 固定的 Verified 30 题评测集与 5 题冒烟集
├── scripts/                           # 抽样、Docker 批量修复与 SWE-bench 评测
├── src/harness/
│   ├── config.py                      # LLM / Sandbox / Context / Harness 配置
│   ├── events/                        # Typed Action/Observation/Event + EventStream + JSONL Logger
│   ├── runtime/                       # SandboxRuntime 抽象 + Local / Docker 隔离沙箱
│   ├── tools/                         # ToolRegistry + 5 个正交 ACI 工具（含 3 级容错编辑与 AST 拦截）
│   ├── llm/                           # OpenAI 兼容网关客户端（零三方依赖）+ MockLLMClient
│   ├── context/                       # 静态前缀保缓存 + Observation Masking + Compaction
│   ├── repomap/                       # Python AST 代码骨架生成（后续升级 Tree-sitter + PageRank）
│   ├── agent/                         # AgentController（ReAct 循环 / 费用熔断 / 重复调用检测）
│   └── eval/                          # SWE-bench JSONL 导出器 + E1~E6 失败归因与消融统计
└── tests/                             # 离线单元测试与端到端 Mock Agent 修复测试
```

## 快速开始

核心框架零外部依赖（Python 3.11+ 标准库即可直接运行与测试）：

```bash
# 1. 运行全量单元测试（含端到端 Mock Agent 自动修 Bug 闭环测试）
PYTHONPATH=src python3 -m unittest discover -s tests -v

# 2. 生成当前仓库的 AST 代码地图
PYTHONPATH=src python3 -m harness repomap --repo .

# 3. 连接你的 LLM 网关运行本地任务
cp .env.example .env
# 编辑 .env，填写中科大网关密钥。示例默认配置为 deepseek-flash。
set -a
source .env
set +a
PYTHONPATH=src python3 -m harness solve --repo /path/to/repo --task "Fix failing unit test ..." --with-repomap
```

安装扩展能力（Docker SDK / Tree-sitter / SWE-bench）：

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[all]"
```

批跑可在本地 `.env` 中用 `LLM_API_KEYS` 配置多个 Key，支持逗号、分号或换行分隔。`LLM_API_KEY` 仍可用于单 Key 配置，两者并存时合并去重。批跑按任务绑定 Key，分别限流以复用网关缓存，硬熔断后将任务永久重绑到可用 Key。日志会脱敏所有配置的 Key。[多 Key 实现与验收](docs/week4-fix.md#fix-052)

## Week 1 SWE-bench 冒烟

固定数据来自 SWE-bench Verified 的指定修订。30 题按仓库和难度分层，5 题冒烟集跨 5 个仓库，且都属于 30 题集合。运行 `python scripts/sample_swebench.py` 可以校验固定文件。 [SWE-bench Verified](https://huggingface.co/datasets/SWE-bench/SWE-bench_Verified/tree/78f471bf655a3137b2e8a75af1501690ec009ec3)

安装 `.[dev,eval,docker]` 后，在仓库根目录运行。Docker 需要支持 `linux/amd64`。每次运行使用新输出目录。

```bash
python scripts/run_swebench_eval.py --mode empty --output-dir runs/smoke/empty
python scripts/run_swebench_eval.py --mode gold --output-dir runs/smoke/gold

set -a
source .env
set +a
python scripts/run_agent_batch.py --output-dir runs/smoke/agent
python scripts/run_swebench_eval.py --mode predictions \
  --predictions runs/smoke/agent/predictions.jsonl --output-dir runs/smoke/scored
```

批跑预算默认读取环境配置，可用 `--max-steps` 和 `--max-cost` 覆盖。示例 `.env.example` 为 20 步和每题 $0.15，收到每步用量后检查预算。批跑目录包含 `predictions.jsonl`、`results.jsonl` 和逐题 JSONL 轨迹。评测目录的 `summary.json` 包含 Pass@1、F2P/P2P 列表和耗时。完整 30 题可通过 `--dataset data/swebench_verified_30.jsonl` 指定。

Week 1 实测通过 Empty Patch **0/5** 和 Gold Patch **5/5** 校验，DeepSeek Flash 冒烟为 **2/5（40%）**。 [实测与轨迹复盘](docs/devlog-week1.md)

## 批跑重试与消融

批跑与官方评测都在输出目录逐题保存结果。首次运行使用新目录，恢复时复用相同输入并追加 `--resume`。批跑重新运行缺失或 `error` 的实例，评测重新运行缺失、超时或 `evaluation_error` 的实例。批跑、候选筛选与官方评测默认四路并发，可用 `--workers` 控制。评测连接错误默认重试两次，`--retries` 和 `--docker-timeout` 可配置。

```bash
python scripts/run_agent_batch.py --dataset data/swebench_verified_30.jsonl \
  --max-steps 20 --max-cost 0.15 --workers 4 --output-dir runs/baseline
python scripts/run_swebench_eval.py --dataset data/swebench_verified_30.jsonl \
  --mode predictions --predictions runs/baseline/predictions.jsonl \
  --workers 4 --output-dir runs/baseline-score
```

默认批跑保留 V0.1 行为。分别加入以下选项，使用同一题集、模型和预算进行消融。

| 批跑选项 | 作用 |
| --- | --- |
| `--pipefail` | 管道中的测试进程失败时，将失败退出码传回 Agent。独立本地和 Docker Runtime 默认启用。 |
| `--with-loop-recovery` | 跳过第一次触发循环保护的调用，建议调整操作，提供 checkpoint 和 rollback。 |
| `--with-verification` | 用仓库工作树验证业务补丁。`run_test` 和 `run_command` 均可记录测试结果，证据绑定到业务源码差异。提交前清理既有测试修改和新增临时文件。该选项同时启用 pipefail。 |
| `--with-repomap` | 使用 Tree-sitter Python 解析和 Personalized PageRank 生成仓库图，需安装 `.[repomap]`。 |
| `--with-repomap-tool` | 注册只读 `get_repo_map`，按问题描述、查询和焦点文件生成局部仓库图。首次模型请求只包含工具定义与调用指引。 |
| `--explorer-mode preflight\|tool` | 在主任务首轮前运行一次只读探索，或由主任务按需委派。`--with-explorer` 等同于 `tool`。 |
| `--with-compaction` | 达到 `--compaction-tokens` 阈值（默认 65,000 个估算 Token）时单独请求 LLM 汇总旧历史，原样保留最近六轮，带 6 轮冷却与 25% 净缩减门禁。摘要不合格或收益不足时保留完整上下文。 |

默认保留完整消息前缀。将 `HARNESS_KEEP_RECENT_OBSERVATIONS` 设为正数可复现历史滑动遮蔽实验。

`scripts/select_verified_patches.py` 对最多三份候选预测独立执行既有测试回归检查和正向复现，优先选择两项均通过的补丁。`--reproducers` 接收按实例 ID 和检查名组织的 JSON，值为基于公开问题描述和干净仓库编写的 Python 源码。每个程序提供 `check() -> bool`，在干净基线上复现问题时返回 `False`，在候选上验证修复时返回 `True`。只验证并提交源码 hunks，移除的非源码路径会写入判定记录。异常或超时记为未验证。证据不足时按复现通过、零回归、合法源码补丁依次降级择优，同级平局时可开启 `--llm-reviewer` 由零泄露 LLM Diff 评审器按问题描述与源码 Diff 完整性决胜（异常时自动回退），只有没有可选源码补丁时才输出空补丁。`decisions.json` 记录各门结果、候选等级及评审理由。[复现清单示例](tests/fixtures/selector_reproducers.json)

```bash
python scripts/run_best_of_k.py --dataset case-set.jsonl --reproducers reproducers.json \
  --output-dir runs/best-of-3 --workers 4 --llm-reviewer
```

批跑使用两路 full-prefix 和一路 preflight Explorer，筛选结果写入 `selection/`。添加 `--early-exit` 后，已通过双门禁的实例直接锁定，后续采样只覆盖其余实例。采样笔数、费用和 Agent 耗时记录在 `selection/sampling.json`。评测和筛选默认使用 6 个 worker 并按仓库错峰调度，官方评分在筛选完成后单独执行。

`scripts/compare_harness_runs.py` 读取基线和消融组的批跑与评测产物，报告 Pass@1、首次用 `view_file` 或 `edit_file` 命中金标准文件的步数、空补丁数、缓存命中率、Token 和成本。可重复传入 `--variant RUN SCORE` 生成成组对比报告。

评测提供 `--network none`，可用相同 Gold/Empty 对照核查隔离时的行为。先对完整 30 题做默认网络对照，再用其中 5 道 Requests 题做隔离对照。`scripts/audit_swebench_controls.py` 生成逐题记录，`--noise-audit` 可在评分中并列报告原始全量指标和排除有外网故障证据的子集指标。

Windows Docker 隧道端点通过本地 `.env` 或环境变量配置，模板见 [.env.example](.env.example)。 Docker 沙箱默认尝试复用 SDK 连接，可用 `SANDBOX_DOCKER_EXEC=cli` 进行 CLI 对照。

在 Windows PowerShell 中运行 `scripts/configure_wsl_resources.ps1` 可为当前账户写入 20 GB、24 线程和 4 GB swap 的 WSL2 配额并保留原文件备份。活动任务结束后运行 `wsl --shutdown` 并重启 Docker Desktop。从启用 Docker 集成的 WSL2 发行版内运行 `bash scripts/wsl_benchmark.sh scripts/run_agent_batch.py …` 可直连 Docker Unix socket，Agent 批跑使用 4 核、4 GB 和默认 4 路并发。

Week 2 冻结 30 题的 Gold 对照为 **26/30（86.7%）**，首轮 20 步 V0.1 基线为 **10/30（33.3%）**，原外网噪声审计口径下为 **10/27（37.0%）**。36 步基线官方 Pass@1 为 **17/30（56.7%）**，按原外网噪声审计为 **17/27（63.0%）**。四组评测已完成。 [消融对比](runs/week2/ablation-36steps.md) [项目进展](docs/progress.md)

Week 3 保留冻结 30 题的主指标，并使用新版网络噪声审计统一计算 26 题去噪子集。完成零泄露工作树门禁、根因级 Harness 优化、Day 3 全前缀高缓存实验（`HARNESS_KEEP_RECENT_OBSERVATIONS=0`，单路 **22/30 = 73.3% / 去噪 21/26 = 80.8% / 缓存 97.68% / 总成本 ¥8.02**）、按需 `get_repo_map`、只读 Explorer Subagent 与 Day 6 **Best-of-3 双门禁 4 级 Verifier + 零泄露 LLM Diff Reviewer** 后，同模型（`deepseek-flash`）30 题全量官方 Pass@1 达到 **`24/30（80.0%）`**，26 题去噪子集达 **`23/26（88.5%）`**（较全前缀单路 `+2/-0` 零退化、0 空补丁、0 基础设施失败、100% 打满三池干净 Oracle 上限）。 [项目进展](docs/progress.md#week-3-day-4--day-6--模块重构explorer双门禁-verifier-与执行面提速截至-2026-11-30) · [Week 3 修复台账](docs/week3-fix.md) · [执行计划](plan.md) · [问题台账](fix.md)

## Week 4 · 50 题零噪声消融与跨模型评测

50 道锁定 SWE-bench Verified 题通过离线对照，Gold **50/50**、Empty **0/50**，外网失败与超时均为 0。`deepseek-flash` 单路由 V0.1 的 **24/50** 经 V0.2 **25/50**、V0.3 **41/50** 升至 V0.4 Preflight 的 **44/50（88.0%）**。V0.5 零泄露归档回放将 Preflight 置首后，早停也达 **44/50**，后两路估算少采样 50%。[完整消融与 E1～E6](docs/week4-fix.md#fix-048)

固定 V0.3 全前缀 Harness，`deepseek-flash`、`glm-5.3-flash`、`qwen3.8-reasoner` 分别通过 **41/50、38/50、35/50**。Qwen 首次通过 `sympy-14248`，同 Harness 并集 **46/50（92.0%）**，换入 DeepSeek V0.4 Preflight 后异构 Oracle 达 **47/50（94.0%）**，历史累计 **48/50（96.0%）**。[Week 4 开发日志](docs/devlog-week4.md) · [Day 6 报告](runs/week4/day6/report.md)

## Week 5 · 并发沙箱池与交互式轨迹看板

生成批跑使用带资源配额和仓库错峰的沙箱池，支持托管容器精准回收、隧道健康恢复和优雅停机。查看 Docker 连通性及托管容器，预演超龄容器清理。

```bash
coding-harness pool status --json
coding-harness pool gc --dry-run --max-age 1800
```

去掉 `--dry-run` 执行清理。看板服务默认监听 `127.0.0.1`，按需加载逐题 Diff、ReAct 步骤和 Explorer 子轨迹。

```bash
coding-harness dashboard serve --runs-dir runs --port 8765 --open
coding-harness dashboard export --runs-dir runs \
  --runs week4/v01-baseline-50 week4/day3/v04-preflight-20261202-090116 \
  --include-trajectories diffs --out /tmp/harness-dashboard-week4 --json
```

导出目录须位于 `runs/` 之外。直接打开导出的 `index.html` 可看总览和对比矩阵。通过本地 HTTP 打开静态包可加载逐题 Diff 与轨迹。[Week 5 开发日志](docs/devlog-week5.md) · [Week 5 计划](docs/week5-plan.md)

## Week 6 · GitHub Actions CI 自愈

`ci heal` 处理指定的失败 Run，`ci serve` 接收带签名的 GitHub Webhook 并异步处理白名单仓库的失败事件。先按演练指南配置本地凭证和带测试依赖的容器镜像，再执行以下命令。 [Demo 演练准备](docs/week6-demo-setup.md)

```bash
coding-harness ci heal --repo "$DEMO_REPO" --run-id "$RUN_ID" \
  --image "$CI_AUTOFIX_IMAGE" --out-dir "$HOME/week6-demo-results/manual/$RUN_ID"

coding-harness ci serve --host 127.0.0.1 --port 8780 --allowed-repos "$DEMO_REPO" \
  --image "$CI_AUTOFIX_IMAGE" --out-dir "$HOME/week6-demo-results/webhook"
```

两个命令默认 dry-run，验证成功后仍只保留本地报告。显式加 `--create-pr` 可在验证通过后发布 Draft PR。真实 Demo 已完成 **3/3 Draft PR 转绿**，总计 **¥0.0579**，远端受管容器 **0** 残留。 [公开 Demo PR](https://github.com/Ditbr/ci-autofix-demo/pulls) · [Week 6 计划](docs/week6-plan.md) · [Week 6 开发日志](docs/devlog-week6.md)

## Week 7 · 红队安全压测、万文件性能基准与质量门禁

- **运行时隔离**。Docker 文件操作拒绝工作区越界与链式软链接逃逸，本地超时回收独立进程组。`win-docker` 正式审计在 `2g` 内存、256 PID 上限下 **6/6 通过**，耗时 **44.941s**，受管容器 **0** 残留。Stage 5 在 `256m` 下复跑仍为 **6/6**、**0** 残留。
- **万文件基准**。6 条路径的输出 SHA-256 **100% 一致**。P50 文件列表加速 **10.67×**，搜索 **3.34×**，排序 RepoMap 热查询 **3.71×**。
- **质量门禁**。mypy 严格模式检查 **44 个源文件、0 个错误**，语句覆盖率 **92.71%**，通过 CI 的 **85%** 门禁。全仓 **493 项通过、1 项跳过、36 个子测试通过**，必选运行时依赖 **0**。

从仓库根目录运行质量检查和万文件基准。

```bash
.venv/bin/ruff check src tests scripts
.venv/bin/mypy src/harness
.venv/bin/pytest --cov=harness --cov-report=term-missing --cov-fail-under=85 -q
.venv/bin/python scripts/benchmark_large_repo.py --num-files 10000 --runs 5 \
  --out-dir runs/week7/perf-benchmark/current
```

将 Docker 上下文设为 `win-docker` 后，从本地复跑审计并核对远端受管容器数量。

```bash
HARNESS_RUN_DOCKER_STRESS=1 HARNESS_STRESS_IMAGE=ci-autofix-demo:stage6 HARNESS_STRESS_MEMORY=256m \
  .venv/bin/pytest tests/test_security_stress.py -m docker_stress -v
.venv/bin/coding-harness pool status --json
```

性能对照、静态看板导出及 CI 自愈 dry-run 结果见收官记录。 [Week 7 计划](docs/week7-plan.md) · [Week 7 开发日志](docs/devlog-week7.md)

## 演进路线（8 周计划）

- [x] **V0.0 基础框架**：EventStream + Local/Docker SandboxRuntime + 正交 ACI 工具 + ContextManager + AgentController + Eval 脚手架与全套单测
- [x] **V0.1 Baseline**：接入 SWE-bench Verified 30 题子集与 Docker 评测闭环，产出 Baseline 分数
- [x] **V0.2 精准定位**：V0.1 Bad Case 归因（E1~E6）+ Tree-sitter & Personalized PageRank Repo Map 升级
- [x] **V0.3 长上下文与容错**：阈值自动 Compaction + Git Checkpoint/Rollback + 网关 Prompt Caching 降本验证
- [x] **V0.4 验证闭环与解耦**：Reproduce → Fix → Verify 门禁 + 只读 Explorer Subagent + 50 题完整消融表
- [x] **Week 5 执行面与可观测性**：异步并发沙箱池、托管容器 GC、隧道健康恢复、零构建轨迹回放与消融看板
- [x] **Week 6 CI 自愈**：GitHub Webhook 异步队列、隔离复现与回归验证，真实 **3/3 Draft PR 转绿**
- [x] **Week 7 运行时安全、性能与质量**：实机审计 **6/6**，万文件基准，严格类型检查与 **85%** 覆盖率门禁
