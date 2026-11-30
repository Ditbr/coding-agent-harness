# Coding Agent Harness 开发日志（Week 2 ~ Week 3 阶段复盘）

> 日期：2026-11-26 ~ 2026-11-30
> 关联文档：[总执行计划](../plan.md) · [Week 1 日志](devlog-week1.md) · [Week 3 计划](week3-plan.md) · [Week 3 修复台账](week3-fix.md) · [项目进展](progress.md) · [全局问题台账](../fix.md)

---

## 一、核心成果总览（同一锁定 30 题集 · 同模型 `deepseek-flash` · 严格零泄露）

在连续两周的架构重构、单因子消融与执行面加速下，同一轻量模型 `deepseek-flash` 在冻结 30 题 SWE-bench Verified 基准上的官方通过率实现 **2.4× 跃升**，同时单位成本与评测墙钟大幅下降：

| 里程碑 | 30 题 Pass@1 | 26 题去噪 Pass@1 | Prompt Cache | 30 题总成本 (CNY) | 空补丁 / 循环 | 关键架构变化 |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| Week 2 V0.1（20 步） | 10/30 (33.3%) | — | — | — | — | 初始基线，步数硬编码封顶 20 步 |
| Week 2 V0.1（36 步） | 17/30 (56.7%) | 16/26 (61.5%) | 66.8% | ¥4.74 | 2 / 1 | 解除步数硬编码、Docker 断连重试与离线 `pip` 修复 |
| Week 2 首轮消融（RepoMap / Guardrails / Compaction） | 12 / 16 / 15 | 11 / 15 / 14 | 70.6%~95.9% | ¥2.63~¥5.92 | 0~5 / 0~6 | 暴露静态前置噪声、18K 正则压缩失忆、测试路径泄露 |
| Week 3 Day 2 Boost (`boost-30`) | 21/30 (70.0%) | 20/26 (76.9%) | 84.0% | ¥12.43 | 0 / 0 | 零泄露工作树门禁 + 300 行阅读窗 + `thinking=enabled` + 截断恢复 |
| Week 3 Day 3 拆因组（关 Thinking） | 13/30 (43.3%) | 12/26 (46.2%) | 80.7% | ¥8.40 | 4 / 4 | 实证「推理深度 × 重 Harness」强交互（开 Thinking 净增 `+8/-0`） |
| **Week 3 Day 3 全前缀高缓存 (`ablation-fullprefix`)** | **22/30 (73.3%)** | **21/26 (80.8%)** | **97.68%** | **¥8.02** | **0 / 0** | 禁用滑动 Observation Masking，实现质量/缓存/成本三赢 |
| Week 3 Day 4 按需 `get_repo_map` | 22/30 (73.3%) | 21/26 (80.8%) | 96%+ | ~¥8.5 | 0 / 0 | 消除静态地图负收益，首次攻克 `pytest-10356` |
| **Week 3 Day 6 Best-of-3（归档三池 + LLM 决胜）** | **23/30 (76.7%)** | **22/26 (84.6%)** | — | — | **0 / 0** | 零泄露双门禁 4 级分层 + LLM Diff Reviewer（`+1/-0`） |
| **Week 3 Day 6 Best-of-3（Preflight 三池 + LLM 决胜）** | **`24/30 (80.0%)`** | **`23/26 (88.5%)`** | — | — | **0 / 0** | **100% 打满三池干净 Oracle（`+2/-0`，0 退化、0 基础设施失败）** |
| Week 3 跨模型泛化验证（`glm-5.3-flash` 全前缀单路） | 20/30 (66.7%) | 19/26 (73.1%) | 95.47% | ¥9.81 | 0 / 0 | 零调参跨模型泛化通过（`sklearn` 5/5、`pytest` 4/5），证实 `deepseek-flash` 为 `flash` 档主力 |

