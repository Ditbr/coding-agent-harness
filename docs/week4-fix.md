# Week 4 问题修复台账与 Day 1 50 题复盘清单（Week 4 Fix Log）

> 更新日期：2026-12-02
> 关联文档：[总执行计划](../plan.md) · [Week 4 计划](week4-plan.md) · [Week 3 问题台账](week3-fix.md) · [项目进展](progress.md) · [全局问题台账](../fix.md)

---

## 一、Week 4 问题总览

| ID | 优先级 | 类别 | 状态 | 目标阶段 | 问题与修复摘要 |
| :--- | :---: | :--- | :---: | :---: | :--- |
| [`FIX-022`](week3-fix.md#fix-022) | P2 | Harness / Core | `TODO` | Week 4 Day 6–7 | Week 3 承接：最后 3 道隐式跨类硬骨头（`django-13212`、`matplotlib-26466`、`sympy-14248`）转入重型推理模型跨模型攻坚 |
| [`FIX-033`](week3-fix.md#fix-033) | P1 | Harness / Prompt | `DONE` | Week 4 Day 3 | Week 3 承接：在旧 26 题同题集对比 `run_command` 真实耗时从 `3,207.7s` 降至 **`1,799.4s`（-43.9%，远超 ≥30% 验收线）**，`≥30s` 慢命令 `23→12`，且 50 题 **0 例 P2P 回归** |
| [`FIX-035`](week3-fix.md#fix-035) | P2 | Eval / Best-of-K | `IN_PROGRESS` | Week 4 Day 5 | 50 题回放双轨 `43/50`、通过集合一致，总采样省 `32.0%`、估算采样费省 `26.1%`，待线上成本验收 |
| **[`FIX-037`](#fix-037)** | **P1** | **Eval / Ablation** | `DONE` | **Week 4 Day 3–5** | 同一 50 题 V0.1→V0.5 已出分并归档，V0.3 达到旧题通过数、循环与缓存目标 |
| **[`FIX-038`](#fix-038)** | **P1** | **Harness / Runtime** | `IN_PROGRESS` | **Week 4 Day 3 / Week 5** | 生成侧仓库错峰落地后，两轮 V0.2、V0.3、V0.4 共 4 轮 50 题全量生成与 6 并发官方评分均实现 **0 重试、0 基础设施失败**；彻底根治仍待 Week 5 沙箱池与隧道熔断 |
| **[`FIX-039`](#fix-039)** | **P2** | **Infra / Repo** | `DONE` | **Week 4 Day 2 收口** | 清理两个已导入镜像包，释放 6.21 GB；50 题数据权限已修复，校验和一致 |
| **[`FIX-040`](#fix-040)** | **P2** | **Eval / Billing & Config** | `DONE` | **Week 4 Day 2 收口** | 批跑费用日志已按汇率显示 CNY；示例模板默认启用思考 |
| **[`FIX-041`](#fix-041)** | **P2** | **Harness / ACI** | `TODO` | **Week 5（消融后）** | `run_command` 允许模型自设超大 `timeout`（如 `600s`），V0.3/V0.4 出现单条 `576s~600s` 长尾命令拉慢整批墙钟；增加可配置硬超时封顶（如 `180s~240s`）并在 Week 4 消融封板后合入以保持口径纯净 |
| **[`FIX-042`](#fix-042)** | **P2** | **Eval / Infra** | `TODO` | **Week 4 Day 5 / Week 5** | `scripts/run_week4_day3.sh` 运行中被原地编辑导致 Bash 读取偏移错位（`line 93: isabled: command not found`）中断于 V0.3 前；统一改用冻结快照脚本或 Python 编排入口 |
| **[`FIX-043`](#fix-043)** | **P2** | **Harness / Core** | `TODO` | **Week 4 Day 5–6** | `sphinx-8056` 已有官方可通过候选（`fullprefix-2`），V0.5 纯零泄露重放因 `FIX-047` 未选中；`sphinx-9229` 待 Day 6 强推理模型破局 |
| **[`FIX-044`](#fix-044)** | **P0** | **Eval / Integrity** | `DONE` | **Week 4 Day 5 收口** | 已彻底切断 Gold 过滤并补全防泄露单测（100 passed）；纯零泄露归档三池双轨重放完成（`fixed = early = 43/50 = 86.0%`，后两路省 48% 采样 / ¥11.34） |
| **[`FIX-045`](#fix-045)** | **P1** | **Eval / Best-of-K** | `IN_PROGRESS` | **Week 4 Day 5 收口 / Week 5** | 跨阶段缓存（含不固化瞬时 `runtime_error` 护栏）及单测完成；`V0.4` 置首重放 `early` 验证 `26m02s` 已基本持平 `fixed` `25m33s`（`+29s`），待同条件性能封板 |
| **[`FIX-046`](#fix-046)** | **P1** | **Eval / Best-of-K** | `DONE` | **Week 4 Day 5 收口** | `V0.4 preflight` 置首纯零泄露双轨收官：`fixed` `43/50`、**`early` 跃升至 `44/50（88.0%）`**（`+sympy-15875` 反超 `fixed` `+1/-0`），早停精确率 **`23/25 = 92.0%`**，后两路省 **`50.0%`** 采样 / ¥11.34 |
| **[`FIX-047`](#fix-047)** | **P1** | **Harness / Verification** | `DONE` | **Week 4 Day 5 收口 / Week 5** | Napoleon 回归模块匹配通过，Windows 定向验证将 `fullprefix-2` 提至 Tier 1，Reviewer 选中该补丁 |
| **[`FIX-048`](#fix-048)** | **P2** | **Repo / Git** | `DONE` | **Week 4 Day 5 收口** | V0.1→V0.5 消融及 E1～E6 已归档，`FIX-037` 完成，全量 100 passed / Ruff 0 警告并拆分提交推送至 GitHub 与 Gitee |
| **[`FIX-049`](#fix-049)** | **P2** | **Eval / Ablation** | `TODO` | **Week 4 Day 5 收口 / Day 6** | 待补测：V0.4 Preflight 目前仅有单次 `temp=0.0`（`44/50`），补充 `V0.4 preflight (temp=0.4)` 或对 V0.4 剩余 6 题定向补测，验证 `2 preflight + 1 fullprefix` 冲击 `46~47/50` 与同构方差 |

---

## 二、Day 1 50 题锁定验收与 V0.1 首轮实测复盘

### 1. 50 题零外网噪声基准集验收（已达标）
- **锁定产物**：[swebench_verified_50.jsonl](../data/swebench_verified_50.jsonl)（SHA-256：`881e44a51b64b03fa1f12e56b42b611fd4466c93672538a9a5b60e4d40add330`）、[controls-50.json](../runs/week4/day1/controls-50.json)。
- **分层覆盖**：保留 Week 3 全部 **26 道干净题** + 新增 **24 道跨 8 仓库分层题**，共 9 仓库 50 题（`django/matplotlib/pytest/scikit-learn/sympy` 各 8 题，`astropy/xarray/sphinx` 各 3 题，`psf/requests` 1 题）。
- **离线双对照结果**：`--network none` 校验达成 **Gold `50/50（100.0%）`、Empty `0/50（0.0%）`、0 外网噪声、0 超时**；自动剔除 4 道带病候选（`django-10554` empty 评测报错、`astropy-14309` 外网依赖、`astropy-14369` & `xarray-3993` 基线既有测试失败）并用固定种子 `20261201` 确定性替补，同时逐层校验恢复 2 个官方 `matplotlib` 镜像（`22865`、`24627`）。

### 2. V0.1 50 题首轮实测切片分析（`runs/week4/v01-baseline-50/`）

> **V0.1 Settings on d68fb01 (36 steps, mask5/600, thinking=off)**。配置摘要：代码 `d68fb01` + `deepseek-flash` + `thinking=disabled` + `max_steps=36` + `KEEP_RECENT_OBSERVATIONS=5` + `MASK_THRESHOLD_CHARS=600` + 关闭 `--with-loop-recovery`。

| 切片 | 官方 Pass@1 | 空补丁 | `finished` | `max_steps(36)` | `loop_detected` | 平均步数 | 缓存命中率 | 估算费用（CNY） |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **全部 50 题** | **24/50 (48.0%)** | **10** | 13 | **31 (62%)** | **6** | 31.32 | **60.5%** | **¥12.77** |
| 其中：Week 3 旧 26 题 | **10/26 (38.5%)** | 2 | 5 | **21 (81%)** | 0 | 33.12 | 58.6% | ¥7.58 |
| 其中：Week 4 新 24 题 | **14/24 (58.3%)** | **8** | 8 | 10 (42%) | **6** | 29.38 | 63.0% | ¥5.19 |

**关键结构性诊断**：
1. **状态 × 通过率极度分化**：主动调用 `finish` 的 **13/13（100.0%）全过**；撞满 `max_steps=36` 的 31 题中，有 **11 题其实已改出正确补丁**（如 `matplotlib-26342` 第 33 步已改完、第 36 步还在 `git_status_diff` 来不及 `finish`），其余 20 题未通过；触发 `loop_detected` 的 **6 题全部来自新 24 题，且 100% 产出 0 字符空补丁**（`edit_file=0`，连续 3~6 次重复执行同一 `run_command` 复现脚本被硬熔断）。
2. **16 道非空失败题中含 4 道 P2P 回归与 1 道大面积破坏**：
   - 4 题 F2P 已 `1/1` 全过但 P2P 回归：`django-13401`（1/32）、`matplotlib-25960`（4/137）、`pytest-10356`（1/79）、`sympy-13551`（2/17）；
   - 1 题破坏核心路径：`matplotlib-24627` 导致 **726/776 P2P 失败**，单题官方评分耗时飙升至 `294.3s`。

### 3. V0.2 50 题两轮实测与低通过率根因复盘（2026-12-01）

> 配置摘要：同一配置指纹 `4d2bbbd2...`（`deepseek-flash` + `thinking=disabled` + `max_steps=40` + `HARNESS_KEEP_RECENT_OBSERVATIONS=0` + `--pipefail` + `--with-loop-recovery` + `max_tokens=4096`）。

| 实验组 | 50 题 Pass@1 | 旧 26 题 | 新 24 题 | 空补丁 | `finished / max_steps / loop` | 缓存命中率 | 总费用（CNY） | 每通过题成本 | 评分耗时 / 重试 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| V0.1（`mask5/600`, 36 步） | 24/50 (48.0%) | 10/26 (38.5%) | 14/24 (58.3%) | 10 | 13 / 31 / 6 | 60.46% | ¥12.77 | ¥0.532 | 322.8s / 2 次重试 |
| **V0.2-run1**（`v02-core`） | **25/50 (50.0%)** | **12/26 (46.2%)** | 13/24 (54.2%) | 16 | 15 / 23 / **12** | **96.37%** | **¥8.39** | **¥0.336** | **243.0s / 0 重试** |
| **V0.2-run2**（`v02-rerun`） | **25/50 (50.0%)** | **12/26 (46.2%)** | 13/24 (54.2%) | **8** | 15 / 26 / **9** | **96.77%** | **¥8.90** | **¥0.356** | 516.0s / 0 重试 |

**核心实证结论**：
1. **全前缀降本提缓存 100% 复现**：Prompt Token 增至 `29.27M / 31.52M` 的同时，缓存命中率跃升至 **`96.37% / 96.77%`**，50 题总成本较 V0.1 下降 **30%–34%**（`¥12.77 → ¥8.39 / ¥8.90`），单通过题成本大降 **37%**；两轮 6 并发官方评分均实现 **0 基础设施失败、0 重试**（`v02-rerun` 耗时 516s 系 `matplotlib-25287`/`24627` 两道坏补丁分别打挂 736/726 个 P2P 用例所致）。
2. **明确定位 V0.2 仅 `50%` 通过率的直接根因（关思考 × 重型 Harness 失配）**：
   - 两轮旧 26 题均精确落在 **`12/26 (46.2%)`**，与 Week 3 Day 3 关思考组 `ablation-harness-nothink`（`12/26 = 46.2%`）一分不差（而同 Harness 开启 `thinking=enabled` 时高达 `21/26 = 80.8%`）；
   - 轨迹统计显示 V0.2-rerun 有 **`75.1%`（`1187/1581` 步）处于既无 `reasoning_content` 又无可见文字的“零思考盲调工具”状态**；失败题中 `8/25` 从未调过 `edit_file`，其余失败题平均拖到 **第 `27.2` 步**才首次改代码（对比开思考组第 `16.6` 步）；
   - 软循环恢复在 `18/50` 题触发（救回 9 题），仍有 **`9–12` 题无视恢复提示继续贪婪复读同一 `run_command`** 被硬熔断出 0 字符空补丁（100% 为 `edits=0`）。
3. **高方差与 Oracle 上限证实 Best-of-K 价值**：两轮同指纹复跑互换了 `+8 / -8`（16 题），双轮并集 Oracle 达 **`33/50（66.0%）`**，叠加 V0.1 三轮并集达 **`36/50（72.0%）`**；且 `v02-core` 首次攻克了 Week 3 硬骨头之一 **`django__django-13212`**。

### 4. V0.3 50 题单路突破（`41/50 = 82.0%`）与 `FIX-033` 验收复盘（2026-12-01）

> 配置摘要：`runs/week4/day3/v03-reasoning-20261201-194301/`（`deepseek-flash` + `--thinking enabled` + `max_steps=40` + `max_tokens=16384` + `HARNESS_KEEP_RECENT_OBSERVATIONS=0` + `--pipefail` + `--with-loop-recovery` + `--with-repomap-tool` + `--with-compaction --compaction-tokens 65000`）。

| 切片 / 指标 | 数值 | 关键对比 |
| :--- | :---: | :--- |
| **50 题官方 Pass@1** | **`41/50 (82.0%)`** | 较 V0.1 **`+17 / -0`（零退化，+34.0%）**；较 V0.2 两轮 **`+18 / -2`（+16 题）** |
| 旧 26 题 / 新 24 题 | **`20/26 (76.9%)`** / **`21/24 (87.5%)`** | 8/9 仓库 ≥ 75%（`astropy` 3/3、`xarray` 3/3、`requests` 1/1、`matplotlib`/`pytest`/`sklearn` 均 7/8，单路攻克 `pytest-10356`） |
| 稳定性与回归 | **`loop_detected=0`**、`empty=1`、**`P2P_fail=0`** | 50 题 **0 次循环告警**，`finished` 由 15 跃至 **36**，49 份非空补丁 0 回归 |
| 缓存与成本（CNY） | 缓存 **`95.76%`**（`40.88M / 42.69M`），总计 **¥14.56** | **¥0.355 / 通过题**（与 V0.2 持平，较 V0.1 降 33.3%）；输出 `1.39M` |
| 机制与耗时 | `get_repo_map`: 2/2 PASS；65K 压缩: 9 题（5 过 4 挂） | 50 题生成 `1h57m`（0 重试）、6 并发评分 **`367.4s`（0 重试，`clean_infra=[]`）** |
| **`FIX-033` 命令耗时（旧 26 题）** | **`1,799.4s`（`69.2s/题`）** vs Week 3 `3,207.7s`（`123.4s/题`） | **净降 `-43.9%`**（远超 `≥30%` 目标），`≥30s` 慢命令 `23 → 12`，命令数 `-11.0%` |

**剩余 9 道未过题精准分类（全 0 P2P 回归）**：
1. **前期轮次已过（3 题，V0.5 Best-of-3 必拿）**：`django-13401`（V0.2 两轮全过）、`django-13212`（`v02-core` 已过，V0.3 拿 `3/5` F2P）、`sympy-15875`（`v02-rerun` 已过）；单看已有轮次并集 Oracle 已达 **`44/50（88.0%）`**；
2. **单路波动（2 题，V0.4/V0.5 靶点）**：`scikit-learn-25102`、`pytest-7324`（Week 3 均攻克过，本次均触发 1 次 65K 压缩）；
3. **`sphinx` 跨文件定位短板（2 题，V0.4 Preflight 重点靶点）**：`sphinx-9229`（唯一空补丁，`edits=0`）、`sphinx-8056`（第 36 步才错改 `docfields.py`）；
4. **Week 3 遗留硬骨头（2 题，`FIX-022` Day 6 强推理模型靶点）**：`matplotlib-26466`（`0/1`）、`sympy-14248`（本次推进至 `1/2` 且 433 项 P2P 全绿）。

### 5. V0.4 Preflight Explorer 单路新高（`44/50 = 88.0%`）复盘（2026-12-02）

> 配置摘要：`runs/week4/day3/v04-preflight-20261202-090116/`（在 V0.3 基础上仅增加 `--explorer-mode preflight`）。

| 切片 / 指标 | V0.4 数值 | 相对 V0.3（`41/50`）变化 |
| :--- | :---: | :--- |
| **50 题官方 Pass@1** | **`44/50 (88.0%)`** | **`+3 / -0`（零退化净增 +6.0%）**；较 V0.1 **`+20 / -0`（+40.0%）** |
| 旧 26 题 / 新 24 题 | **`22/26 (84.6%)`** / **`22/24 (91.7%)`** | 4 仓 100% 满贯（`sklearn` 8/8、`astropy` 3/3、`xarray` 3/3、`requests` 1/1），4 仓 87.5%（`django`/`matplotlib`/`pytest`/`sympy` 均 7/8） |
| 稳定性与完成率 | **`empty=0`**、**`loop=0`**、`finished=43`、`max_steps=7` | 空补丁清零（`1→0`），`max_steps` 减半（`14→7`），50 题 0 次循环告警 |
| Explorer 报告与成本 | **50/50 合法报告**（均 `5.12` 次调用），总计 **¥1.31（¥0.026/题）** | 主 Agent `search_code` 腰斩（`215→105`，`-51.2%`），`view_file` 降 `-18.0%`，PASS 首次改码提前至第 `13.0` 步 |
| 缓存与总成本（CNY） | 缓存 **`95.26%`**，总计 **¥16.06**（**¥0.365/通过题**） | 较 V0.3 仅增 ¥1.50 即稳拿 +3 题（边际成本 ¥0.50/题）；6 并发评分 `583.2s`（0 重试、`clean_infra=[]`） |

**翻盘 3 题与剩余 6 题精准收口**：
- **V0.4 净翻盘 3 题（0 退化）**：`django__django-13401`、`scikit-learn__scikit-learn-25102`、`sympy__sympy-15875`；连未过的 `sphinx-8056`、`sphinx-9229` 也被 Explorer 精准指向了正确文件 `sphinx/ext/napoleon/docstring.py` 与 `sphinx/ext/autodoc/__init__.py`（摆脱了 V0.3 错文件/空补丁）。
- **剩余 6 题收口地图**（`V0.1..V0.4` 并集 Oracle 已达 **`45/50 = 90.0%`**）：
  - **V0.5 Best-of-3 目标（4 题）**：`django-13212`（`3/5` F2P，V0.2 曾过）、`pytest-7324`（Week 3 曾翻盘）、`sphinx-8056`（已定位正确文件，仅 1 例 P2P 失败）、`sphinx-9229`（已定位正确文件，0 回归）；
  - **Day 6 强推理模型目标（2 题，`FIX-022`）**：`matplotlib-26466`（`0/1`）、`sympy-14248`（`1/2` F2P / `0/433` P2P）。

### 6. V0.5 Best-of-3 双轨复盘（2026-12-02）

> 归档三池：`fullprefix-1`（V0.3，`41/50`）+ `fullprefix-2`（新采样 `temp=0.4`，`42/50`，缓存 `96.79%`，¥12.81）+ `preflight`（V0.4，`44/50`）；三池并集 Oracle **`45/50（90.0%）`**（旧 26 题 `22/26 = 84.6%`、新 24 题 **`23/24 = 95.8%`**）。以下为修复前审计记录，正式封板采用 `FIX-044` 重放结果。[首轮结果](../runs/week4/day5/result.json) · [重放日志](../runs/week4/day5/zero-leakage-run.log)

| 轨道 | 50 题官方 Pass@1 | 空补丁 / P2P 回归 | 采样次数 | 采样费用（CNY） | 验证耗时 | 官方评分耗时 / 重试 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| 首轮 `fixed`（含 4 题旧库 Gold 过滤，作废） | 44/50 (88.0%) | 0 / 0 | 150 | ¥43.43 | 22m 00s | 379.9s / 0 次 |
| 首轮 `early`（含 4 题旧库 Gold 过滤，作废） | 44/50 (88.0%) | 0 / 0 | 95 (-36.7%) | ¥29.98 (-31.0%) | 32m 38s (+48%) | 369.5s / 0 次 |
| **纯零泄露 `fixed`**（`FIX-044` 正式口径，35 条纯复现） | **`43/50 (86.0%)`** | **0 / 0** | 150 | ¥43.43 | 26m 25s | 482.0s / 0 次 |
| **纯零泄露 `early`**（`--early-exit` + 缓存） | **`43/50 (86.0%)`** | **0 / 0** | **102 (-32.0%)** | **¥32.08 (-26.1%)** | **28m 57s** | 593.0s / 0 次 |

**关键审计发现与待收尾清单**：
1. **零泄露重放达标且 `early` 严格等分**：[zero-leakage/result.json](../runs/week4/day5/zero-leakage/result.json) 显示纯零泄露 `fixed` 与 `early` 均得 **`43/50（86.0%）`** 且通过集合 100% 一致（`new_passes=[]`、`lost_passes=[]`），24 题第 1 路早停，后两路冗余采样直省 **`48.0%`**（省 48 次采样、省费 **¥11.34**）。
2. **明确 1 题分差根因（`44 → 43/50`）与剩余 Day 5 待收尾项（`FIX-045`~`048`）**：
   - **`FIX-044`（已 `DONE`）**：彻底切断 Gold 过滤并补齐防泄露单测（99 passed）；
   - **`FIX-045`（`IN_PROGRESS`）**：首次缓存重放的 `early` 验证耗时 `28m57s`，同次 `fixed` 为 `26m25s`，待同输入缓存开关对照；
   - **`FIX-046`（待收尾）**：将单路最强 `V0.4 preflight (44/50)` 置为第 1 路补跑一次纯零泄露重放对照；
   - **`FIX-047`（已完成）**：原顺序重放的 Napoleon 模块曾匹配为空，修复后 Windows 定向验证将 `fullprefix-2` 提至 Tier 1，Reviewer 选中该补丁；
   - **`FIX-048`（`IN_PROGRESS`）**：消融汇总已归档，待提交、双端同步和远端 CI 验证；
   - **`FIX-049`（待补测）**：为单路最强的 `V0.4 preflight` 补充 `temp=0.4` 采样（或对剩余 6 题定向补测），校验 V0.4 稳定性与 `2 preflight + 1 fullprefix` 上限。

---

## 三、Week 4 问题详情（含跨周承接说明与新增项 `FIX-037` ~ `FIX-049`）

### 跨周承接项 Week 4 最新进展索引

- **[`FIX-022`](week3-fix.md#fix-022)（`TODO` · P2）**：Week 3 最后 3 道硬骨头在 Week 4 中，`django__django-13212` 已在 `v02-core` 曾单次攻克（V0.4 仍为 F2P `3/5`），`matplotlib__matplotlib-26466`（`0/1`）与 `sympy__sympy-14248`（推进至 `1/2` 且 433 P2P 全绿）尚未被 `deepseek-flash` 攻克，按计划留待 Day 6 **`qwen3.8-reasoner` / `smart/reasoning`** 攻坚。
- **[`FIX-033`](week3-fix.md#fix-033)（`DONE` · P1）**：已在 Week 4 V0.3 旧 26 题同题集实测验收——`run_command` 累计耗时 `3,207.7s → 1,799.4s`（**-43.9%**），`≥30s` 慢命令 `23→12`，50 题 0 例 P2P 回归，正式闭环。
- **[`FIX-035`](week3-fix.md#fix-035)（`IN_PROGRESS` · P2）**：50 题归档回放确认 `early` 与 `fixed` 同为 `43/50` 且通过集合一致。总采样省 `32.0%`，估算费用省 `26.1%`，待线上成本验收。[双轨结果](../runs/week4/day5/zero-leakage/result.json)

---

### <a id="fix-037"></a>FIX-037 · 50 题 V0.1 出现循环、步数耗尽和缓存下降，待 V0.2/V0.3 分阶段验证

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Eval / Ablation | **目标阶段**：Week 4 Day 3–5
- **相关位置**：[supervise.sh](../runs/week4/v01-baseline-50/supervise.sh) · [provenance.json](../runs/week4/v01-baseline-50/provenance.json) · [result.json](../runs/week4/v01-baseline-50/result.json) · [docs/week4-plan.md](week4-plan.md)
- **现象与证据**：
  - 在 26 道 Week 3 干净旧题上，本次 V0.1 仅得 **10/26（38.5%）**（显著低于 Week 2 原始 V0.1 的 `16/26 = 61.5%` 与 Week 3 Day 3 `ablation-harness-nothink` 的 `12/26 = 46.2%`），`django` 旧 5 题 `0/5`，`matplotlib` 8 题 `8/8` 撞满 36 步；
  - 全部 50 题 `31/50` 撞满 36 步、`6/50` 在新 24 题上触发硬循环熔断并出空补丁（`astropy-12907/14508`、`xarray-4094`、`sphinx-8056/9229`、`sympy-15875`）、缓存命中率跌至 **60.5%**、单通过题成本高达 **¥0.532/题**。
- **待验证的解释**：
  1. 本轮在当前 `d68fb01` 代码（已含 Week 3 重型自审 Prompt 与 300 行 `view_file` 窗口）上叠加了旧 V0.1 参数（`KEEP_RECENT=5, MASK_THRESHOLD=600` + `thinking=disabled` + 关 `--with-loop-recovery`）；
  2. 无思考模式下模型既难以在 36 步内走完重型自审清单（致 31 题打满步数、11 题改对却没来得及 `finish`），又在 `600` 字符滑窗失忆下反复执行同一 `run_command` 撞上硬循环熔断；同时滑窗每步改写历史前缀，彻底打穿 Prompt Cache。
- **解决方案**：
  1. **消融口径透明标注**：保留 `runs/week4/v01-baseline-50` 作为 50 题起点，并在 Week 4 对比表中明确标注 **`V0.1 Settings on d68fb01 (36 steps, mask5/600, thinking=off)`**；Week 2 归档单列；
  2. **V0.2 全前缀与循环恢复（Day 3）**：保持 `thinking=disabled`，使用全前缀（`HARNESS_KEEP_RECENT_OBSERVATIONS=0`）、40 步、`--pipefail` 与 `--with-loop-recovery`，测量循环、空补丁和缓存命中率变化；
  3. **V0.3 开启深度思考 + 按需 RepoMap + 65K 安全阀（Day 3–4）**：在 V0.2 基础上显式开启 `--thinking enabled --with-repomap-tool --with-compaction --compaction-tokens 65000`，消除 `max_steps` 过载与 4 道 P2P 回归，目标恢复 **95%+ 缓存命中率、0 死循环与高 Pass@1**；
  4. **V0.5 Best-of-3 Verifier（Day 5）**：利用双门禁回归验证拦截 `django-13401` / `matplotlib-25960` / `matplotlib-24627` 类 P2P 回归补丁。
- **验收标准**：V0.1→V0.2→V0.3→V0.5 在同一锁定 50 题上完成阶段对照；V0.3 实现 `loop_detected = 0`、缓存命中率 `≥ 94%`、旧 26 题通过率恢复至 `≥ 20/26` 且 50 题总通过率较 V0.1 显著跃升。
- **当前验收记录**：
  - 2026-12-01 完成 V0.2 两轮 50 题完整生成与官方离线评分（[Run 1 评分](../runs/week4/day3/v02-core-score/summary.json) · [Run 2 评分](../runs/week4/day3/v02-rerun-20261201-173032/score/summary.json)），两轮均得 **`25/50（50.0%）`**（旧 26 题 `12/26 = 46.2%`、新 24 题 `13/24 = 54.2%`），缓存达 **`96.37% / 96.77%`**、费用降至 **`¥8.39 / ¥8.90`**；
  - 2026-12-01 完成 **V0.3** 50 题完整生成与官方离线评分（[V0.3 评分](../runs/week4/day3/v03-reasoning-20261201-194301/score/summary.json)）：单路 Pass@1 跃升至 **`41/50（82.0%）`**（旧 26 题 `20/26 = 76.9%`、新 24 题 `21/24 = 87.5%`，较 V0.1 **`+17/-0` 零退化**），`loop_detected = 0`、49 份非空补丁 0 P2P 回归、缓存 `95.76%`、费用 `¥14.56`（`¥0.355/通过题`）；
  - 2026-12-02 完成 **V0.4 Preflight Explorer** 50 题完整生成与官方离线评分，单路达到 **`44/50（88.0%）`**，较 V0.1 `+20/-0`，0 空补丁、0 循环、缓存 `95.26%`、采样费用 `¥16.06`（含 Explorer）。[V0.4 评分](../runs/week4/day3/v04-preflight-20261202-090116/score/summary.json)
  - 同日完成 V0.5 零泄露双轨重放，均为 `43/50`。V0.3 已满足本项循环、缓存及旧题通过数门槛，V0.1→V0.5 对照归档于 [FIX-048](#fix-048)。

---

### <a id="fix-038"></a>FIX-038 · 50 题远端评分发生 2 次瞬时中断，且 `run_agent_batch.py` 缺少仓库错峰调度

- **状态**：`IN_PROGRESS` | **优先级**：`P1` | **类别**：Harness / Runtime | **目标阶段**：Week 4 Day 3 / Week 5 Day 1–3
- **相关位置**：[run_agent_batch.py](../scripts/run_agent_batch.py) · [runner.py](../src/harness/eval/runner.py) · [supervisor.log](../runs/week4/v01-baseline-50/supervisor.log)
- **现象与证据**：
  - `v01-baseline-50` 官方 6 并发评分期间，`14:44` 触发 1 次 6 题内部 `-r1` 重试，`14:45–14:48` 再次瞬时中断仅出 `21/50`，依赖 `supervise.sh` 捕获非零退出码自动执行 `--resume` 才补齐剩余 7 题（最终 `24/50`，`clean_infra_failures=[]`）；
  - [generation.log](../runs/week4/v01-baseline-50/generation.log) 显示生成批跑仍按数据集原始顺序提交（5 个 `django`、5 个 `matplotlib` 扎堆同时跑），未做仓库错峰。
- **根因**：
  1. `interleave_by_repo()` 目前仅接入了 `run_swebench_eval.py` 与 `select_verified_patches.py`，尚未接入 `run_agent_batch.py`；
  2. 远端 `Mac → ECS → Win` 反向隧道在 50 题高并发短连接压力下仍偶发闪断，当前缺乏共享健康探针与统一沙箱资源池节流。
- **解决方案**：
  1. **Week 4 立即落地（轻量无破坏）**：在 `scripts/run_agent_batch.py` 调度待执行实例前接入 `interleave_by_repo()`（同仓错峰，降低多容器并发测试/编译 I/O 尖峰），并沿用 `supervise.sh` 的自动 `--resume` 兜底；
  2. **Week 5 彻底根治（见 [week5-plan.md](week5-plan.md)）**：落地 `SandboxPool`（`max_per_repo` 动态错峰 + 内存/CPU 配额账本）与 `TunnelHealthMonitor`（共享心跳探测 + `DEGRADED` 熔断 + 可选 `win_docker_tunnel.sh restart` 自动恢复）。
- **验收标准**：`run_agent_batch.py` 按仓库错峰执行（补充单测验证）；Week 5 上线后 50 题全量生成与评分零非预期人工介入。
- **当前验收记录**：生成侧按仓库交错提交待运行实例，续跑仅重试缺失或出错实例，产物仍按数据集顺序导出。回归测试覆盖这三项。远端传输稳定性与 Week 5 沙箱池、隧道熔断仍待验证。

---

### <a id="fix-039"></a>FIX-039 · 清理 Day 1 残留 `6.2 GB` 临时镜像 Tar 包并规范 `atomic_write` 文件权限

- **状态**：`DONE` | **优先级**：`P2` | **类别**：Infra / Repo | **目标阶段**：Week 4 Day 2 收口
- **相关位置**：`runs/week4/day1/matplotlib-*.official.tar` · [artifacts.py](../src/harness/eval/artifacts.py) · [swebench_verified_50.jsonl](../data/swebench_verified_50.jsonl)
- **现象与证据**：
  - `runs/week4/day1/` 总占盘 **`5.9 GB`**，几乎全部来自两个已完成导入的临时归档：`matplotlib-22865.official.tar`（`3.07 GB`）与 `matplotlib-24627.official.tar`（`3.14 GB`）；
  - `data/swebench_verified_50.jsonl` 与 `data/swebench_verified_50.sha256` 权限为 `-rw-------`（`0600`），源于 `atomic_write` 使用 `NamedTemporaryFile` 默认 `0600` 创建文件。
- **根因**：
  - 官方镜像恢复脚本保留了原始 `.tar` 文件未清理；`atomic_write()` 落盘前未按 umask 或 `0o644` 调整非敏感数据文件权限。
- **解决方案**：
  1. 确认两个 `matplotlib` 镜像已在 `win-docker` 就绪且 `controls-50.json` 已锁定后，删除 `runs/week4/day1/matplotlib-22865.official.tar` 与 `runs/week4/day1/matplotlib-24627.official.tar`，释放 `6.2 GB` 磁盘；
  2. 对 `data/swebench_verified_50.jsonl` 与 `data/swebench_verified_50.sha256` 执行 `chmod 644`（保持与 `swebench_verified_30.jsonl` 一致），并在 `src/harness/eval/artifacts.py` 的 `atomic_write()` 中统一将新文件权限设为 `0o644`（或按进程 umask 计算），补充单测。
- **验收标准**：`du -sh runs/week4/day1` 降至 `< 50 MB`；`data/swebench_verified_50.*` 权限为 `0644` 且校验和不变；`atomic_write` 单测覆盖文件权限。
- **当前验收记录**：核对两个镜像 ID 与 Gold 50/50、Empty 0/50 对照记录后，删除 6,209,360,384 字节的临时 tar。镜像恢复工具移至 `runs/week4/image-recovery-tools/`，并同步更新恢复脚本路径。Day 1 目录现占 48,560 KiB（约 49.73 MB）。数据集及校验清单均为 `0644`，SHA-256 通过复核。原子写入的新文件为 `0644`，覆盖已有文件时沿用其权限，回归测试已通过。

---

### <a id="fix-040"></a>FIX-040 · 统一批跑日志 CNY 费用显示口径并恢复 `.env.example` 推荐 `LLM_THINKING=enabled`

- **状态**：`DONE` | **优先级**：`P2` | **类别**：Eval / Billing & Config | **目标阶段**：Week 4 Day 2 收口
- **相关位置**：[run_agent_batch.py](../scripts/run_agent_batch.py) · [.env.example](../.env.example)
- **现象与证据**：
  - [generation.log](../runs/week4/v01-baseline-50/generation.log) 中每行打印 `$0.053233`（按 `LLM_USD_TO_CNY=7.2` 换算的美元数值，50 题合计 `$1.7736 × 7.2 = ¥12.77`），与项目统一 CNY 核算口径混杂，易造成误读；
  - [.env.example](../.env.example#L14) 中的默认 `LLM_THINKING` 在 Day 1 改动中被改为 `disabled`，后续跑 V0.3/V0.4 或本地 `coding-harness solve` 若遗漏显式 `--thinking enabled`，存在静默降级为关思考的风险。
- **根因**：
  - 控制台日志格式沿用早期美元占位符；实验切换期间直接修改了示例模板默认值。
- **解决方案**：
  1. 将 `.env.example` 中的 `LLM_THINKING` 恢复为项目实证最优主力配置 `enabled`（V0.1 / V0.2 消融仍由启动脚本显式传 `--thinking disabled` 覆盖，互不干扰）；
  2. 在 `scripts/run_agent_batch.py` 输出单题摘要时按 `LLM_USD_TO_CNY` 换算并直接打印 CNY（如 `¥0.3833`），与 `result.json` / `compare_harness_runs.py` 口径完全统一。
- **验收标准**：`.env.example` 默认为 `LLM_MODEL=deepseek-flash` + `LLM_THINKING=enabled` + CNY `2.0 / 0.2 / 2.0`；`run_agent_batch.py` 控制台费用日志统一显示 `¥` 且与 CNY 汇总误差 `< ¥0.01`。
- **当前验收记录**：批跑日志使用与计费配置相同的汇率换算为人民币。回归测试覆盖自定义汇率；内部预算和结果字段仍以 USD 存储。示例模板已恢复 `deepseek-flash` + `thinking=enabled` + CNY `2.0 / 0.2 / 2.0`。

---

### <a id="fix-041"></a>FIX-041 · `run_command` 缺少单条命令硬超时上限，偶发 `576s~600s` 长尾拖慢批跑墙钟

- **状态**：`TODO` | **优先级**：`P2` | **类别**：Harness / ACI | **目标阶段**：Week 5（Week 4 消融封板后合入，保持 V0.1→V0.5 单变量口径纯净）
- **相关位置**：[aci.py](../src/harness/tools/aci.py) · [config.py](../src/harness/config.py)
- **现象与证据**：
  - V0.3 中 `scikit-learn__scikit-learn-12585` 单条 `run_command` 跑满 `600.2s`（另有一条 `200.3s`）；
  - V0.4 中 `sympy__sympy-20590` 出现 `576.4s + 202.3s + 182.4s`，`sympy__sympy-15875` 连跑 `435.7s + 424.6s + 272.9s + 129.3s`，使 V0.4 全量 `run_command` 累计时间从 V0.3 的 `3,930.7s` 升至 `6,830.1s`（尽管两题均 PASS，但明显拖长 4 并发整批尾耗时）。
- **根因**：
  - `run_command` 工具当前仅拒绝 `timeout <= 0`，未对模型传入的超大 `timeout`（如 `600`）设硬上限（Hard Cap），导致模型在充裕步数下偶发跑全目录重型测试套件。
- **解决方案**：
  1. 在 `SandboxConfig` 新增可配置 `max_command_timeout_seconds`（默认 `180` 或 `240`），`aci.py` 自动 clamp 并在 observation 元信息中提示已截断上限、建议缩小测试目标；
  2. 为维持 Week 4 V0.1→V0.5 消融横向可比性，该改动排入 Week 5 与异步沙箱池一并合入并补齐单测。
- **验收标准**：`run_command(timeout=600)` 被安全 clamp 至配置硬上限，单测覆盖边界与提示文本，50 题长尾命令耗时显著收敛且不损失回归覆盖率。

---

### <a id="fix-042"></a>FIX-042 · 长跑 Shell 编排脚本运行中被原地编辑导致 Bash 偏移错读中断

- **状态**：`TODO` | **优先级**：`P2` | **类别**：Eval / Infra | **目标阶段**：Week 4 Day 5 / Week 5
- **相关位置**：[run_week4_day3.sh](../scripts/run_week4_day3.sh) · [runs/week4/day3/run.log](../runs/week4/day3/run.log)
- **现象与证据**：
  - 2026-12-01 `16:58:39` `v02-core` 官方评分正常结束后，外层脚本 `scripts/run_week4_day3.sh` 在准备启动 `v03-reasoning` 时突然报 `scripts/run_week4_day3.sh: line 93: isabled: command not found`（退出码 `127`），导致 V0.3 未自动拉起，并间接衍生了重跑目录 `v02-rerun-20261201-173032`。
- **根因**：
  - Bash 按字节偏移增量读取 `.sh` 脚本；长批跑运行期间若原地修改同一 `.sh` 文件，文件字节长度变化会使 Bash 在当前命令结束后从错位字节继续解析（把 `disabled` 截成 `isabled`）。
- **解决方案**：
  1. 长批跑入口统一采用「启动时复制冻结脚本进独立 run 目录再执行」模式（已在 `v02-rerun` / `v03` / `v04` 的 `run-v0x.sh` 实证零复发），或直接改用 Python 编排脚本（启动时整文件编译为字节码，不受运行期编辑影响）；
  2. 在 `scripts/` 运维规范中禁止原地覆盖正在执行的 `.sh` 批跑脚本。
- **验收标准**：后续 Day 5 V0.5、Day 6 跨模型批跑与 Week 5 编排入口均采用冻结快照或 Python 编排，不再发生脚本偏移中断。

---

### <a id="fix-043"></a>FIX-043 · 50 题新增仓库中 `sphinx` 仅 `1/3 (33.3%)`，成为全集唯一明显短板

- **状态**：`TODO` | **优先级**：`P2` | **类别**：Harness / Core | **目标阶段**：Week 4 Day 5–6
- **相关位置**：`runs/week4/day3/v04-preflight-20261202-090116/score/summary.json` · `sphinx-doc__sphinx-8056` · `sphinx-doc__sphinx-9229`
- **现象与证据**：
  - 在 V0.4 单路取得 **`44/50 (88.0%)`**、其余 8 个仓库全部达到 **`87.5%~100%`** 的情况下，唯独 `sphinx-doc/sphinx` 仅 **`1/3（33.3%）`**（仅过 `sphinx-9320`）；
  - **`sphinx-doc__sphinx-8056`**：V0.3 错改 `sphinx/util/docfields.py`；V0.4 经 Explorer 精准定位到正确文件 `sphinx/ext/napoleon/docstring.py`（37 步主动 `finish`），但官方 `f2p=0/1` 且触发 V0.4 全场唯一 1 例 P2P 回归（`1/40`）；
  - **`sphinx-doc__sphinx-9229`**：V0.3 撞满 40 步交空补丁；V0.4 经 Explorer 精准定位到正确文件 `sphinx/ext/autodoc/__init__.py` 并产出 781 字符补丁（0 回归），但撞满 40 步 `f2p=0/1`。
- **根因**：
  - `sphinx` 的 docstring 解析（Napoleon NumPy 参数多变量/optional 语法）与 autodoc 注解/文档优先级链路涉及多处隐式状态与测试夹具，单路 `deepseek-flash` 虽已找对文件，但在边界规则与回归收敛上仍缺一步。
- **解决方案**：
  1. **Day 5 V0.5 Best-of-3**：对 `sphinx-8056` / `sphinx-9229` 纳入多温度 `preflight` 候选，利用双门禁自动淘汰 `sphinx-8056` 的 1 项 P2P 回归候选并验证复现转绿；
  2. **Day 6 跨模型评测**：在 `glm-5.3-flash` 与 `qwen3.8-reasoner` 横向评测中重点观察两道 `sphinx` 题的通过情况与补丁差异，总结 `sphinx` 类复杂文档解析仓的共性规律并沉淀入 `docs/devlog-week4.md`。
- **验收标准**：在 V0.5 Best-of-3 与 Day 6 跨模型评测中明确 `sphinx-8056` / `sphinx-9229` 的突破方案或能力边界，力争将 `sphinx` 通过率提升至 ≥ `2/3`。
- **当前进展（2026-12-02）**：`fullprefix-2` 的 `sphinx-8056` 候选单池官方通过，首轮 V0.5 选中该补丁。正式零泄露重放选了另一候选，`sphinx` 通过数为 `1/3`。待修复模块关联，`sphinx-9229` 留待 Day 6 验证。[FIX-047](#fix-047)

---

### <a id="fix-044"></a>FIX-044 · `prepare_week4_reproducers.py` 使用官方 Gold Patch 过滤复现脚本，违反验证期严格零泄露红线

- **状态**：`DONE` | **优先级**：`P0` | **类别**：Eval / Integrity | **目标阶段**：Week 4 Day 5 收口
- **相关位置**：[复现导出](../scripts/prepare_week4_reproducers.py) · [防泄露单测](../tests/test_week4_reproducers.py) · [纯零泄露结果](../runs/week4/day5/zero-leakage/result.json) · [重放入口](../scripts/run_week4_day5.sh)
- **现象与证据**：
  - `prepare_week4_reproducers.py` 在 `author()` 仅基于 `problem_statement` 与干净基线生成复现草案后，第 `106–128` 行的 `qualify()` 读取了数据集金标准 `row["patch"]`（Gold Patch），在打上 Gold Patch 的容器中运行每个草案，并将 `4` 条在 Gold 上未通过的草案标记为 `gold_unverified`（`sympy-13372`、`sympy-13551`、`pytest-10356`、`sympy-14531`，全部源自 Week 3 旧复现库 `prior_issue_only`）从 `reproducers.json` 中剔除，仅保留 `37` 条喂给 V0.5 Verifier；
  - 注：本次 19 条新生成的 `baseline_failed` 复现脚本本身在 Gold 上 `19/19 (100%)` 全过，且 5 组 50 题 Agent 生成池（V0.1~V0.4、`fullprefix-2`）完全未接触过 `reproducers.json` 或 `row["patch"]`，**全部 Agent 补丁池 100% 零泄露有效，无需重跑 Agent**。
- **根因**：
  - 将“事后离线质量审计（用 Gold 评估复现脚本准确率）”直接耦合进了“推理期 `reproducers.json` 导出过滤条件”，使 Ground Truth 间接参与了 Verifier 输入集合的筛选。
- **实施与验证**：
  1. 默认从公开 issue 生成复现，仅导出在干净基线上明确复现问题的脚本（`baseline_failed=35`、`baseline_unverified=15`），彻底切断 `row["patch"]` 依赖；草稿检查点按公开任务字段、提示与沙箱配置隔离。
  2. 新增防泄露单测 [tests/test_week4_reproducers.py](../tests/test_week4_reproducers.py)，为 `patch`、`test_patch`、`FAIL_TO_PASS`、`PASS_TO_PASS` 设置访问保护，全仓 **99 passed, 2 subtests passed**、`ruff` 0 警告。
  3. 2026-12-02 `18:08` 完成三池归档重放。`fixed` 与 `early` 官方离线评分均为 **`43/50（86.0%）`**，通过集合一致，基础设施失败与重试均为 0。后两路省 `48/100` 次采样，折合总采样省 `48/150（32.0%）`，估算采样费省 `¥11.34`。[双轨结果](../runs/week4/day5/zero-leakage/result.json)

---

### <a id="fix-045"></a>FIX-045 · `run_best_of_k.py --early-exit` 跨阶段重复运行基线与前序候选验证，致验证耗时反慢 `+48%`

- **状态**：`IN_PROGRESS` | **优先级**：`P1` | **类别**：Eval / Best-of-K | **目标阶段**：Week 4 Day 5 收口 / Week 5
- **相关位置**：[run_best_of_k.py](../scripts/run_best_of_k.py) · [select_verified_patches.py](../scripts/select_verified_patches.py) · [runs/week4/day5/zero-leakage-run.log](../runs/week4/day5/zero-leakage-run.log)
- **现象与证据**：
  - 首轮无缓存实测：`fixed` 验证耗时 `22m 00s`，`early` 耗时 **`32m 38s`（+48%）**；
  - 纯零泄露重放的 `fixed` 为 **`26m25s`**，`early` 为 **`28m57s`**，相差 `2m32s`（约 `9.6%`）。两轮使用的复现集和早停后剩余题数均有变化，`32m38s → 28m57s` 是两次运行的观察差值。
  - `early/verification-cache/` 保存了 50 道题的 88 条唯一候选证据和 50 组基线回归记录。其中 3 道题存在多组基线测试模块。三阶段依次待验 `50 → 26 → 26` 题。
- **实施与验证**：
  1. 已落地跨阶段持久化验证缓存并通过两题三阶段单测（确认基线与候选去重、排序 100% 等价，[tests/test_best_of_k.py](../tests/test_best_of_k.py)）；
  2. **待收尾**：固定复现集、候选池、宿主资源和并发，对照缓存开关并测量容器启动、基线及候选测试耗时。评估单模块缓存前，先验证整组测试与逐模块执行的结果等价。性能目标仍为 `early` 快于同次 `fixed`，争取约 `14m`。

---

### <a id="fix-046"></a>FIX-046 · V0.5 候选池顺序倒挂（最强 `V0.4` 置底）叠加偏松复现早停假阳性

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Eval / Best-of-K | **目标阶段**：Week 4 Day 5 收口
- **相关位置**：[run_week4_day5.sh](../scripts/run_week4_day5.sh#L104) · [原顺序结果](../runs/week4/day5/zero-leakage/result.json) · [Preflight 首路结果](../runs/week4/day5/zero-leakage-preflight-first/result.json)
- **现象与证据**：
  - 首轮与原顺序纯零泄露重放均按 `V0.3 (41/50) → fullprefix-2 (42/50) → V0.4 preflight (44/50)` 顺序排布，将单路最强的 `V0.4` 置于最末；
  - 原顺序纯零泄露重放中，首路早停 24 题，官方通过 21 题，早停准确率 **`87.5%`**（3 例假阳性：`django-13212`、`sympy-15875`、`sphinx-8056`），双轨均 `43/50`，后两路省 `48.0%` 采样。[原顺序早停决策](../runs/week4/day5/zero-leakage/early/selection/decisions.json) · [原顺序评分](../runs/week4/day5/zero-leakage/early/score/summary.json)
- **根因**：
  1. 沿用了 Week 3 时 `preflight` 单路较弱的旧排布顺序，未根据 Week 4 实测（`V0.4 preflight 44/50 > V0.3 41/50`）把最强单路前置为 Candidate 1；
  2. 部分自动生成的 issue-only 复现仅覆盖主干路径未校验边界分支，使部分半成品补丁也能进入 Tier 1。
- **实施与验证**：
  1. 2026-12-02 完成 `bash scripts/run_week4_day5.sh --preflight-first` 全量纯零泄露双轨对照（`V0.4 preflight → fullprefix-2 → V0.3`，复用 35 条纯零泄露复现、已归档三池及 `FIX-047` 模块匹配；`early` 于 `21:40` 中断后在 `22:10` 由守护脚本无损续跑至 `22:45` 完成，全程 0 基础设施失败）：
     - **`fixed` 轨道**：官方 **`43/50（86.0%）`**（0 空补丁、0 P2P 回归、验证 `25m33s`、采样 150 次 / ¥43.43）；`sphinx-8056` 三候选均进入 Tier 1，Reviewer 误选 `c3`；
     - **`early` 轨道**：官方 **`44/50（88.0%）`**（**反超同次 `fixed` `+1 / -0`**，新增通过 `sympy__sympy-15875`，在首路即锁定 V0.4 正确解避开 Reviewer 误判；验证 `26m02s` 已基本持平 `fixed`）；
     - **早停精确率与省耗双升**：首路早停 25 题、真阳性 **`23/25（92.0%）`**（较原顺序 `87.5%` 提升 +4.5%，仅 2 例假阳性：`django-13212`、`sphinx-8056`），总采样 **`100/150（-33.3%）`**，后两路冗余采样整整省去 **`50.0%`**（省 50 次采样 / **¥11.34**）。
  2. 结论明确、全部验收标准达成，正式闭环 `DONE`。[Preflight 首路总结果](../runs/week4/day5/zero-leakage-preflight-first/result.json) · [运行日志](../runs/week4/day5/zero-leakage-preflight-first-run.log) · [监控日志](../runs/week4/day5/zero-leakage-preflight-first/monitor.log)

---

### <a id="fix-047"></a>FIX-047 · `sphinx-8056` 的 `napoleon` 源文件未匹配到已有回归测试模块

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Harness / Verification | **目标阶段**：Week 4 Day 5 收口 / Week 5
- **相关位置**：[selector.py](../src/harness/eval/selector.py) · [zero-leakage/fixed/selection/decisions.json](../runs/week4/day5/zero-leakage/fixed/selection/decisions.json)
- **现象与证据**：
  - 纯零泄露重放中，`fixed` 与 `early` 从首轮 `44/50` 降至 `43/50`，**唯一丢失的 1 题正是 `sphinx-doc__sphinx-8056`**；
  - `c1` 修改 `sphinx/util/docfields.py`，关联 `tests/test_util.py` 并通过双门禁，获得 Tier 1。`c2` 和 `c3` 修改 `sphinx/ext/napoleon/docstring.py`，复现均通过，回归证据均为 `status=no_existing_test_modules`、`modules=[]`、`regression_status=unverified`，获得 Tier 2。`c2` 在单池官方评分通过，`c3` 在单池官方评分有 1 项 P2P 回归。原顺序 `early` 在首路锁定了 `c1`。[筛选决策](../runs/week4/day5/zero-leakage/fixed/selection/decisions.json) · [第二路官方评分](../runs/week4/day5/fullprefix-2-score/summary.json) · [V0.4 官方评分](../runs/week4/day3/v04-preflight-20261202-090116/score/summary.json)
- **根因**：
  - 用缓存中的干净基线文件清单调用 `related_modules()`，得到空列表。清单含 `tests/test_ext_napoleon_docstring.py`，现有命名规则未匹配 `ext_napoleon_docstring` 前缀，流程在运行 pytest 前就失去回归证据。
- **实施与验证**：精确名称缺失时匹配下划线连接的包内路径，`ext/napoleon/docstring.py` 可关联 `tests/test_ext_napoleon_docstring.py`。单测覆盖精确名称优先、相邻无关模块以及辅助模块。验证缓存版本已更新以隔离旧判定。[模块匹配单测](../tests/test_selector.py)
- **影响范围**：使用原顺序重放缓存中的 50 份干净基线文件清单，对比三套归档池的旧、新模块匹配。匹配变化仅出现在 `sphinx-8056` 的 `fullprefix-2` 和 `V0.4` 候选。
- **Windows 沙箱定向验证**：干净基线、归档 `V0.4` 和 `fullprefix-2` 均在 Napoleon 模块得到 `39 passed, 2 failed`，失败项相同，命令未超时且输出完整。`V0.4` 官方评分的 P2P 失败 `test_docstrings` 在本地干净基线也失败，现有门禁按新增失败判定，因此该结果可能通过门禁。[定向验证日志](../runs/week4/day5/sphinx-matching/verification.log)
- **定向选择结果**：按 V0.4 首路顺序，三份候选均为 Tier 1，Reviewer 选中第 2 路 `fullprefix-2`。项目测试 102 项、2 项子测试和 Ruff 均通过。[定向决策](../runs/week4/day5/sphinx-matching/selection/decisions.json)
- **全量固定三路选择**：三份候选再次均为 Tier 1，Reviewer 此次选中第 3 路 `V0.3`。两次选择使用相同候选顺序；模块匹配恢复了回归证据，同层 Reviewer 仍可能给出不同选择。[全量决策](../runs/week4/day5/zero-leakage-preflight-first/fixed/selection/decisions.json)

---

### <a id="fix-048"></a>FIX-048 · Day 5 消融归档与双端发布

- **状态**：`DONE` | **优先级**：`P2` | **类别**：Repo / Git | **目标阶段**：Week 4 Day 5 收口
- **相关位置**：[Week 4 计划](week4-plan.md) · [项目计划](../plan.md) · [进展](progress.md)
- **验收进度**：50 题矩阵已归档，[FIX-037](#fix-037) 达到既定门槛。[FIX-035](week3-fix.md#fix-035) 已验证回放的通过集合等价，估算采样费用节省 `26.1%`，线上成本验收仍开放。2026-12-02 本地 Ruff 0 警告、**100 项测试与 2 项子测试全绿**及 `git diff --check` 通过，Day 5 代码/单测与文档改动按主题拆分提交并同步至 GitHub 与 Gitee。

#### 50 题 V0.1→V0.5 消融矩阵

评分使用同一锁定题集与官方离线结果。成本按每百万未缓存输入、缓存输入和输出 Token 的统一费率 `¥2 / ¥0.2 / ¥2` 重算。步数为每次采样的主 Agent 平均步数。V0.5 的步数、Token 和成本覆盖对应回放轨道计入的全部采样，复现准备、验证和 Reviewer 开销另计。

| 配置 | 官方 Pass@1 | 采样 | 平均步数 | 输入 / 缓存 / 输出 Token | 缓存率 | 采样费 | 每通过一题 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [V0.1 基线](../runs/week4/v01-baseline-50/score/summary.json) | 24/50（48%） | 50 | 31.32 | 13,489,319 / 8,155,776 / 235,930 | 60.46% | ¥12.77 | ¥0.532 |
| [V0.2 Harness Core](../runs/week4/day3/v02-core-score/summary.json) | 25/50（50%） | 50 | 30.04 | 29,271,180 / 28,207,552 / 311,867 | 96.37% | ¥8.39 | ¥0.336 |
| [V0.2 同配置复跑](../runs/week4/day3/v02-rerun-20261201-173032/score/summary.json) | 25/50（50%） | 50 | 31.62 | 31,518,240 / 30,500,352 / 381,221 | 96.77% | ¥8.90 | ¥0.356 |
| [V0.3 Reasoning + Full-Prefix](../runs/week4/day3/v03-reasoning-20261201-194301/score/summary.json) | 41/50（82%） | 50 | 30.20 | 42,692,422 / 40,883,456 / 1,385,101 | 95.76% | ¥14.56 | ¥0.355 |
| [V0.4 Preflight](../runs/week4/day3/v04-preflight-20261202-090116/score/summary.json) | 44/50（88%） | 50 | 29.34 | 45,586,901 / 43,425,792 / 1,524,033 | 95.26% | ¥16.06 | ¥0.365 |
| [V0.5 fixed](../runs/week4/day5/zero-leakage/fixed/score/summary.json) | 43/50（86%） | 150 | 30.18 | 129,633,810 / 124,334,592 / 3,980,786 | 95.91% | ¥43.43 | ¥1.010 |
| [V0.5 early（原顺序）](../runs/week4/day5/zero-leakage/early/score/summary.json) | 43/50（86%） | 102 | 31.14 | 94,193,183 / 90,131,584 / 2,966,610 | 95.69% | ¥32.08 | ¥0.746 |
| **[V0.5 early（`V0.4` 置首）](../runs/week4/day5/zero-leakage-preflight-first/early/score/summary.json)** | **44/50（88%）** | **100** | **30.82** | **93,835,329 / 89,729,408 / 2,962,768** | **95.62%** | **¥32.08** | **¥0.729** |

E1～E6 沿用已有离线归因规则。E1 为目标测试失败且提交路径与 Gold 不重合，提示可能定位偏差。E2 为补丁无法应用或编辑失败留下空补丁。E3 为明确的上下文窗口错误。E4 为目标测试仍失败且路径与 Gold 重合。E5 为目标通过但有 P2P 回归。E6 为步数耗尽或循环终止且补丁为空。V0.5 使用最终选中补丁及其归档轨迹归因。[归因规则](../scripts/report_week3_day3.py) · [单路指标聚合](../scripts/compare_harness_runs.py)

| 配置 | E1 | E2 | E3 | E4 | E5 | E6 | 失败合计 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| V0.1 | 3 | 0 | 0 | 9 | 4 | 10 | 26 |
| V0.2 Harness Core | 2 | 0 | 0 | 6 | 1 | 16 | 25 |
| V0.2 同配置复跑 | 2 | 0 | 0 | 14 | 1 | 8 | 25 |
| V0.3 | 2 | 0 | 0 | 6 | 0 | 1 | 9 |
| V0.4 | 0 | 0 | 0 | 6 | 0 | 0 | 6 |
| V0.5 fixed / early（原顺序） | 1 | 0 | 0 | 6 | 0 | 0 | 7 |
| **V0.5 early（`V0.4` 置首）** | **0** | **0** | **0** | **6** | **0** | **0** | **6** |

原顺序 V0.5 双轨通过集合一致（`43/50`）；切换为 `V0.4 preflight` 置首后，`early` 轨直接在首路锁定 `sympy-15875` 重回 **`44/50（88.0%）`**（早停精确率 `92.0%`，后两路省 `50.0%` 采样），仅 `sphinx-8056` 带入 `V0.4` 的 1 项官方 P2P 失败（详见 [FIX-046](#fix-046) / [FIX-047](#fix-047)）。

- **发布验收**：全量测试、Ruff 和 `git diff --check` 通过，Day 5 改动提交并同步双端，确认 `HEAD == origin/main == gitee/main`、工作区干净及远端 CI 通过。

---

### <a id="fix-049"></a>FIX-049 · V0.4 Preflight 补测（补充 `temp=0.4` 第二路 / 剩余 6 题定向补测与方差核验）

- **状态**：`TODO` | **优先级**：`P2` | **类别**：Eval / Ablation | **目标阶段**：Week 4 Day 5 收口 / Day 6
- **相关位置**：[v04-preflight-20261202-090116](../runs/week4/day3/v04-preflight-20261202-090116/score/summary.json) · [run_week4_day5.sh](../scripts/run_week4_day5.sh) · [week4-plan.md](week4-plan.md)
- **现象与证据**：
  - V0.4 Preflight Explorer 单路取得全项目最高 **`44/50（88.0%）`**（旧 26 题 `22/26 = 84.6%`、新 24 题 `22/24 = 91.7%`，0 空补丁、0 循环），明显强于两路 `fullprefix`（`41/50`、`42/50`）；
  - 但目前 V0.4 仅运行了单次 `temp=0.0`，尚缺同策略方差基线；同时 Day 5 V0.5 补采的是 `fullprefix-2 (temp=0.4)`（形成 `2 fullprefix + 1 preflight`），尚未验证以 **`2 preflight + 1 fullprefix`** 组成三池的真实上限与对 V0.4 剩余 6 题（`django-13212`、`matplotlib-26466`、`pytest-7324`、`sphinx-8056`、`sphinx-9229`、`sympy-14248`）的突破能力。
- **根因**：
  - Day 5 沿用 Week 3 的 `2 fullprefix + 1 preflight` 采样配方，未针对 Week 4 V0.4 单路显著领先的新实证补充 `preflight` 差异化采样。
- **解决方案（待收尾任务 #4）**：
  1. **轻量必选（联动 `FIX-046`，0 Agent 采样费）**：先用既有归档三池完成 `V0.4 preflight → fullprefix-2 → V0.3` 首路置顶重放对照；
  2. **V0.4 定向 / 全量补测（二选一按算力节奏执行）**：
     - **快速版（~20 分钟，仅 ¥2）**：对 V0.4 未过的 **6 道题** 以 `--explorer-mode preflight` + `LLM_TEMPERATURE=0.4` 做定向补测，检验多温度 `preflight` 能否攻克 `django-13212`、`pytest-7324`、`sphinx-8056`、`sphinx-9229`；
     - **完整版（~1.8 小时，~¥16）**：全量 50 题补跑 1 路 **`v04-preflight-2`（`temp=0.4`）**，既拿到 V0.4 同配置方差基线，又能组合 **`V0.4 (t=0) + V0.4 (t=0.4) + fullprefix-2 (t=0.4)`** 跑一次纯零泄露 V0.5 对照，冲击 `46~47/50（92%~94%）` Oracle。
- **验收标准**：产出 V0.4 补测官方离线评分（`--network none`、0 基础设施失败），更新三池 Oracle、V0.4 方差与 Best-of-3 选型结论。
