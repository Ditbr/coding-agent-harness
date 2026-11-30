# Week 3（第三阶段）执行计划：零泄露固化、根因提分、严密拆因与核心架构补齐

> 本阶段目标（最高完整度版）：**清零 Week 2 工程债务 → 根因级 Harness 提分并严密拆因 → 落地按需 `get_repo_map` + LLM 语义级 Compaction + 只读 Explorer Subagent + Best-of-3 Verifier 择优 → 补齐全功能 CLI、隧道自愈与 GitHub Actions CI**。
>
> 关联文档：[总执行计划](../plan.md) · [项目进展](progress.md) · [Week 3 修复台账](week3-fix.md) · [全局问题台账](../fix.md) · [Week 1 计划](week1-plan.md)

---

## 一、本阶段验收标准（Definition of Done）

- [x] **Week 2 收口与基线固化**：完成 `FIX-010`~`015`，4 组 36 步消融全员出分，发布新版 30 题网络噪声审计（26/30 默认对照全过，0 环境报错）并接入真实 CNY 计费（¥2 / ¥0.2 / ¥2）。
- [x] **零泄露护栏与根因级通过率突破**：完成 `FIX-017`、`FIX-018`、`FIX-019`、`FIX-016`；同一模型（`deepseek-flash`）30 题官方 Pass@1 从 `17/30 (56.7%)` 跃升至 **21/30（70.0%）**，26 题去噪达 **20/26（76.9%）**，0 空补丁、0 循环、缓存命中 **84.0%**。
- [x] **严密单因子拆因 + 零前缀破坏高缓存**：完成 `thinking=disabled` 新 Harness 拆因组（`13/30`，实证 `Thinking` 贡献 `+8/-0` 题且与重 Harness 强协同）与禁用滑动 Masking 全前缀缓存组（`22/30 = 73.3%`、去噪 `21/26 = 80.8%`、缓存 `97.68%`、总成本 `¥8.02` 降本 `35.5%`）。详情见 [Week 3 修复台账](week3-fix.md)。
- [x] **按需 `get_repo_map` + LLM 语义级 Compaction**：完成 `FIX-007`、`FIX-008` 架构重构与 30 题实测，彻底消除 v1 负收益（`day4-repomap-tool` 22/30、去噪 21/26，攻克 `pytest-10356`；语义压缩加固 `FIX-023` 恢复 `sklearn-25102` 与 `django-13794`）。
- [x] **只读 Explorer Subagent + Best-of-3 Verifier 择优**：已完成只读 Explorer（`preflight`/`tool` + `FIX-030`）、双门禁 4 级 Verifier + 零泄露 LLM Diff Reviewer（`FIX-031`、`FIX-036`）与 20 GB WSL2 / 6 并发错峰基建（`FIX-032`、`FIX-034`）；30 题全量官方冷评达 **`24/30（80.0%）`**、26 题去噪达 **`23/26（88.5%）`**（`+2/-0`，0 空补丁、0 基础设施失败，打满三池干净 Oracle，超越 ≥ 23/30 & ≥ 22/26 验收目标）。
- [x] **工程底座封板**：升级全功能 CLI（`src/harness/__main__.py`）、`DockerSandboxRuntime.start()` 隧道自愈重试、上线 `.github/workflows/ci.yml`、产出 `docs/devlog-week2-3.md` 并双端推送（全仓测试 **94 passed**）。

---

## 二、Day 1 ~ Day 7 每日拆解计划

### Day 1（已完成）：Week 2 彻底收口、新版噪声审计与三笔基线提交

- [x] **补齐 `compaction` 实验（`FIX-013`）**：30 题出分 `15/30`（`compactions=0`，暴露默认 60K 阈值过高），产出完整 [ablation-36steps.json](../runs/week2/ablation-36steps.json)。
- [x] **清理配置并分主题提交（`FIX-010`）**：拆分提交 `4ac719e`（执行底座）、`c19fd02`（消融框架）、`f388d70`（文档与基线），同步 GitHub 与 Gitee。
- [x] **发布新版 30 题网络噪声审计（`FIX-012`）**：产出 [controls-audit.json](../runs/week3/day1/controls-audit.json)，确认 26/30 默认对照全过、0 基础设施报错，明确排除 4 道 `psf__requests` 外网题（`1724 / 1766 / 2317 / 2931`）。

---

### Day 2（已完成）：零泄露工作树门禁、18K 压缩证伪、根因级提分与 CNY 计费接入