> 统一计费口径：未缓存输入 ¥2.0 / 1M、缓存输入 ¥0.2 / 1M、输出 ¥2.0 / 1M；新版去噪口径排除 4 道 `psf__requests` 外网噪声题（`1724 / 1766 / 2317 / 2931`），见 [controls-audit.json](../runs/week3/day1/controls-audit.json)。

---

## 二、五大核心工程发现与踩坑沉淀

### 1. 上下文工程：在 10× 缓存价差下，滑动 Observation Masking 是“双输反模式”
- **反面实证**：Week 2 与 Day 2 的 18K 正则压缩（`10/30`）与 `keep_recent_observations=5/16` 滑动遮蔽，同时导致**历史代码失忆**（`django-13112` 重复 `view_file` 49 次）与**每轮改写前缀击穿 KV Cache**（缓存停在 84%，未缓存输入高达 `3.59M`）。
- **正解**：将 `HARNESS_KEEP_RECENT_OBSERVATIONS=0` 设为默认不可变全前缀（append-only），缓存命中率从 `84.0%` 飙升至 **`97.68%`**（未缓存输入降至 `0.63M`），30 题费用反降 **35.5%（¥12.43 → ¥8.02）**，Pass@1 升至 `22/30`。
- **安全阀**：仅在超过 `65,000` Token 时才触发可选 LLM 语义压缩，并强制附加 **6 轮冷却 + 旧段 25% 净缩减门禁 + 保留最近 6 轮原文**（`FIX-023`），彻底根治连环误压缩抖动。

### 2. 评测诚信红线：零评测泄露的端到端隔离
- 审计发现早期 `--with-verification` 误将 `instance.test_modules`（来自官方 `test_patch`）透传进提示词（`FIX-017`）。
- 彻底重构推理数据流为独立 `AgentTask` 投影（仅暴露 `instance_id`、`repo`、`base_commit`、`problem_statement`、`docker_image`），端到端回归测试断言工具 schema、LLM 消息与轨迹均不出现任何评测元数据；后续所有组件（`get_repo_map`、Explorer、双门禁 Verifier、LLM Diff Reviewer、Regression Repair）全部严格遵守零泄露红线。

### 3. 单因子拆因：模型推理深度 × Harness 复杂度存在强交互
- 在完全相同的新 Harness（300 行阅读窗 + 全面验证提示词 + 40 步）下，关闭 `Thinking` 仅得 **`13/30`（4 例 E5 回归、4 例空补丁/死循环）**，反而低于旧 36 步基线（`17/30`）；开启 `Thinking` 后立得 **`+8 / -0`（零退化）** 的压倒性增量，一次性清零 E1/E5/E6。
- 工程启示：**轻量快思考模型消化不了重上下文与高纪律指令**；Harness 复杂度必须与模型推理深度协同设计，并同步做好 `finish_reason="length"` 截断续推、`content=""` 空停纠偏与畸形 JSON 容错。

### 4. 单写多读与 Best-of-K 验证器：从“弃权误杀（10/30）”到“打满 Oracle（24/30）”
- **只读 Explorer Subagent**：按需 `tool` 模式触发率 `0/30`（被主 Agent 自身阅读能力架空）；升级 `preflight` 模式后 100% 触发且成本仅 ¥0.02/题（修掉 `FIX-030` 报告超限盲目重试后达 6/6 报告率），虽单路未超基线，但作为 **Best-of-3 差异化支路** 直接翻盘了 `pytest-10356` 与 `pytest-7324`。
- **双门禁 Verifier 演进三步曲**：
  1. **纯零回归筛选器（Day 5）**：精准淘汰 `matplotlib-25960` 的 7 项回归并官方 PASS，但会误选只改局部、零回归却没修好问题的半成品（`sympy-14248` 候选 3）；
  2. **一票否决双门禁（Day 6 初版）**：精确率高达 `10/12 (83.3%)`，但 18/30 题因复现生成失败或基线测试解析失败直接弃权交空补丁，反跌至 `10/30`（`FIX-036`）；
  3. **4 级分层非空兜底 + 零泄露 LLM Diff Reviewer（Day 6 终版）**：解耦回归与复现信号，永不对存在合法源码补丁的题目弃权，并由零泄露 LLM 评审器替代 `len(patch)` 打破同级平局——一举拿下 **`24/30（80.0%）` / 去噪 `23/26（88.5%）`**，100% 兑现三池理论上限。
