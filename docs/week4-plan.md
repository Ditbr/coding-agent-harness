# Week 4（第四阶段）执行计划：50 题零外网噪声 Verified 基准、完整消融曲线与跨模型横向评测

> 本阶段目标（最高完整度版）：**构建 50 题 100% Gold / 0% Empty 严格零外网噪声 Verified 基准集 → 跑齐 V0.1→V0.5 完整 50 题配置对照矩阵 → 完成 3 档异构模型横向评测与重型推理攻坚（闭环 `FIX-022`、`FIX-033`、`FIX-035`）**。
>
> 关联文档：[总执行计划](../plan.md) · [Week 4 问题台账](week4-fix.md) · [Week 3 计划](week3-plan.md) · [Week 2–3 复盘](devlog-week2-3.md) · [项目进展](progress.md) · [全局问题台账](../fix.md)

---

## 一、本阶段验收标准（Definition of Done）

- [x] **50 题零外网噪声基准集锁定**：产出 `data/swebench_verified_50.jsonl` 与 SHA-256 锁定清单，在远端 `win-docker`（`24T / 19.53 GiB` + 6 并发错峰）完成离线前置验证——**Gold `50/50（100.0%）`、Empty `0/50（0.0%）`、0 外网噪声、0 超时**。
- [x] **50 题 V0.1 → V0.5 完整消融矩阵**。已汇总同一题集的 Pass@1、E1～E6、步数、Token、缓存及统一费率下的采样成本。[消融矩阵](week4-fix.md#fix-048)
- [ ] **跨周效率与早停验收（闭环 `FIX-033`、`FIX-035`）**：在 50 题基准上量化验证 Prompt 验证范围收紧（`run_command` 耗时降幅 ≥ 30% 且零回归不退化）与 Best-of-3 `--early-exit`（采样量/成本下降 30%~50% 且官方 Pass@1 持平）。
- [ ] **跨模型横向评测与硬骨头攻坚（闭环 `FIX-022`）**：同 Harness（V0.3 全前缀）横向评测 **`deepseek-flash`** vs **`glm-5.3-flash`** vs **`qwen3.8-reasoner`**（及可选 `smart/reasoning` 定向攻坚 `django-13212`、`matplotlib-26466`、`sympy-14248`），产出「模型能力 × Harness 增益」二维对照表与 `docs/devlog-week4.md`。

---

## 二、Day 1 ~ Day 7 每日拆解计划

### Day 1–2：扩展锁定 50 题零外网噪声 Verified 基准集与镜像预热

2026-12-01 已完成。固定种子 `20261201` 保留 Week 3 的 26 题，并从 8 个仓库补足 24 题。首批 4 题因 Empty 无可评分输出、已有测试失败或外网失败证据而被同仓候补替换。两道 Matplotlib 原题从官方归档导入并逐层核对，复验通过后保留。最终离线 Gold 50/50，Empty 0/50，0 外网失败，0 超时。 [锁定数据集](../data/swebench_verified_50.jsonl) · [SHA-256](../data/swebench_verified_50.sha256) · [双对照清单](../runs/week4/day1/controls-50.json)


- [x] **升级采样脚本（`scripts/sample_swebench.py --week4`）**：
  - 保留 Week 3 已验证的 **26 道干净题**（自动剔除 `psf__requests-1724 / 1766 / 2317 / 2931` 4 道外网依赖题）；
  - 按仓库分层新增 **24 道候选 Verified 题目**（覆盖 `django`、`matplotlib`、`pytest`、`scikit-learn`、`sympy` 及 `astropy`/`sphinx`/`xarray` 等主流仓库），优先选取无外网依赖用例。
- [x] **远端 `win-docker` 镜像拉取与双对照硬门槛校验**：
  - 使用 `scripts/pull_images.py` 拉齐新增 24 个 `linux/amd64` 镜像至 Windows 独立数据盘；
  - 使用 `scripts/run_swebench_eval.py --workers 6 --network none` 对全部 50 题跑 **Gold** 与 **Empty** 校验；若有任一题未达 Gold PASS 或 Empty FAIL，按固定随机种子顺序替补并重验，直至 **Gold 50/50（100%）且 Empty 0/50（0%）**；
  - 锁定 `data/swebench_verified_50.jsonl` 校验和并归档 `runs/week4/day1/controls-50.json`。

---

### Day 3–4：50 题单路演进消融（V0.1 → V0.4）

> 统一采用 4 路推理 + 6 路错峰官方评分，结合 `FIX-034` Docker SDK 长连接并发加速；全程记录 CNY 费用与 `run_command` 分项耗时（同步验收 `FIX-033`）。

- [x] **V0.1 Baseline（36 步, `thinking=disabled`, `mask5/600` on `d68fb01`）**：2026-12-01 已出分 **`24/50（48.0%）`**（旧 26 题 `10/26 = 38.5%`、新 24 题 `14/24 = 58.3%`，空补丁 `10`、循环 `6`、撞满 36 步 `31`、缓存 `60.5%`、费用 `¥12.77`）；归档于 `runs/week4/v01-baseline-50/`，问题拆解与后续修复见 [week4-fix.md](week4-fix.md)（`FIX-037`~`040`）。
- [x] **Day 2 收口前置修复（闭环 `FIX-038` 生成侧错峰、`FIX-039`、`FIX-040`）**：清理 `runs/week4/day1/` 残留 `6.2 GB` 临时 `.official.tar`、规范 `data/swebench_verified_50.*` 为 `0644` 并设为 `atomic_write` 新文件默认权限、`run_agent_batch.py` 接入 `interleave_by_repo()` 并统一 CNY 日志口径、恢复 `.env.example` 默认 `LLM_THINKING=enabled`。
- [x] **V0.2 Harness Core（40 步, 全前缀 0 遮蔽 + 300 行窗 + 新提示词 + `pipefail` + 软循环恢复, `thinking=disabled`）**：2026-12-01 完成两轮同指纹（`4d2bbbd2...`）50 题全量实测，宏观结果高度一致——均取得 **`25/50（50.0%）`**（旧 26 题均精确复现 Week 3 的 `12/26 = 46.2%`，新 24 题均为 `13/24 = 54.2%`，0 基础设施失败、0 重试）：
  - **Run 1（`runs/week4/day3/v02-core`）**：缓存 **`96.37%`**、总费用 **`¥8.39`**（`¥0.336/通过题`，较 V0.1 降 37%）、空补丁 `16`、`loop_detected=12`、`max_steps=23`、官方评分 `243.0s`（攻克 `django__django-13212`）；
  - **Run 2（`runs/week4/day3/v02-rerun-20261201-173032`）**：缓存 **`96.77%`**、总费用 **`¥8.90`**（`¥0.356/通过题`）、空补丁 `8`、`loop_detected=9`、`max_steps=26`、官方评分 `516.0s`；两轮并集 Oracle 达 **`33/50（66.0%）`**，完整归因见 [week4-fix.md](week4-fix.md#fix-037)。
- [x] **V0.3 Reasoning + Full-Prefix（40 步, `--thinking enabled` + 全前缀不可变 + 按需 `get_repo_map` + 65K 语义压缩安全阀）**：2026-12-01 完成 50 题实测（`runs/week4/day3/v03-reasoning-20261201-194301/`），官方单路 Pass@1 跃升至 **`41/50（82.0%）`**（旧 26 题 `20/26 = 76.9%`、新 24 题 `21/24 = 87.5%`，较 V0.1 **`+17/-0` 零退化**、较 V0.2 **`+18/-2` 净增 +16 题**）；`loop_detected = 0`（50 题 0 次告警）、空补丁降至 `1`、49 份非空补丁 **0 例 P2P 回归**、缓存 **`95.76%`**、总费用 **`¥14.56`（`¥0.355/通过题`）**、6 并发评分 `367.4s`（0 重试）；同期在旧 26 题上验证 `run_command` 累计耗时下降 **`-43.9%`**（`3,207.7s → 1,799.4s`），**超额闭环 `FIX-033`**。
- **Day 3–4 运行记录**：[批跑脚本](../scripts/run_week4_day3.sh) · [V0.2 Run 1 日志](../runs/week4/day3/run.log) · [V0.2 Run 2 日志](../runs/week4/day3/v02-rerun-20261201-173032/run.log) · [V0.3 日志](../runs/week4/day3/v03-reasoning-20261201-194301/run.log) · [V0.4 日志](../runs/week4/day3/v04-preflight-20261202-090116/run.log)（当前 `V0.1..V0.4` 全并集 Oracle 已达 **`45/50 = 90.0%`**，Day 3–4 四组单路全部收官）。
- [x] **V0.4 Preflight Explorer 差异化支路（`--explorer-mode preflight`）**：2026-12-02 完成 50 题全量实测（`runs/week4/day3/v04-preflight-20261202-090116/`），单路官方 Pass@1 再创新高达 **`44/50（88.0%）`**（旧 26 题 **`22/26 = 84.6%`**、新 24 题 **`22/24 = 91.7%`**），较 V0.3 实现 **`+3/-0` 零退化净增**（翻盘 `django-13401`、`sklearn-25102`、`sympy-15875`，较 V0.1 **`+20/-0`**）；50/50 全部产出合法 Explorer 报告（仅耗 ¥1.31 / ¥0.026 题），主 Agent `search_code` 腰斩 `-51.2%`、`finished` 升至 `43/50`、**0 空补丁、0 循环**、缓存 **`95.26%`**、总费用 **`¥16.06`（`¥0.365/通过题`）**、6 并发评分 `583.2s`（0 重试、`clean_infra=[]`）；剩余 6 题复盘与 `FIX-041` 见 [week4-fix.md](week4-fix.md)。

---

### Day 5：50 题 Best-of-3 双门禁 + LLM Diff Reviewer 与早停验收（V0.5）

2026-12-02 已启动。复用 V0.3 与 V0.4 各 50 份预测，以 `temperature=0.4` 补采第二路 full-prefix，同时准备独立复现。 [批跑入口](../scripts/run_week4_day5.sh) · [后台日志](../runs/week4/day5/run.log)

- [x] **零泄露复现制备**。以公开 issue 及干净基线为依据导出 35 条复现，50 题全部纳入官方评分。归档三池双轨重放完成，`FIX-044` 已验收。[修复与结果](week4-fix.md#fix-044)
- [ ] **V0.5 Best-of-3 全量 vs `--early-exit` 双轨验收（闭环 `FIX-035`）**：
  - 使用 `scripts/run_best_of_k.py --llm-reviewer` 完成 50 题 3 路采样（2 路 `fullprefix` + 1 路 `preflight`）、双门禁 4 级分层筛选与 6 并发错峰官方评分；
  - 用同一批归档候选回放 `--early-exit`，仅双门禁都通过的题可提前停止。报告估算可省采样量、候选生成成本以及两轨官评分数与逐题通过差异；真实线上早停费用另计。
  - 已完成两套纯零泄露归档回放对照：① 原顺序双轨均为 `43/50`（后两路省 `48.0%` 采样）；② **`V0.4 preflight` 置首（闭环 `FIX-046`）** 中 `fixed` 为 `43/50`、**`early` 跃升至 `44/50（88.0%）`**（`+sympy-15875` 反超 `fixed` `+1/-0`，早停精确率 **`92.0%`**，后两路省 **`50.0%`** 采样 / ¥11.34，验证耗时 `26m02s` 持平 `fixed`）。`FIX-035` 仅余真实线上早停成本验收。[原顺序结果](../runs/week4/day5/zero-leakage/result.json) · [Preflight 首路结果](../runs/week4/day5/zero-leakage-preflight-first/result.json)
- [x] **生成 50 题完整 V0.1→V0.5 消融报告**。已归档版本总表和 E1～E6 分布。[消融矩阵](week4-fix.md#fix-048)

---

### Day 6–7：3 档异构模型横向评测、硬骨头攻坚与 Week 4 复盘

- [ ] **重型推理模型攻坚最后 3 道 Week 3 硬骨头（闭环 `FIX-022`）**：
  - 在严格零泄露口径下，使用 **`qwen3.8-reasoner`** 与 **`smart/reasoning`** 定向评测 `django__django-13212`、`matplotlib__matplotlib-26466`、`sympy__sympy-14248`，检验重型推理模型对隐式跨类需求的突破能力。
- [ ] **3 档模型同 Harness 横向评测**：
  - 固定 V0.3 全前缀 Harness，在 50 题（或 30 题干净子集）横向对比：
    1. `deepseek-flash`（高速思考主力，`121.8 tok/s`）
    2. `glm-5.3-flash`（异构高速思考，`117.1 tok/s`，已有 30 题基准 `20/30`）
    3. `qwen3.8-reasoner`（异构重型推理，`31.1 tok/s`）
  - 绘制「模型档位 × 通过率 / 缓存命中率 / 步数 / 墙钟 / 人民币成本」二维矩阵，评估异构 Best-of-3 混编收益。
- [ ] **Week 4 阶段收口**：撰写 `docs/devlog-week4.md`、更新 `plan.md` / `docs/progress.md` / `fix.md` / `README.md`，全量测试与 CI 绿灯后推送 GitHub 与 Gitee。

---

## 三、本阶段实验纪律

1. **零泄露红线不变**：50 题新增样本的 `patch` / `test_patch` / `FAIL_TO_PASS` / `PASS_TO_PASS` 严禁进入任何推理、Explorer、复现制备或 LLM Reviewer 环节。
2. **严格离线零噪声**：50 题基准集经前置 `--network none` 校验达成 Gold 100% / Empty 0%，不再需要噪声排除口径。
3. **统一度量与成本核算**：沿用 CNY 统一费率（¥2.0 / ¥0.2 / ¥2.0 每百万 Token），每组保留完整 `inputs.json`、`results.jsonl`、`predictions.jsonl`、`trajectories/` 与官方 `summary.json`。