- [x] **消除评测泄露与二次误拒（`FIX-017`、`FIX-018`）**：切断 `instance.test_modules` 透传，改用纯工作树零泄露门禁与业务源码 diff 摘要，30 题零泄露护栏实测 `15/30`（去噪 `14/26`）。
- [x] **18K 压缩实测（`FIX-019`）**：30 题触发 12 次正则压缩，官方 `10/30`，实证正则摘录清空已读代码会诱发上下文失忆与循环。
- [x] **根因级 Harness 优化（提交 `144489a`、`ee3634b`）**：
  - `keep_recent_observations` `5 → 16`、`mask_threshold_chars` `600 → 3000`、永不遮蔽 `edit_file` / `git_status_diff`；
  - `MAX_VIEW_LINES` `150 → 300`（默认 250 行）、`MAX_SEARCH_MATCHES` `30 → 40`、默认开启最近似行号反馈；
  - 升级系统工程纪律提示词；支持 `--thinking enabled`（`max_tokens ≥ 16384`、清洗 `raw_message` 保留 `reasoning_content`）；修复 `finish_reason="length"` 误判为 `finished` 的 Bug；新增畸形 tool-call JSON 容错。
- [x] **全量 30 题官方评测突破**：`runs/week3/boost-30` 达到 **21/30（70.0%）**、26 题去噪 **20/26（76.9%）**，0 空补丁、0 循环、缓存命中 **84.0%**，攻克 4 道历史 6 轮全败难题（`django-13112`、`django-13794`、`psf__requests-6028`、`sympy-13551`）。
- [x] **真实 CNY 计费接入（提交 `02764d6`）**：接入 ¥2.0 / ¥0.2 / ¥2.0 每百万 Token 费率与 `compare_harness_runs.py` 自定义币种重算，`boost-30` 30 题实测总费用 **¥12.43**（单题 ¥0.414），全套单测达 **51/51**。

---

### Day 3（已完成）：严密单因子拆因消融 + 零前缀破坏高缓存实验

Day 3 四组官方评测、拆因报告与复盘已完成（26 道干净题 100% 正常出分，仅外网噪声题 `psf__requests-2317` 出现 300s 超时）。复盘与新增待修项（`FIX-020`~`022`）见 [Week 3 修复台账](week3-fix.md)。

- [x] **实验 A · 纯 Harness 增益拆因（关闭 Thinking）**：
  - 固定 `--thinking disabled`，保留全部新 Harness 改动（16/3000 上下文 + 300 行窗 + 新提示词 + 40 步 + `pipefail` + 软循环恢复），完成 30 题官方评测（`runs/week3/ablation-harness-nothink-score`）：**13/30（43.3%）**，去噪 **12/26（46.2%）**，缓存 `80.69%`，成本 `¥8.40`（每通过一题 `¥0.646`），空补丁 4 / 循环 4。
  - **拆因结论**：新 Harness 上下文放大 2.6×（`5.61M → 14.70M`），关闭 Thinking 时模型出现 4 例 E5 回归与过度阅读；同 Harness 下开启 `Thinking`（→ `boost-30`）贡献 **`+8 题 / -0 题`**（零退化），直接清零全部 E1/E5/E6。
- [x] **实验 B · 零前缀破坏全缓存验证**：
  - 设置 `HARNESS_KEEP_RECENT_OBSERVATIONS=0` 关闭滑动 Masking，在 `--thinking enabled` 下完成 30 题官方评测（`runs/week3/ablation-fullprefix-score`）：**22/30（73.3%）**，去噪 **21/26（80.8%）**，0 空补丁、0 循环、0 上下文超限、干净未过题 0 回归。
  - 统一 CNY 费率核算：缓存命中率飙升至 **97.68%**（未缓存输入仅 `0.63M`），30 题总成本从 `¥12.43` 降至 **¥8.02（-35.5%，单通过题 ¥0.364）**，反超关 Thinking 的实验 A（¥8.40）。
  - `boost-30 ∪ ablation-fullprefix` 双采样 Oracle 并集已达 **23/30（76.7%）**、去噪 **22/26（84.6%）**。
- **当日产出**：四组消融矩阵、人民币成本、逐题 E1～E6 归因与 [Week 3 修复台账](week3-fix.md)（`FIX-020`~`022`）。

---

### Day 4（已完成）：按需 `get_repo_map` 工具（闭环 `FIX-007`）+ LLM 语义级 Compaction（闭环 `FIX-008`）

