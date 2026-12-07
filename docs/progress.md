# Coding Agent Harness 项目进展报告

> 更新日期：2026-12-07
>
> 相关文档：[学习手册](coding-agent-study-guide.md) · [Week 1 计划](week1-plan.md) · [Week 1 开发日志](devlog-week1.md) · [Week 4 计划](week4-plan.md) · [Week 4 开发日志](devlog-week4.md) · [Week 4 问题台账](week4-fix.md) · [Week 5 计划](week5-plan.md) · [Week 5 开发日志](devlog-week5.md) · [Week 6 计划](week6-plan.md) · [Week 6 开发日志](devlog-week6.md) · [Week 7 计划](week7-plan.md) · [Week 7 开发日志](devlog-week7.md) · [Week 8 计划](week8-plan.md) · [技术白皮书](architecture-and-benchmark-report.md) · [面试实证库](interview-prep-evidence.md) · [Week 8 开发日志](devlog-week8.md) · [技术笔记](../learn.md) · [验证与踩坑](../result.md)

---

## 一、总体进度一览

| 阶段 | 状态 | 核心里程碑 |
| :--- | :---: | :--- |
| **V0.0 基础框架** | ✅ 已完成 | EventStream、Local/Docker SandboxRuntime、正交 ACI 工具、ContextManager、AgentController、Eval 脚手架与全套单测 |
| **Week 1 评测底座与冒烟** | ✅ 已完成 | 锁死 30 题分层 Verified 子集与 5 题冒烟集；Empty 0/5 & Gold 5/5 双校验；DeepSeek 真实冒烟 **2/5（40%）**、缓存命中 **67.8%**、总计 **$0.052** |
| **执行面异构解耦与提速** | ✅ 已完成 | 将 70+ GB 容器镜像与 `x86_64` 算力迁移至远端 Windows WSL2（32 GB 内存 + 独立数据盘），通过国内云主机反向 SSH 隧道解耦控制面与执行面；4 并发 Gold 验收提速 **2.71x**（`210.9s → 77.7s`） |
| **Week 2 V0.1 Baseline** | 36 步基线已出分 | 30 题 Gold 对照 **26/30（86.7%）**，首轮 20 步基线 **10/30（33.3%）**。 |
| **V0.2–V0.4 消融** | ✅ 四组评测已完成 | RepoMap v1 通过 12/30，护栏 v1 通过 16/30，Compaction 60K 通过 15/30。 |
| **Week 3 Day 1–5** | ✅ 已完成 | 零泄露门禁 + CNY 计费 + 全前缀高缓存达 **22/30（去噪 21/26 = 80.8%，缓存 97.68%，¥8.02）**；重构按需 `get_repo_map`（22/30，攻克 `pytest-10356`）、语义压缩护栏（`FIX-023`~`025`）与只读 Explorer（`preflight`/`tool` + `FIX-030`）。 |
| **Week 3 Day 6** | ✅ 已完成 | 双门禁 4 级分层 Verifier + 零泄露 LLM Diff Reviewer 全量官方冷评达 **`24/30（80.0%）` / 去噪 `23/26（88.5%）`**（`+2/-0`，0 空补丁，打满三池 Oracle，`archived` 亦达 `23/30`）；WSL2 扩容 `24C / 19.53 GiB` + 6 并发错峰排程（`319.6s`）+ Docker SDK 长连接并发。 |
| **Week 3 Day 7** | ✅ 已完成 | 全功能 CLI（`solve` 全选项 + `--best-of K` + PageRank `repomap`）、Docker 启动指数退避自愈、GitHub Actions CI 与 [devlog-week2-3.md](devlog-week2-3.md)；全仓 **94 项单测全绿**。 |
| **Week 4 Day 1–4** | ✅ 已完成 | 锁定 50 题零外网噪声 Verified 集（Gold `50/50`、Empty `0/50`）；单路严格单调演进：**V0.1 `24/50 (48.0%)`** → **V0.2 `25/50 (50.0%)`** → **V0.3 `41/50 (82.0%)`**（闭环 `FIX-033` `-43.9%`）→ **V0.4 Preflight Explorer 单路新高 `44/50 (88.0%)`**（新 24 题 `91.7%`，`+3/-0` vs V0.3、`+20/-0` vs V0.1，0 空补丁、0 循环、缓存 `95.26%`、¥16.06）。 |
| **Week 4 Day 5** | ✅ 已收官 | V0.5 纯零泄露双轨归档完成（`FIX-044`/`046`/`047`/`048` 闭环）：原顺序双轨 `43/50`；**`V0.4 preflight` 置首后 `early` 达 `44/50（88.0%）`**（`+sympy-15875` 反超 `fixed` `43/50`），早停精确率 **`92.0%`**，总采样 `150 → 100`（后两路省 **`50.0%`** / ¥11.34），验证耗时 `26m02s` 持平 `fixed`。[消融矩阵](week4-fix.md#fix-048) |
| **Week 4 Day 6–7** | ✅ 已收官 | 同 Harness 三档 V0.3 单路通过数为 **41 / 38 / 35（各 50 题）**，异构 Oracle **47/50（94.0%）**，历史累计 **48/50（96.0%）**。异构三池纯零泄露回放 `early` **44/50**、`fixed` **42/50**，完成 `FIX-050`～`054`。[Day 6 复盘](week4-fix.md#day6-review) · [FIX-054](week4-fix.md#fix-054) |
| **Week 5** | ✅ 已收官 | 并发沙箱池、托管容器 GC、隧道熔断与优雅停机完成。看板扫描 **105** 个真实 Run，验收四类样本和五组静态导出。全仓 **253 passed, 36 subtests passed**。[Week 5 开发日志](devlog-week5.md) |
| **Week 6** | ✅ 已收官 | 真实 GitHub Webhook → 隔离修复与验证 → **3/3 Draft PR 转绿**，合计 **¥0.0579**，远端受管容器 **0** 残留。全仓 **437 passed, 36 subtests passed**。[Week 6 开发日志](devlog-week6.md) |
| **Week 7** | ✅ 已收官 | `win-docker` 实机审计 **6/6 通过、0 容器残留**。万文件性能基准 6 条路径的输出 SHA-256 **100% 一致**。严格类型检查 44 个源文件，覆盖率 **92.71%**，全仓 **493 项通过、1 项跳过、36 个子测试通过**。 [Week 7 开发日志](devlog-week7.md) |
| **Week 8** | ✅ 已收官 | 交付七章白皮书、8+2 道面试实证题、两张真实看板截图及旗舰 README。Ruff 和严格 mypy 均通过，全仓 **493 项通过、1 项跳过、36 个子测试通过**，覆盖率 **92.71%**。本地 annotated tag `v1.0.0` 标记收官提交。 [Week 8 开发日志](devlog-week8.md) |
| **Post-v1.0.0 盲测验证** | ✅ 已完成 | V0.4 Preflight 在零重叠 Held-out 50 上零调参单路通过 **42/50（84.0%）**，与开发集 50 题累计 **86/100**。 [盲测口径与证据](architecture-and-benchmark-report.md#held-out-50-零调参盲测泛化验证) |

---

## 二、控制面与执行面解耦架构（阶段性工程突破）

### 1. 解决的核心痛点
- Apple Silicon 开发机本地缓存 30 个 SWE-bench `linux/amd64` 镜像占用约 **73.6 GB** 磁盘，且通过 Rosetta 2 转译执行科学计算测试耗时高、并发受限。
- 将重型镜像存储与容器算力剥离至独立的原生 `x86_64` 宿主机（Windows + WSL2 Docker Desktop），开发机仅运行轻量控制面。

### 2. 架构拓扑

```mermaid
flowchart LR
    CTRL["开发机（轻量控制面）<br/>AgentController / ContextManager / 轨迹落盘"] -->|"HTTPS API"| LLM["云端 LLM 网关<br/>推理与工具调用"]
    CTRL -->|"SSH 本地端口转发<br/>仅传命令与日志文本"| RELAY["国内中转节点（纯 TCP 跳板）<br/>仅本机回环 127.0.0.1:23751<br/>不存镜像、不开放公网 Docker 端口"]
    RELAY -->|"SSH 反向端口转发<br/>心跳保活 + 断线自动重连"| EXEC["远端 x86_64 执行节点（WSL2 Docker）<br/>32GB 宿主机 / 独立数据盘<br/>原生运行 SWE-bench 容器与 pytest"]
```

### 3. 安全与工程设计要点
- **零公网暴露**：执行节点的 Docker API 仅监听本机回环 `127.0.0.1:2375`；中转节点反向端口仅绑定 `127.0.0.1:23751`，不开放任何额外安全组端口。
- **双端鉴权与保活**：全链路仅使用独立 Ed25519 公钥免密认证；中转节点开启 `ClientAliveInterval 15` / `ClientAliveCountMax 3` 防止僵尸会话占用反向端口；开发机通过 macOS `launchd` LaunchAgent 与远端后台保活脚本实现断线 5 秒自动恢复。
- **代理环境兼容**：[run_swebench_eval.py](../scripts/run_swebench_eval.py) 增加本地回环 `NO_PROXY=127.0.0.1,localhost` 保护与 `ssh://` Context 兼容，避免系统代理拦截本地转发端口。

---

## 三、实测性能与并发基准对比

### 1. 隧道传输链路对比
| 隧道路径 | 典型延迟 | 稳定性与备注 |
| :--- | :---: | :--- |
| P2P / 海外中继路径 | `350 ~ 469 ms`（受上游 UDP 3478 封锁与路由影响） | 偶尔抖动、冷启动易超时 |
| 国内云主机 SSH 反向隧道 | **`108 ms`**（完整 Docker HTTP `/_ping` 往返，RTT ~35ms） | 纯 TCP 22 直连，稳定且 0 VPN 流量 |

### 2. `smoke_5` 官方 Gold Patch 评测提速对比

| 运行配置 | 通过率 | 总耗时 | 相对提速 | 单题耗时观察 |
| :--- | :---: | :---: | :---: | :--- |
| 开发机本地（ARM64 Rosetta，`--workers 1`） | 5/5 (100%) | `210.9s` | `1.00x` | 含首次镜像拉取等待，其余单题 23~31s |
| 远端 `x86_64` + 反向隧道（`--workers 1`） | 5/5 (100%) | `188.6s` | `1.12x` | `matplotlib` 79.7s，其余 4 题 24~29s |
| 远端 `x86_64` + 反向隧道（`--workers 4`） | **5/5 (100%)** | **`77.7s`** | **`2.71x`**（较远端单线程 **`2.43x`**） | `matplotlib` 77.6s，其余 4 题被完全并行掩盖，无明显资源争抢 |

- 30/30 个官方 `linux/amd64` Instance 镜像已全部在远端 `x86_64` 节点数据盘拉取就绪。

---

## 四、Week 2 冻结 30 题结果

| 实验 | 通过数 | 报告 |
| :--- | ---: | :--- |
| Gold Patch，禁用 pip 构建隔离 | 26/30（86.7%） | [官方评分](../runs/week2/gold-30-offline-pip/summary.json) |
| 首轮 V0.1，20 步 | 10/30（33.3%） | [官方评分](../runs/fix-audit/run.9xz8O8/baseline-score/summary.json) |
| 首轮 V0.1，按原审计排除 3 道有外网故障证据的题 | 10/27（37.0%） | [原噪声审计](../runs/fix-audit/run.9xz8O8/controls-audit.json) · [子集评分](../runs/fix-audit/run.9xz8O8/baseline-noise-adjusted.json) |

`gold-30-offline-pip` 使用 Docker 默认网络；4 道未通过的 Requests 题日志记录了证书错误或连接超时。消融主指标统一使用全部 30 题，按原噪声审计另报 27 题子集。 [审计口径复核](../fix.md#fix-012)

### 36 步基线与消融配置

| 组 | 批跑选项 |
| :--- | :--- |
| `baseline-36steps` | 基线默认选项 |
| `repomap` | `--with-repomap` |
| `guardrails` | `--with-loop-recovery --with-verification` |
| `compaction` | `--with-compaction` |

各组使用 `data/swebench_verified_30.jsonl`、`deepseek-flash`、`--max-steps 36 --thinking disabled`。原基线和各消融组使用 `--workers 3`，基线仅用 `--resume --workers 1` 补跑 `django__django-13401`。官方评测使用 `--mode predictions --workers 4 --timeout 300 --docker-timeout 30` 与同一份 `--noise-audit`。 [基线与消融验收](../fix.md#fix-013)

Week 3 继续使用同一模型网关，统一比较输入、缓存和输出 Token 总数及缓存命中率。当前网关的实际费率未经核实，本地三项费率为 0，日志中的 `$0.00` 无法反映实际费用，`--max-cost` 也不会触发。批跑用 `--max-steps 36` 控制每题步数。 [度量口径](../fix.md#fix-011)

补跑的 `django__django-13401` 在第 24 步正常结束，导出 3,260 字符补丁并通过官方逐题评分。补跑时手动终止了已断开连接的两个测试进程组。基线有 16/30 题主动结束、28/30 题导出非空补丁、21/30 题覆盖全部金标准文件。原基线保留了另外 29 题在更新测试工具说明之前的轨迹。 [Django 逐题评分](../runs/week2/baseline-36steps-score/instances/django__django-13401.json) · [批跑结果](../runs/week2/baseline-36steps/results.jsonl)

36 步基线官方 Pass@1 为 **17/30（56.7%）**，按原网络噪声审计为 **17/27（63.0%）**。RepoMap 为 **12/30（40.0%）**，Guardrails 为 **16/30（53.3%）**，Compaction 为 **15/30（50.0%）**。Compaction 组缓存命中率为 **95.9%**，但 30 条轨迹均未记录压缩事件。 [消融对比](../runs/week2/ablation-36steps.md) · [逐题归因](../runs/week2/baseline-36steps-attribution.md)

以下命令记录 Week 2 的运行条件。复跑 Guardrails v1 时使用代码快照 `f388d70`，因为当前的 `--with-verification` 已升级为 v2。

```bash
set -a
source .env
set +a
dataset=data/swebench_verified_30.jsonl
noise_audit=runs/fix-audit/run.9xz8O8/controls-audit.json

python scripts/run_agent_batch.py --dataset "$dataset" --max-steps 36 \
  --thinking disabled --workers 1 --resume --output-dir runs/week2/baseline-36steps

score() {
  python scripts/run_swebench_eval.py --dataset "$dataset" --mode predictions \
    --predictions "runs/week2/$1/predictions.jsonl" --workers 4 --timeout 300 \
    --docker-timeout 30 --noise-audit "$noise_audit" --output-dir "runs/week2/$1-score"
}
score baseline-36steps

python scripts/run_agent_batch.py --dataset "$dataset" --max-steps 36 \
  --thinking disabled --workers 3 --with-repomap --output-dir runs/week2/repomap
score repomap
python scripts/run_agent_batch.py --dataset "$dataset" --max-steps 36 \
  --thinking disabled --workers 3 --with-loop-recovery --with-verification \
  --output-dir runs/week2/guardrails
score guardrails
python scripts/run_agent_batch.py --dataset "$dataset" --max-steps 36 \
  --thinking disabled --workers 3 --with-compaction --output-dir runs/week2/compaction
score compaction

python scripts/compare_harness_runs.py --dataset "$dataset" \
  --baseline runs/week2/baseline-36steps runs/week2/baseline-36steps-score/summary.json \
  --variant runs/week2/repomap runs/week2/repomap-score/summary.json \
  --variant runs/week2/guardrails runs/week2/guardrails-score/summary.json \
  --variant runs/week2/compaction runs/week2/compaction-score/summary.json \
  --output runs/week2/ablation-36steps.json
```

### 评测链路更新

- 批跑和官方评测逐题保存结果，支持指定并发和续跑。Docker CLI 通过本地隧道连接远端执行节点。
- Docker 命令的宿主机超时保留沙箱。补丁导出遇到超时会再尝试一次，退出沙箱时才清理容器。已在远端容器用强制 CLI 超时验证补丁仍可导出。 [FIX-015](../fix.md#fix-015)

### Week 3 网络噪声审计

使用同一冻结题集的 30 题 Gold、最新 30 题 Empty，以及五道 Requests 题的隔离 Gold 和 Empty 对照。默认对照有 **26/30** 题符合预期，三组新跑的对照均无评测超时或环境错误。审计从 Django 原始日志补齐了 SWE-bench 未记录的子测试失败。 [审计记录](../runs/week3/day1/controls-audit.json)

去噪子集排除 Requests 的 `1724`、`1766`、`2317`、`2931`。其中 `2931` 在默认网络的 Gold 评分中通过了目标用例，两个 P2P 超时测试遇到私有地址路由差异。隔离网络的 Gold 评分通过。Week 3 各组统一传入 `--noise-audit runs/week3/day1/controls-audit.json`，同时报告原始 30 题及去噪 26 题 Pass@1。 [默认网络逐题评分](../runs/week2/gold-30-offline-pip/instances/psf__requests-2931.json) · [隔离网络逐题评分](../runs/week3/day1/requests-none-gold/instances/psf__requests-2931.json)

用新版审计重新汇总 Week 2 的既有评分，基线为 **16/26（61.5%）**，RepoMap 为 **11/26（42.3%）**，Guardrails 为 **15/26（57.7%）**，Compaction 为 **14/26（53.8%）**。原始 30 题评分及旧 27 题去噪报告保留。 [四组原始评分](../runs/week2/ablation-36steps.md)

### Week 3 Day 2 · Guardrails v2

`run_command` 与 `run_test` 共用验证证据。门禁只接受当前补丁的相关测试通过记录。基线复现可选，提交仍要求业务源码改动，并提示如何只清理命中的官方测试改动或新增临时文件。后 5 步根据实际工作树判断是否提示立即落盘最小修复。

使用相同 5 题、`deepseek-flash`、36 步上限和 `--thinking disabled`，对照 Week 2 Guardrails v1 的同题子集。提交尝试包含显式 `finish` 和由最终文字回复触发的检查。

| 指标 | Guardrails v1 | Guardrails v2 |
| --- | ---: | ---: |
| 官方 Pass@1 | 3/5 | 2/5 |
| 完成提交 | 1/5 | 3/5 |
| 提交拒绝 | 6/7（85.7%） | 5/8（62.5%） |
| 因缺少基线失败被拒 | 3 | 0 |
| 平均步数 | 31.6 | 28.2 |
| 空补丁 | 0 | 0 |

v2 的官方通过数少了一题。Matplotlib 从通过变为未通过，pytest 通过门禁后仍未通过官方评分。30 题效果及失败归因留待 Day 4 验证。 [v2 批跑结果](../runs/week3/guardrails-v2-smoke/results.jsonl) · [v2 官方评分](../runs/week3/guardrails-v2-smoke-score/summary.json) · [v1 官方评分](../runs/week2/guardrails-score/summary.json)

后续复核发现，上述 Guardrails v1 和 v2 冒烟曾使用评测补丁的测试文件路径作为提示。新版批跑入口仅投影问题描述、仓库和沙箱身份字段。门禁按工作树识别既有测试和新增临时文件，测试通过记录只绑定业务源码差异。历史护栏成绩保留为诊断记录，零泄露口径正在重新评测。 [FIX-017](../fix.md#fix-017) · [FIX-018](../fix.md#fix-018)

### FIX-019 压缩阈值校准

回放 Week 2 Compaction 组的 774 轮历史消息。未压缩时，单轮估算中位数约 9.8K，峰值约 24.0K。默认阈值调整到 18K，回放中有 12/30 条轨迹触发压缩，其中 11 条不少于 30 步。估算输入总量从 7.97M 降到 6.40M，减少约 20%。 [校准数据](../runs/week3/fix-019-calibration.json)

实测 30 题零泄露护栏与 18K 压缩结果如下：
- `guardrails-worktree-30`（零泄露工作树门禁）：**15/30（50.0%）**，去噪 26 题 **14/26（53.8%）**，空补丁 4，循环 3。
- `compaction-18k-30`（18K 阈值触发 12 次压缩）：**10/30（33.3%）**，去噪 26 题 **10/26（38.5%）**，缓存命中率 94.6%，但规则摘要清除了已读代码导致失忆与循环（5 题 `loop_detected`、6 题空补丁）。 [对比报告](../runs/week3/fix-017-019-comparison.json)

### Week 3 通过率突破 · 根因级 Harness 优化（`boost-30`）

针对前 6 轮 30 题全量实验通过率卡在 56.7%（且各单一外挂特性均掉分）的根因排查，定位并一次性落地 6 项底层修复（零评测泄露，仍使用同一模型 `deepseek-flash`）：
1. **消除上下文失忆**：`keep_recent_observations` `5 → 16`、`mask_threshold_chars` `600 → 3000`，且永不遮蔽 `edit_file` / `git_status_diff`（此前 `django-13112` 因失忆重复 `view_file` 49 次、精确重复 23 次）。
2. **扩大代码阅读窗口**：`MAX_VIEW_LINES` `150 → 300`（默认 250 行）、`MAX_SEARCH_MATCHES` `30 → 40`，并无条件开启 `edit_file` 最近似行号反馈。
3. **升级系统工程纪律提示词**：强调修根因不修表面、并行批读、用独立脚本/既有测试验证而不误改仓库测试文件。
4. **启用深度思考安全回放与容错**：支持 `--thinking enabled`（强制 `max_tokens ≥ 16384`，保留 `reasoning_content` 并剥离非标网关字段）；修复 `finish_reason="length"` 无工具调用被误判为 `finished` 的 Bug；新增畸形 tool-call JSON 容错。
5. **默认开启 `pipefail` + 软循环恢复**：配合 40 步上限（`--max-steps 40 --thinking enabled --pipefail --with-loop-recovery`）。

| 指标 | Week 2 Baseline (36步) | **Week 3 Boost (`boost-30`)** | 变化 |
| :--- | :---: | :---: | :---: |
| **30 题全量 Pass@1** | 17/30 (56.7%) | **21/30 (70.0%)** | **+13.3%**（+7 / -3） |
| **26 题去噪 Pass@1** | 16/26 (61.5%) | **20/26 (76.9%)** | **+15.4%** |
| 非空补丁 | 28/30 | **30/30 (100%)** | 空补丁归零 |
| `loop_detected` | 1 | **0** | 循环熔断归零 |
| 金标准文件定位 | 26/30 (86.7%) | **29/30 (96.7%)** | +3 题 |
| Prompt Cache 命中率 | 66.8% | **84.0%** | **+17.2%** |
| 总 Prompt Tokens | 5.61M | 22.46M（未命中 3.59M） | 换取大幅提分 |

- **分仓库通过率**：`scikit-learn` **5/5 (100%)**、`pytest` **4/5 (80%)**、`sympy` **4/5 (80%)**、`django` **3/5 (60%)**、`matplotlib` **3/5 (60%)**、`psf/requests` **2/5**（可解 2 题全过）。
- **攻克 4 道此前 6 轮全败（0/6）难题**：`django__django-13112`、`django__django-13794`、`psf__requests-6028`、`sympy__sympy-13551`，另新增通过 `pytest-7205`、`pytest-7324`、`scikit-learn-14087`。
- **真实人民币成本核算**（网关费率：未缓存输入 ¥2.0 / 1M、缓存输入 ¥0.2 / 1M、输出 ¥2.0 / 1M）：

| 实验组 | Pass@1（30题） | 总输入 / 缓存（命中率） | 输出 Token | 30 题总成本 | 单题成本 | 每通过 1 题成本 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| Week 2 Baseline (36 步) | 17/30 (56.7%) | 5.61M / 3.75M (66.8%) | 131.6K | **¥4.74** | ¥0.158 | ¥0.279 |
| Week 2 Compaction 60K | 15/30 (50.0%) | 8.66M / 8.31M (95.9%) | 134.8K | **¥2.63** | ¥0.088 | ¥0.176 |
| Week 3 Guardrails v2 零泄露 | 15/30 (50.0%) | 5.95M / 4.27M (71.8%) | 137.3K | **¥4.48** | ¥0.149 | ¥0.299 |
| Week 3 Compaction 18K | 10/30 (33.3%) | 7.45M / 7.05M (94.6%) | 141.4K | **¥2.49** | ¥0.083 | ¥0.249 |
| **Week 3 Boost (40 步)** | **21/30 (70.0%)** | **22.46M / 18.86M (84.0%)** | **737.7K** | **¥12.43** | **¥0.414** | **¥0.592** |

  - 成本拆解显示：`boost-30` 中 18.86M 缓存输入仅占 **¥3.77**（单价为未缓存的 1/10），主要开销在 3.59M 未缓存输入（¥7.18）与 737.7K 输出（¥1.48）；若进一步稳定历史前缀将缓存命中率从 84% 提至 95%，总成本有望从 ¥12.43 降至 ~¥6.5。
- 证据：[30 题官方评分](../runs/week3/boost-30-score/summary.json) · [基线对比报告](../runs/week3/boost-30-comparison.json) · [6 题难题先导验证（3/6）](../runs/week3/boost-hard6-score/summary.json)

### Week 3 Day 3 · 单因子拆因消融与全前缀高缓存突破（22/30，去噪 80.8%）

为精确分离「Harness 工程改动」与「Thinking 深度推理」的独立贡献，并验证零滑动改写前缀对 Prompt Caching 的收益，在同一锁定 30 题集、同一模型 `deepseek-flash` 与统一 CNY 费率（未缓存 ¥2.0 / 缓存 ¥0.2 / 输出 ¥2.0 每百万 Token）下完成四组对照评测：

| 实验组 | 30 题 Pass@1 | 26 题去噪 Pass@1 | 输入 / 缓存 / 输出 Token | 缓存命中率 | 30 题总成本 | 单题 / 每通过 1 题 | 平均步数 | 空补丁 / 循环 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `baseline-36steps`（36 步, thinking=off） | 17/30 (56.7%) | 16/26 (61.5%) | 5.61M / 3.75M / 131.6K | 66.79% | ¥4.74 | ¥0.158 / ¥0.279 | 28.3 | 2 / 1 |
| `ablation-harness-nothink`（40 步, 新 Harness, thinking=off） | 13/30 (43.3%) | 12/26 (46.2%) | 14.70M / 11.86M / 173.0K | 80.69% | ¥8.40 | ¥0.280 / ¥0.646 | 33.4 | 4 / 4 |
| `boost-30`（40 步, 新 Harness + mask16, thinking=on） | 21/30 (70.0%) | 20/26 (76.9%) | 22.46M / 18.86M / 737.7K | 84.00% | ¥12.43 | ¥0.414 / ¥0.592 | 30.6 | 0 / 0 |
| **`ablation-fullprefix`（40 步, 零遮蔽, thinking=on）** | **22/30 (73.3%)** | **21/26 (80.8%)** | **27.25M / 26.61M / 714.7K** | **97.68%** | **¥8.02** | **¥0.267 / ¥0.364** | **29.9** | **0 / 0** |

核心实证结论（完整复盘与新增待修项 `FIX-020`~`022` 见 [Week 3 修复台账](week3-fix.md)）：
1. **全前缀不可变（`HARNESS_KEEP_RECENT_OBSERVATIONS=0`）实现质量、缓存、成本三赢**：未缓存输入从 `3.59M` 降至 `0.63M`，缓存命中率跃升至 **97.68%**，30 题总成本从 `¥12.43` 降至 **¥8.02（-35.5%，每通过 1 题 ¥0.364）**，同时官方 Pass@1 创下 **22/30（73.3%）**、去噪 **21/26（80.8%）** 新高，且 0 空补丁、0 循环、0 上下文超限、5 道干净未过题全部 0 回归。
2. **拆因证实「推理深度 × Harness 复杂度」强交互**：在关闭 Thinking 时，新 Harness 放大上下文 2.6× 反而引发 4 例 E5 回归（`13/30`，¥8.40）；同 Harness 下开启 Thinking 贡献 **`+8 / -0`（零退化）** 的纯增量，且配齐全前缀缓存后总成本（¥8.02）反低于关 Thinking 组（¥8.40）。
3. **验证 Best-of-K 上限**：仅 `boost-30 ∪ ablation-fullprefix` 双采样 Oracle 并集即达 **23/30（76.7%）**、去噪 **22/26（84.6%）**；双轮均未攻克的干净难题收敛至 4 题（`django-13212`、`matplotlib-26466`、`pytest-10356`、`sympy-14248`），为 Day 4~6 按需 `get_repo_map`、只读 Explorer 与 Best-of-3 Verifier 提供清晰靶点。

### Week 3 Day 4 ~ Day 6 · 模块重构、Explorer、双门禁 Verifier 与执行面提速（截至 2026-11-30）

1. **Day 4（已完成，`FIX-007`、`FIX-008`、`FIX-023`~`025`）**：
   - 按需 `get_repo_map` 工具 30 题实测 **22/30（去噪 21/26 = 80.8%）**，0 负收益并首次攻克 `pytest-dev__pytest-10356`；
   - LLM 语义压缩新增 6 轮冷却、旧段 25% 净缩减门禁与 65K 默认安全阀，叠加空文本 `stop` 纠偏，4 题定向复验恢复 `scikit-learn-25102`（压缩 `19→2` 次、缓存 `34.1%→84.8%`）与 `django-13794`。
2. **Day 5（已完成，`FIX-026`、`FIX-028`~`030`）**：
   - 落地只读 Explorer Subagent（`preflight`/`tool` 双模式、路径穿越防护、报告校验错误回传、report-only 关闭深度思考、6000 字符上限）；
   - `preflight-v3-hard6` 实测 `6/6` 启动、翻盘 `pytest-10356`、`sympy-14248` 回归清零；修完 `FIX-030` 后 6 题报告率 `6/6`，并跑完全量 30 题新版 `preflight` 候选池。
3. **Day 6（已完成，`FIX-031`~`036`）**：
   - 落地零泄露双门禁 Verifier（既有测试零回归 + 基线失败 → 候选通过独立复现）、**4 级分层排序非空兜底**、**零泄露 LLM Diff Reviewer 同 Tier 决胜器（`--llm-reviewer`）** 与 `--early-exit` 早停；
   - **6 并发错峰 30 题全量官方冷评验收突破**：`archived-llm-review` 达 **`23/30（76.7%）` / 去噪 `22/26（84.6%）`**（`+1/-0`，`318.5s`），`preflight-all-llm-review` 达 **`24/30（80.0%）` / 去噪 `23/26（88.5%）`**（`+2/-0`，同时翻盘 `pytest-10356` 与 `pytest-7324`，**100% 打满三池干净 Oracle 上限**，0 空补丁、0 基础设施失败，候选分布 `{1: 17, 2: 5, 3: 8}`）；
   - 同步完成执行面大幅提速：Windows WSL2 扩容至 **24 线程 / 19.53 GiB** + 6 并发按仓库错峰排程（30 题冷评 **`319.6s`**，较未错峰 `-44.8%`，`matplotlib` 单题 `-60.9%`，0 OOM / 0 重试）、Docker SDK 长连接 + 同轮只读并发（5 文件读取 `5.08s → 0.72s`）；仓库全量测试达 **95 passed（+2 subtests）**。
4. **Day 7 封板与跨模型首轮泛化验证（`glm-5.3-flash`）**：
   - 全功能 CLI（`coding-harness solve/repomap` + 本地 Best-of-K 工作树保护）、Docker 启动指数退避自愈、GitHub Actions CI（`.github/workflows/ci.yml`）与 [docs/devlog-week2-3.md](devlog-week2-3.md) 全部落地并双端同步；
   - 同套全前缀 40 步 Harness 在异构模型 **`glm-5.3-flash`** 上 30 题零调参实测取得 **`20/30（66.7%）` / 去噪 `19/26（73.1%）`**、缓存 **`95.47%`**、总成本 **¥9.81**、**0 空补丁、0 循环、0 干净 P2P 回归**（`scikit-learn` 5/5、`matplotlib` 4/5、`sympy` 4/5、`pytest` 4/5、`django` 2/5、`psf` 1/5），验证了 Harness 跨模型强泛化力，同时确认 `deepseek-flash` 仍为 `flash` 档最优主力，最后 3 道硬骨头需留待 Week 4 重型推理模型（`qwen3.8-reasoner` / `smart/reasoning`）攻坚。 [GLM 对比报告](../runs/week3/glm-5.3-flash-comparison/comparison.json)

---

## 五、Week 4 · 50 题零噪声基准、消融与异构模型收官（截至 2026-12-04）

1. **50 题零外网噪声 Verified 集锁定**：[data/swebench_verified_50.jsonl](../data/swebench_verified_50.jsonl)（SHA-256 `881e44a5...`）保留 Week 3 全部 26 道干净题 + 跨 8 仓库新增 24 题，离线 `--network none` 校验达成 **Gold `50/50（100%）`、Empty `0/50（0%）`、0 超时、0 外网噪声**。
2. **50 题 V0.1 → V0.4 单路演进对照（同模型 `deepseek-flash`，统一 CNY 费率 `2.0 / 0.2 / 2.0`）**：

| 实验组 | 50 题 Pass@1 | 旧 26 题 | 新 24 题 | 空补丁 | `finished / max_steps / loop` | 缓存命中率 | 50 题总成本 | 每通过 1 题 | 评分耗时 / 重试 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| V0.1（`d68fb01`, `mask5/600`, 36 步, 关思考） | 24/50 (48.0%) | 10/26 (38.5%) | 14/24 (58.3%) | 10 | 13 / 31 / 6 | 60.46% | ¥12.77 | ¥0.532 | 322.8s / 2 次重试 |
| V0.2-run1（`v02-core`, 0 遮蔽, 40 步, 关思考） | 25/50 (50.0%) | 12/26 (46.2%) | 13/24 (54.2%) | 16 | 15 / 23 / 12 | 96.37% | ¥8.39 | ¥0.336 | 243.0s / 0 重试 |
| V0.2-run2（`v02-rerun`, 同指纹复跑） | 25/50 (50.0%) | 12/26 (46.2%) | 13/24 (54.2%) | 8 | 15 / 26 / 9 | 96.77% | ¥8.90 | ¥0.356 | 516.0s / 0 重试 |
| V0.3（`v03-reasoning`, 开思考 + RepoMap + 65K 压缩） | 41/50 (82.0%) | 20/26 (76.9%) | 21/24 (87.5%) | 1 | 36 / 14 / 0 | 95.76% | ¥14.56 | ¥0.355 | 367.4s / 0 重试 |
| **V0.4（`v04-preflight`, + Preflight Explorer）** | **44/50 (88.0%)** | **22/26 (84.6%)** | **22/24 (91.7%)** | **0** | **43 / 7 / 0** | **95.26%** | **¥16.06** | **¥0.365** | **583.2s / 0 重试** |

- **核心实证结论**（完整归因与剩余 6 题收口见 [docs/week4-fix.md](week4-fix.md)）：
  - **V0.2 缓存与成本收益**：全前缀 0 遮蔽使缓存命中率从 `60.5%` 跃升至 **`96.4%–96.8%`**，总成本降 **30%–34%**；但关思考下仍有 `75.1%` 盲调步数与 `9–12` 例零编辑 `loop_detected`，两轮精确停在 `25/50 (50.0%)`；
  - **V0.3 断层跃升与 `FIX-033` 闭环**：开启 `--thinking enabled` + 按需 `get_repo_map`（2/2 PASS）+ 65K 语义压缩后，较 V0.1 **`+17/-0`** 达 `41/50 (82.0%)`，`loop_detected` 清零、49 份非空补丁 0 P2P 回归，旧 26 题同题集 `run_command` 累计耗时降至 **`1,799.4s`（-43.9%）**；
  - **V0.4 Preflight Explorer 单路再创新高 `44/50 (88.0%)`**：50/50 全部产出合法只读定位报告（仅耗 ¥1.31 / ¥0.026 题），主 Agent `search_code` 腰斩 `-51.2%`、`finished` 升至 `43/50`、空补丁与死循环双双归零；较 V0.3 **`+3/-0`**（翻盘 `django-13401`、`sklearn-25102`、`sympy-15875`，较 V0.1 **`+20/-0`**），4 仓库 100% 满贯（`sklearn` 8/8、`astropy` 3/3、`xarray` 3/3、`requests` 1/1），另 4 仓均达 `87.5%`，总费用仅增 ¥1.50（边际 ¥0.50/题）。

### Day 5 · V0.5 零泄露双轨验收

`FIX-044` 切断复现制备的 Gold 过滤，以公开 issue 和干净基线制备 35 条复现，50 题全部纳入官方评分。原顺序 `fixed` 与 `early` 同为 `43/50（86.0%）`，通过集合一致。`FIX-046` 将 V0.4 Preflight 置首后，`fixed` 仍为 `43/50`，`early` 达 **`44/50（88.0%）`**，额外通过 `sympy-15875`。早停精确率 `23/25（92.0%）`，总采样 `150 → 100`，后两路省 `50.0%`，估算采样费省 `¥11.34`。早停验证耗时 `26m02s`，全量为 `25m33s`。[原顺序回放](../runs/week4/day5/zero-leakage/result.json) · [Preflight 首路回放](../runs/week4/day5/zero-leakage-preflight-first/result.json)

[完整消融与 E1～E6](week4-fix.md#fix-048)

### Day 6 · 同 Harness 三档模型与异构 Oracle

三档主比较固定 V0.3 全前缀 Harness。每百万未缓存输入、缓存输入、输出 Token 的统一费率为 `¥2 / ¥0.2 / ¥2`。[Day 6 报告](../runs/week4/day6/report.md) · [结构化报告](../runs/week4/day6/report.json)

| 模型 / 配置 | Pass@1 | 旧 26 题 | 新 24 题 | 空补丁 | finished / max_steps / loop | 均步 | 缓存 | 费用 | 每通过一题 | P2P 失败项 |
| :--- | ---: | ---: | ---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: |
| `deepseek-flash` V0.3（复用基线） | 41/50 (82.0%) | 20/26 (76.9%) | 21/24 (87.5%) | 1 | 36 / 14 / 0 | 30.20 | 95.8% | ¥14.56 | ¥0.355 | 0 |
| `glm-5.3-flash` V0.3 | 38/50 (76.0%) | 20/26 (76.9%) | 18/24 (75.0%) | 0 | 42 / 8 / 0 | 29.66 | 93.2% | ¥17.57 | ¥0.462 | 0 |
| `qwen3.8-reasoner` V0.3（正式重跑） | 35/50 (70.0%) | 17/26 (65.4%) | 18/24 (75.0%) | 9 | 39 / 3 / 8 | 25.90 | 45.0% | ¥47.99 | ¥1.371 | 0 |
| `deepseek-flash` V0.4 Preflight（对照） | 44/50 (88.0%) | 22/26 (84.6%) | 22/24 (91.7%) | 0 | 43 / 7 / 0 | 29.34 | 95.3% | ¥16.06 | ¥0.365 | 1 |

V0.4 对照的 1 项 P2P 失败来自未通过的 `sphinx-doc__sphinx-8056`。三条 V0.3 支路均为 0 P2P 回归。[V0.4 官方评分](../runs/week4/day3/v04-preflight-20261202-090116/score/summary.json)

`hard5-qwen3.8-reasoner` 先导得 `0/5`。其中 `sympy__sympy-14248` 首次实现 F2P `2/2`，距通过仅差 1 项 P2P，并暴露了 [FIX-050](week4-fix.md#fix-050) 的回放问题。按 Day 6 决策跳过 `smart/reasoning`，未调用。[先导评分](../runs/week4/day6/hard5-qwen3.8-reasoner/score/summary.json)

修复 [FIX-051](week4-fix.md#fix-051) 后，Qwen 正式重跑墙钟 `7134.58s`（约 `1h 59m`），较 `previous-m2zd8cy9` 的 `31/50（62.0%）` 升至 `35/50（70.0%）`，通过集合 `+9/-5`，净增 4 题。Qwen 首次正式通过 [FIX-022](week4-fix.md#fix-022) 的 `sympy__sympy-14248`，同时通过 `pytest-dev__pytest-7324` 和 `sphinx-doc__sphinx-8056`。GLM 相对 DeepSeek 额外通过 `sphinx-8056`，与 Qwen 各自把 Sphinx 提升至 `2/3（66.7%）`。[修复前评分](../runs/week4/day6/v03-qwen3.8-reasoner-50/previous-m2zd8cy9/score/summary.json) · [正式 Qwen 评分](../runs/week4/day6/v03-qwen3.8-reasoner-50/score/summary.json) · [正式 GLM 评分](../runs/week4/day6/v03-glm-5.3-flash-50/score/summary.json)

| 并集口径 | 覆盖 |
| :--- | ---: |
| 同 Harness · DeepSeek V0.3 ∪ GLM V0.3 ∪ Qwen V0.3 | **46/50 (92.0%)** |
| 换入 Preflight · DeepSeek V0.4 ∪ GLM V0.3 ∪ Qwen V0.3 | **47/50 (94.0%)** |
| 历史累计 · 纳入上周与本周运行，含 V0.2 Core | **48/50 (96.0%)** |

在 `47/50` 三支路并集里，Qwen 独有 `sympy__sympy-14248` 和 `pytest-dev__pytest-7324`，GLM 与 Qwen 共同补上 `sphinx-doc__sphinx-8056`。V0.2 Core 曾通过 `django__django-13212`，将历史覆盖推至 `48/50`。历史仅余 `matplotlib__matplotlib-26466` 与 `sphinx-doc__sphinx-9229`，加上 `django-13212` 的稳定解共 3 题，留待更强推理模型。Oracle 按已通过题目取并集，线上采样成本仍待实测。[V0.2 Core 评分](../runs/week4/day3/v02-core-score/summary.json)

### Day 6 · 异构三池纯零泄露回放

候选池顺序为 `DeepSeek V0.4 Preflight → GLM-5.3-Flash V0.3 → Qwen3.8-Reasoner V0.3`，Oracle **47/50（94.0%）**。下表为 `FIX-054` 落地前的正式存档回放，费用按实际取用的存档样本核算。

| 轨道 | 官方 Pass@1 | 相对 `DS-V0.4` | 采样 | 采样费 | 选池 DS / GLM / Qwen | 新增 P2P 回归 | Reviewer fallback |
| :--- | ---: | :---: | ---: | ---: | :---: | ---: | ---: |
| `early` | **44/50（88.0%）** | `+0/-0` | 101/150 | ¥50.53 | 39 / 7 / 4 | 0 | 7/25（28.0%） |
| `fixed` | **42/50（84.0%）** | `+1/-3` | 150/150 | ¥81.61 | 27 / 16 / 7 | 0 | 9/46（19.6%） |

两轨相对 `DS-V0.4` 均新增 0 项 P2P 回归。`early` 沿用 `sphinx-doc__sphinx-8056` 的 DS 候选，保留基线已有的 1 项 P2P 失败。`fixed` 的官方 P2P 失败总数为 0。

- `early` 保持 `DS-V0.4` 的通过集合，采样费较 `fixed` 省 **38.1%**。早停 25 题，精准度 **92.0%（23/25）**。[官方评分](../runs/week4/day6/heterogeneous-best-of-3/early/score/summary.json) · [选择记录](../runs/week4/day6/heterogeneous-best-of-3/early/selection/decisions.json) · [采样记录](../runs/week4/day6/heterogeneous-best-of-3/early/selection/sampling.json)
- `fixed` 翻盘 `sphinx-doc__sphinx-8056`，回退 `pydata__xarray-2905`、`scikit-learn__scikit-learn-12973`、`sympy__sympy-15875`。46 次 Reviewer 调用中，11 题的待评候选在官方评分中有通过也有未通过，最终选中通过候选 **6/11（54.5%，含 fallback）**。[官方评分](../runs/week4/day6/heterogeneous-best-of-3/fixed/score/summary.json) · [选择记录](../runs/week4/day6/heterogeneous-best-of-3/fixed/selection/decisions.json) · [采样记录](../runs/week4/day6/heterogeneous-best-of-3/fixed/selection/sampling.json)

### Day 7 · 工程加固与下周衔接

- [FIX-042](week4-fix.md#fix-042) 完成 Python 批跑编排和 19 项离线单测，支持 SHA-256 校验、`fcntl.flock` 互斥、`--resume`、`--force` 归档和全量脱敏。
- [FIX-050](week4-fix.md#fix-050) 清洗畸形回放参数，合法 JSON 逐字节保留，并限制脱敏的 HTTP 4xx 摘要为 400 字符，防止 Qwen/LiteLLM 回放触发 HTTP 400。
- [FIX-051](week4-fix.md#fix-051) 定位并恢复 USTC 网关吞掉的 `edit_file` 参数尾括号。修复前归档评分轨迹的错误率为 `228/249（91.6%）`，重跑目录全部保留轨迹为 `2/77（2.6%）`，正式评分从 `31/50` 升至 `35/50`。
- [FIX-052](week4-fix.md#fix-052) 落地多 Key 任务级强亲和、独立限流桶、硬熔断后永久重绑和全 Key 脱敏。工程验收记录中，正常强亲和路径的跨 Key 缓存丢失为 `0%`，8 并发提速 `2.2×`。
- [FIX-053](week4-fix.md#fix-053) 连续 3 次无工具 `finish_reason="length"` 截断后熔断并保留工作区 diff，终止 Qwen 的 16K 思考过载循环。
- [FIX-054](week4-fix.md#fix-054) 依次比较 Tier、是否有回归、回归数、复现通过数和 `clean` 候选净消除的基线既有失败数。第 5 项优先选净消除数更多的候选，五项打平才调用 Reviewer。Reviewer 要求裸 JSON，兼容围栏、附带说明和字符串数字。基线有失败时，候选摘要仅展示已有测试失败数的 `before -> after`。Fallback 按修改路径共识度和候选编号保留主先验。

全仓测试从 Week 3 封板的 **95 passed** 增至 **153 passed**。Week 5 承接异步沙箱池、资源预算与清理、隧道健康恢复、轨迹回放和消融看板，同时追踪真实线上早停成本（`FIX-035`）、验证性能（`FIX-045`）、执行面限时（`FIX-041`）及剩余硬题与补测（`FIX-022`、`FIX-043`、`FIX-049`）。[Week 5 计划](week5-plan.md)

## 六、Week 5 · 异步并发沙箱池与零构建交互式看板

- **执行面**。生成批跑接入 `SyncSandboxPool`，统一内存、CPU 和单仓并发配额。共享探针接管隧道熔断与自愈，托管标签约束 GC 范围，优雅停机保留可续跑记录。远端 `win-docker` 实测 6 任务并发峰值 3、单仓峰值 1，精准回收 2 个受管容器，首次 `SIGINT` 收尾后 0 受管容器残留。
- **看板**。原生 DOM 与 SVG 提供消融总览、逐题 Diff 和 ReAct/Explorer 回放。只读服务按需加载详情，离线静态包支持按跨组判定差异选题。真实数据验收覆盖 4 类样本，五组静态包共导出 120 份逐题明细、72 条轨迹。
- **回归与衔接**。Ruff 全绿，`pytest -q` 为 **253 passed, 36 subtests passed**。Week 6 复用原生 `asyncio` `SandboxPool` 承接 GitHub Webhook CI 自愈队列。Week 8 留存高清截图。[Week 5 开发日志](devlog-week5.md) · [Week 5 计划](week5-plan.md)

## 七、Week 6 · GitHub Webhook / Actions CI 自愈自动提 Draft PR 端到端闭环

- **自愈链路**。Actions 日志结构化后由异步 Webhook Worker 交给 `SandboxPool`，在断网容器中复现、修复，过补丁护栏后再用干净容器跑复现与回归。CLI 默认 dry-run，显式启用发布且验证通过才创建 Draft PR。
- **远端与实战**。`win-docker` 通过 `docker cp` 注入独立工作区，配合 `deepseek-flash` 完成 **3/3 dry-run（¥0.0425）**。真实 Demo 经 ECS 反向隧道接收 GitHub 失败事件，三个 Draft PR 对应的 CI 均转绿。真实闭环合计 **¥0.0579**，服务处理 **3** 个任务，沙箱租约 **6 次取得、6 次释放、0 次释放错误**，远端受管容器 **0** 残留。 [公开 Demo PR](https://github.com/Ditbr/ci-autofix-demo/pulls) · [完整实证](devlog-week6.md)
- **加固与衔接**。修复缓存混入 Docker Diff（`FIX-055`）与失败报告缺失（`FIX-056`）。Ruff 全绿，全仓 **437 passed, 36 subtests passed**，零新增必选依赖。Week 7 承接红队安全压测、10K+ 文件大仓库性能压测与严格类型检查、覆盖率封板。 [Week 6 计划](week6-plan.md) · [Demo 演练准备](week6-demo-setup.md)