- **意外收获（旧规范断言识别）**：在 `pytest-7205` 与 `sympy-14248` 上验证了 Verifier-Guided Repair 的边界——当 issue 本身要求改变输出格式时，旧仓库中的既有断言（如 `(-1)*B`）会在官方 `test_patch` 中同步更新；`DEFAULT_MAX_REPAIR_REGRESSIONS=4` 与 `Tier 1` 单调接收不变量确保修复器绝不因迎合旧 bug 断言而回退主修复。

### 5. 执行面工程提速：把非 API 开销压到极致
- **Windows WSL2 配额扩容（`FIX-032`）**：WSL2 从 `11.68 GiB / 32T` 调优至 `19.53 GiB / 24T`，本地单容器放宽至 `4C / 4G`，6 并发全量 30 题零 OOM、零重试。
- **按仓库轮询错峰排程（`interleave_by_repo`）**：消除 5 个 `matplotlib` 容器同时编译 C/C++ 扩展的磁盘争抢，6 并发 30 题冷评墙钟从 `579.0s` 降至 **`319.6s`（-44.8%）**，`matplotlib` 单题均耗从 `237.5s` 降至 **`92.8s`（-60.9%）**。
- **Docker SDK 长连接 + 同轮只读并发（`FIX-034`）**：跨隧道 5 次只读操作从 CLI 串行 `5.084s` 降至 SDK 并发 **`0.722s`（7× 提速）**。

---

## 三、Day 7 工程底座封板交付

- **全功能 CLI（[src/harness/__main__.py](../src/harness/__main__.py)）**：
  - `coding-harness repomap` 默认使用 Tree-sitter + Personalized PageRank（支持 `--query` / `--focus` / `--max-tokens`，无扩展时优雅回退 AST）；
  - `coding-harness solve` 完整打通 `--backend local|docker`、`--image`、`--thinking`、`--max-steps`、`--max-cost`、`--pipefail`、`--with-loop-recovery`、`--with-verification`、`--with-repomap-tool`、`--explorer-mode preflight|tool`、`--with-compaction`、`--best-of K` 与 `--output-patch`；
  - `LocalWorkspaceRuntime` 补齐 `apply_patch()`，与 `DockerSandboxRuntime` 接口对称。
- **Docker 启动自愈（[src/harness/runtime/docker.py](../src/harness/runtime/docker.py)）**：
  - 正常路径零额外开销；遇到隧道断连/超时等瞬态启动错误时自动清理残留容器名、以指数退避（默认 3 次：`5s / 10s / 20s`）执行 `docker info` 健康探测并重试 `docker run`，非瞬态错误（如镜像缺失）立即快速失败。
- **GitHub Actions CI（[.github/workflows/ci.yml](../.github/workflows/ci.yml)）**：
  - Push / PR 至 `main` 自动执行 Python 3.12 环境安装、Ruff 静态检查与全量 `pytest -v`。
- **测试护城河**：全仓单元测试达 **95 passed（+2 subtests）**、`ruff check` 0 告警，双端仓库（`origin/main` & `gitee/main`）完全对齐。

---

## 四、下阶段展望（Week 4）

当前 `deepseek-flash` 单模型在 26 道干净题中已达 `23/26（88.5%）`，最后 3 道硬骨头（`django-13212`、`matplotlib-26466`、`sympy-14248`）触及轻量模型对隐式跨类需求的推理天花板。Week 4 将推进：
1. 锁定 50 题 100% Gold / 0% Empty 无外网噪声基准集；
2. 跨模型横向评测（`deepseek-flash` vs `glm-5.3-flash` vs `qwen3.8-reasoner`）与异构 Best-of-K 混编验证。