- [x] **重构 RepoMap 为按需 ACI 工具（`src/harness/repomap/mapper.py`、`src/harness/tools/aci.py`、`scripts/run_agent_batch.py`）**：
  - 注册按需工具 `get_repo_map(focus_files: list[str] = [], query: str = "", max_tokens: int = 1500)`：基于 Tree-sitter 符号定义/引用图 + `focus_files`/`query` 个性化 PageRank 返回局部结构骨架；
  - Step 1 保持零初始地图污染，系统提示词仅用一句话引导模型在跨文件定位困难时按需调用；
  - 批跑脚本新增 `--with-repomap-tool`（与旧静态 `--with-repomap` 解耦），补充单元测试。
- [x] **升级 LLM 语义级结构化 Compaction（`src/harness/context/manager.py`、`src/harness/agent/controller.py`）**：
  - 摒弃破坏性正则拼接；当上下文超过长窗口阈值（默认 `45,000` 估算 Token）时，由独立 LLM 请求提炼结构化摘要，强制包含 4 个固定段：`① 关键文件/符号与精确行号`、`② 当前工作树 Diff 摘要`、`③ 已证伪假设（Failed Attempts）`、`④ 剩余待验证边界条件`；
  - 压缩时保留最近 6 轮原始消息不被抹除，防止刚读完代码立刻失忆；
  - 补充 Mock 单元测试覆盖「长对话触发语义压缩 → 保留关键行号与最近 6 轮 → 继续完成修复」。
- [x] **30 题验证与补修闭环（`FIX-007`、`FIX-008`、`FIX-023`~`025`）**：`day4-repomap-tool` 实测 **22/30（去噪 21/26 = 80.8%）**，0 负收益并首次攻克 `pytest-10356`；语义压缩新增 6 轮冷却、25% 缩减门禁与 65K 安全阀并叠加空 `stop` 纠偏后，4 题复验恢复 `scikit-learn-25102` 与 `django-13794` PASS。 [运行日志](../runs/week3/day4/run.log) · [4 题复验评分](../runs/week3/day4-fix-recheck-score/summary.json)

---

### Day 5（已完成）：只读 Explorer Subagent（单写多读解耦）+ 剩余 6 题定向攻关

- [x] **实现 `src/harness/agent/explorer.py`**：
  - 遵循 Cognition 单写多读架构：主 Agent 通过 `explore_codebase(question: str, entry_hints: list[str] = [])` 派发只读子 Agent；
  - 子 Agent 使用独立上下文（上限 8 步），仅注册 `search_code`、`view_file`、`get_repo_map` 三个只读工具（严禁写文件与执行命令），输出结构化定位报告（根因候选 + 精确文件与行号 + 涉及子类/调用方清单）；
  - 子 Agent 的 Token / 费用与步骤事件完整归入主轨迹 `EventStream`（支持独立审计与回放）。
- [x] **补齐单元测试**：Mock 测试验证只读权限边界、子 Agent 独立上下文、8 步上限、结构化报告重试、Token 汇总和父任务费用熔断。
  - 2026-11-29 全套测试 60 项通过。另用真实网关验证 Explorer 读取两个示例模块，并返回含文件路径和行号的报告。
- [x] **定向攻关剩余 6 道干净失败题与 30 题全量实测（`FIX-026`、`FIX-028`~`030`）**：
  - `tool` 初版 30 题 `22/30`（去噪 `21/26`，`explorer_calls=0/30` 零触发）；
  - `preflight-v3-hard6` 实测 **6/6 启动（5/6 出报告，Explorer 仅耗 ¥0.179，缓存 95.59%）**，得分 `1/6`（翻盘 `pytest-10356`、`sympy-14248` P2P 清零），门控脚本跳过无谓复跑；
  - 落地 `FIX-030`（报告拒绝原因回传 + 关闭深度思考 + 6000 上限）后 6 题报告率 **6/6**，并跑完 **30/30 全量新版 `preflight` 候选池**；定论：**Explorer 不作单路默认项，转入 Day 6 Best-of-3 作为差异化采样支路**。 [运行日志](../runs/week3/day5/run.log) · [新版验证日志](../runs/week3/day5/preflight-v3.log) · [比较脚本](../scripts/compare_harness_runs.py)

---

### Day 6（已完成）：Best-of-3 并行采样 + 独立 Verifier 补丁择优（实测 24/30 · 去噪 88.5%）

- [x] **实现 `src/harness/eval/selector.py`、`scripts/select_verified_patches.py` 与 `scripts/run_best_of_k.py`（`FIX-031`、`FIX-035`、`FIX-036`）**：
  - 零泄露独立 worktree 双门禁（既有模块零回归 + 基线失败 → 候选通过独立复现），升级为 **4 级分层排序 + 非空安全兜底 + 零泄露 LLM Diff Reviewer 同 Tier 决胜器（`--llm-reviewer`）**，并支持 `--early-exit` 双门禁早停；
  - 同步落地基础设施提速：`FIX-032`（Windows WSL2 扩容 `24 线程 / 19.53 GiB` + 6 并发按仓库错峰排程，30 题冷评 **`319.6s`**、0 OOM、0 重试）、`FIX-034`（Docker SDK 长连接 + 同轮只读并发，5 文件读取 `5.08s → 0.72s`）、`FIX-033`（Prompt 范围约束）。
- [x] **30 题全量实测 `Best-of-3` 超额突破验收线**：
  - **`archived-llm-review`**（`fullprefix + repomap-tool + explorer-30`）：**`23/30（76.7%）`、去噪 `22/26（84.6%）`**，`+1/-0`（`+pytest-10356`），0 空补丁、0 基础设施失败、`318.5s`；
  - **`preflight-all-llm-review`**（`fullprefix + repomap-tool + preflight`）：**`24/30（80.0%）`、去噪 `23/26（88.5%）`**，`+2/-0`（`+pytest-10356`、`+pytest-7324`，**100% 打满三池干净 Oracle 上限**），0 空补丁、0 基础设施失败，候选分布 `{1: 17, 2: 5, 3: 8}`。 [评分报告](../runs/week3/day6/tiered-replay/preflight-all-llm-review/score/summary.json) · [评审决策](../runs/week3/day6/tiered-replay/preflight-all-llm-review/decisions.json)

---

### Day 7（已完成）：工程底座封板（全功能 CLI + 隧道自愈 + GitHub CI + 阶段复盘）

- [x] **升级全功能 CLI（`src/harness/__main__.py`、`src/harness/runtime/local.py`、`tests/test_cli.py`）**：
  - `coding-harness solve` 支持 `--backend local|docker`、`--image`、`--thinking`、`--max-steps`、`--max-cost`、`--pipefail`、`--with-loop-recovery`、`--with-verification`、`--with-repomap-tool`、`--with-explorer`/`--explorer-mode`、`--with-compaction`、`--best-of K`、`--output-patch`；
  - `coding-harness repomap` 默认使用 Tree-sitter + PageRank `build_ranked_map`（支持 `--query` / `--focus`，无扩展自动回退 AST），补齐 4 项 CLI 单元测试。
- [x] **远端 Docker 启动自愈（`src/harness/runtime/docker.py`、`tests/test_docker_startup.py`）**：
  - 正常启动零额外开销；瞬态隧道/守护进程报错时自动清理残留容器名并按指数退避（3 次：`5s / 10s / 20s`）执行 `docker info` 探活与 `docker run` 重试，非瞬态报错快速失败，补齐 3 项单测。
- [x] **上线 GitHub Actions CI（`.github/workflows/ci.yml`）**：Push / PR 自动执行 `ruff check src tests scripts` + `pytest -v`。
- [x] **阶段复盘与双端交付**：
  - 撰写 [docs/devlog-week2-3.md](devlog-week2-3.md)（完整沉淀 `10/30 → 17/30 → 21/30 → 22/30 → 24/30 (去噪 88.5%)` 全链路数据与工程复盘）；
  - 同步更新 `plan.md`、`docs/progress.md`、`docs/week3-plan.md`，全套测试 **94 passed（+2 subtests）** + lint 绿灯后推送 GitHub 与 Gitee。

---

## 三、本阶段实验与工程纪律

1. **零评测数据泄露**：所有新工具（`get_repo_map`、`explore_codebase`、Best-of-3 Verifier）严禁接触数据集中的 `patch`、`test_patch`、`FAIL_TO_PASS`、`PASS_TO_PASS`。
2. **统一度量口径**：所有 30 题实验统一使用 `--noise-audit runs/week3/day1/controls-audit.json` 并列报告 `30 题全量` 与 `26 题去噪`，统一按 `--input-price 2.0 --cached-price 0.2 --output-price 2.0 --currency CNY` 核算真实人民币成本。
3. **每日可回溯**：每组实验使用独立输出目录，保留 `inputs.json`、`results.jsonl`、`predictions.jsonl`、`trajectories/` 与官方 `summary.json`。
