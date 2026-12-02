# Week 3 问题修复台账与 Day 3 复盘清单（Week 3 Fix Log）

> 更新日期：2026-11-30
> 关联文档：[总执行计划](../plan.md) · [Week 3 计划](week3-plan.md) · [项目进展](progress.md) · [全局问题台账](../fix.md)

---

## 一、Week 3 问题总览（Day 1 ~ Day 6）

| ID | 优先级 | 类别 | 状态 | 阶段 | 问题与修复摘要 |
| :--- | :---: | :--- | :---: | :---: | :--- |
| `FIX-016` | P2 | Harness / ACI | `DONE` | Day 2 | 上下文失忆修复 + 300 行阅读窗 + 系统提示词升级 + 软循环恢复；空补丁与循环熔断均降至 `0` |
| `FIX-017` | P0 | Eval / Integrity | `DONE` | Day 2 | 推理批跑改用独立 `AgentTask` 投影，切断 `test_patch` / `test_modules` 透传，实现严格零评测泄露 |
| `FIX-018` | P1 | Harness / Verification | `DONE` | Day 2 | `VerificationGate` 仅对业务源码 diff 计算验证摘要，还原测试文件/删除临时脚本后不再触发二次误拒 |
| `FIX-019` | P1 | Harness / Context | `DONE` | Day 2 | 18K 规则正则压缩 30 题实测 `10/30`（证伪）；转用非破坏性全前缀策略，缓存升至 `97.68%` 且 Pass@1 达 `22/30` |
| **`FIX-020`** | P1 | Eval / Reporting | `DONE` | Day 3 收口 | 已审计的噪声题超时单独列出，干净题中断继续阻塞验收 |
| **`FIX-021`** | P1 | Harness / Context | `DONE` | Day 4 前置 | 默认保留完整前缀，45K 时可选语义压缩，原样保留最近六轮 |
| **`FIX-022`** | P2 | Harness / Core | `TODO` | Week 4 | Day 6 Best-of-3 已攻克 `pytest-10356` 与 `pytest-7324`（达 **24/30 · 去噪 23/26 = 88.5%**）；最后 3 道隐式跨类硬骨头（`django-13212`、`matplotlib-26466`、`sympy-14248`，`deepseek-flash` 与 `glm-5.3-flash` 同档模型均未破）转入 Week 4 重型推理跨模型攻坚 |
| **`FIX-023`** | P0 | Harness / Context | `DONE` | Day 4 收口 | 语义压缩新增 6 轮冷却、旧段 25% 净缩减门禁与 65K 安全阀；`sklearn-25102` 压缩 `19→2` 次、缓存 `34.1%→84.8%`，与 `django-13794` 双双恢复 PASS |
| **`FIX-024`** | P1 | Harness / Controller | `DONE` | Day 4 收口 | 空文本零工具 `stop` 响应自动纠偏（最多 3 次）；`pytest-7324` 消除第 5 步空补丁早退（32 步正常产出补丁，缓存 94.7%） |
| **`FIX-025`** | P2 | Harness / RepoMap | `DONE` | Day 4 收口 | 强化 `get_repo_map` 基类/多子类场景引导，4 题复验中 `sklearn-25102` 主动调用并通过（触发率 1/4） |
| **`FIX-026`** | P0 | Harness / Explorer | `DONE` | Day 5 收口 | `preflight` 模式 6/6 全量触发（5/6 出报告，缓存 95.59%，Explorer 仅 ¥0.179），`hard6` 得分 `1/6`（翻盘 `pytest-10356`），门控跳过 30 题；不作单路默认项，转入 Day 6 多样化采样支路 |
| **`FIX-027`** | P1 | Harness / Verification | `DONE` | Day 5 ~ Day 6 | 整模块验证提示 + 零泄露双门禁 4 级 Verifier + LLM Diff Reviewer 全链路验收完成；`matplotlib-25960` 淘汰回归并 PASS，`preflight-all` 达 **24/30（去噪 23/26 = 88.5%）** |
| **`FIX-028`** | P1 | Eval / Infra | `DONE` | Day 5 收口 | 已卸载重复保活，脚本加完成哨兵和进程互斥，确认无残留进程 |
| **`FIX-029`** | P2 | Repo / Git | `DONE` | Day 5 收口 | Explorer、路径边界、候选验证和文档分批固化推送双端（`88d89fb`），65 项测试与 Ruff 全绿 |
| **`FIX-030`** | P1 | Harness / Explorer | `DONE` | Day 6 前置 | 报告校验失败原因回传，report-only 请求关闭深度思考，字符上限升至 6000，六题实跑 6/6 出报告 |
| **`FIX-031`** | P0 | Harness / Verification | `DONE` | Day 6 | 零泄露双门禁 + 4 级分层 + LLM Diff Reviewer 决胜器官方验收通过：`archived` **23/30（去噪 22/26）**，`preflight-all` **24/30（去噪 23/26 = 88.5%，`+2/-0`）** |
| **`FIX-032`** | P1 | Infra / Docker | `DONE` | Day 6 后 / Day 7 | Windows `.wslconfig`（`24 CPU / 19.53 GiB`）+ `.env`（`4C/4G`）已生效；6 并发 30 题全量官方复评 **22/30（去噪 21/26）、0 OOM、0 重试、0 干净题故障**，`pytest`/`sklearn`/`sympy` 单题提速 8~16%（顺带定位到按 repo 扎堆调度致 5 个 `matplotlib` 同时编译 I/O 争抢） |
| **`FIX-033`** | P1 | Harness / Prompt | `DONE` | Day 7 / Week 4 | Prompt 测试范围收紧与 `-x` 首错即停在 Week 4 V0.3（旧 26 题同题集）验收通过：`run_command` 累计耗时 `3,207.7s → 1,799.4s`（**-43.9%**），`≥30s` 慢命令 `23→12`，50 题 **0 例 P2P 回归** |
| **`FIX-034`** | P2 | Harness / Runtime | `DONE` | Day 7 / Week 5 | 每次工具调用拉起 `docker` CLI 且同轮只读工具串行执行；升级为复用常驻 Docker SDK 长连接 + 同轮只读工具线程池并发 |
| **`FIX-035`** | P2 | Eval / Best-of-K | `IN_PROGRESS` | Day 6 收口 / Week 4 | Week 4 回放双轨 `43/50`，总采样省 `32.0%`、估算采样费省 `26.1%`，待线上成本验收 |
| **`FIX-036`** | P0 | Harness / Verification | `DONE` | Day 6 收口 | 4 级分层非空兜底 + 零泄露 LLM Diff Reviewer 同 Tier 决胜器全量官方冷评验收通过：`archived` **23/30（去噪 22/26）**、`preflight-all` **24/30（去噪 23/26 = 88.5%）**，0 空补丁、0 基础设施失败、打满三池干净 Oracle |

---

## 二、Day 3 四组单因子拆因与全前缀高缓存复盘

> 统一口径：冻结 30 题集（`data/swebench_verified_30.jsonl`）、同模型 `deepseek-flash`、新版 26 题去噪审计（排除 `psf__requests-1724 / 1766 / 2317 / 2931`）、统一 CNY 费率（未缓存输入 ¥2.0 / 1M、缓存输入 ¥0.2 / 1M、输出 ¥2.0 / 1M）。

### 1. 四组实测对比矩阵

| 实验组 | 官方 Pass@1 | 去噪 26 题 Pass@1 | 输入 / 缓存 / 输出 Token | 缓存命中率 | 30 题总成本 | 单题 / 每通过 1 题 | 平均步数 | 空补丁 / 循环 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `baseline-36steps`（36 步, thinking=off） | 17/30 (56.7%) | 16/26 (61.5%) | 5.61M / 3.75M / 131.6K | 66.79% | ¥4.74 | ¥0.158 / ¥0.279 | 28.3 | 2 / 1 |
| **实验 A** `ablation-harness-nothink`（40 步, 新 Harness, thinking=off） | 13/30 (43.3%) | 12/26 (46.2%) | 14.70M / 11.86M / 173.0K | 80.69% | ¥8.40 | ¥0.280 / ¥0.646 | 33.4 | 4 / 4 |
| `boost-30`（40 步, 新 Harness + mask16, thinking=on） | 21/30 (70.0%) | 20/26 (76.9%) | 22.46M / 18.86M / 737.7K | 84.00% | ¥12.43 | ¥0.414 / ¥0.592 | 30.6 | 0 / 0 |
| **实验 B** `ablation-fullprefix`（40 步, 新 Harness + **零遮蔽**, thinking=on） | **22/30 (73.3%)** | **21/26 (80.8%)** | **27.25M / 26.61M / 714.7K** | **97.68%** | **¥8.02** | **¥0.267 / ¥0.364** | **29.9** | **0 / 0** |

### 2. E1 ~ E6 失败分布演变

| 实验组 | PASS | E1 定位偏差 | E2 补丁/编辑失败 | E3 上下文超限 | E4 验证不足/边界漏修 | E5 引入回归 | E6 空补丁/死循环 | 环境噪声 | 噪声题超时 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `baseline-36steps` | 17 | 2 | 0 | 0 | 7 | 1 | 2 | 1 | 0 |
| `ablation-harness-nothink` | 13 | 4 | 0 | 0 | 4 | 4 | 4 | 1 | 0 |
| `boost-30` | 21 | 0 | 0 | 0 | 6 | 0 | 0 | 2 | 1 (`requests-2317`) |
| `ablation-fullprefix` | **22** | **0** | **0** | **0** | 6 | 1 (`requests-1724`) | **0** | 0 | 1 (`requests-2317`) |

### 3. 核心实证结论

1. **全前缀不可变（实验 B）实现质量、缓存、成本三赢**：
   - 将 `HARNESS_KEEP_RECENT_OBSERVATIONS` 设为 `0` 关闭滑动 Observation Masking 后，未缓存输入从 `3.59M` 降至 **`0.63M`**，Prompt Cache 命中率从 `84.00%` 跃升至 **`97.68%`**；
   - 30 题总成本从 `¥12.43` 降至 **`¥8.02`（-35.5%，省 ¥4.42）**，每通过 1 题成本从 `¥0.592` 降至 **`¥0.364`（-38.5%）**；
   - 通过率进一步提升至 **22/30（去噪 21/26 = 80.8%）**（新增通过 `django-13401`、`matplotlib-25960`，仅丢 `pytest-7324`），且 **0 空补丁、0 循环、0 上下文超限（E3=0）、干净未过题全部 0 P2P 回归**。
   - **架构定论**：在 10× 缓存价差下，滑动 Observation Masking 同时破坏前缀缓存并引发长轨迹失忆，属于“双输反模式”；保持 append-only 不可变历史前缀是最优默认策略。
2. **揭示「模型推理深度 × Harness 复杂度」强交互效应（实验 A）**：
   - 新 Harness（300 行大窗 + 保留 16 条观察 + 全面排查提示词）将单任务输入膨胀 2.6×（`5.61M → 14.70M`）。关闭 `Thinking` 后快思考模型无法消化更重上下文与高要求指令：失去的 6 题中有 4 题其实目标 F2P 已通过却因过度修补引入 P2P 回归（E5 升至 4：`django-13401`、`matplotlib-25960`、`matplotlib-26342`、`pytest-10356`），另有 `django-13315` 调用 33 次 `view_file` 仅改 1 次即耗尽 40 步。
   - 同一套新 Harness 下开启 `Thinking`（实验 A → `boost-30`）带来 **`+8 题 / -0 题`（零退化）** 的压倒性正收益，一次性清零全部 E1（4→0）、E5（4→0）、E6（4→0）。
   - 更具工程价值的是：**开启 Thinking + 全前缀缓存的实验 B（¥8.02）反而比关闭 Thinking + 滑动遮蔽的实验 A（¥8.40）更便宜**，且多通过 9 题。
3. **验证 Best-of-K 理论上限**：
   - 仅取 `boost-30 ∪ ablation-fullprefix` 两次采样的 Oracle 并集，通过率已达 **`23/30（76.7%）`、去噪 `22/26（84.6%）`**，直接触达 Week 3 Day 6 目标。

---

## 三、Day 3 Review 新增待修复项详情

### <a id="fix-020"></a>FIX-020 · 报告脚本将已知外网噪声题超时误判为阻塞性「评测中断」

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Eval / Reporting | **目标阶段**：Week 3 Day 3 收口 / Day 4
- **相关位置**：[Day 3 报告生成器](../scripts/report_week3_day3.py) · [通用汇总](../scripts/compare_harness_runs.py)
- **现象与证据**：
  - Day 3 四组共 120 次评测中，26 道干净题 **100% 正常出分**、零任何基础设施异常；
  - 仅外网噪声题 `psf__requests-2317`（已在 `runs/week3/day1/controls-audit.json` 的 `external_noise_ids` 中）在 `boost-30-rescore` 与 `ablation-fullprefix-score` 中因 `httpbin.org` 挂起触发 300s `timeout`；
  - 报告脚本先判 `grade["status"] == "timeout" -> "评测中断"` 且 `update_week_plan()` 对任意「评测中断」一刀切拦截，导致日志打印 `Score interruptions remain. Kept the Day 3 acceptance boxes open.` 并返回退出码 `1`。
- **根因**：
  - 分类逻辑未结合 `external_noise_ids` 区分「干净题基础设施故障」与「已知外网噪声题网络挂起」。
- **建议修复**：
  1. 在归因脚本中对 `iid in noise` 且 `status == "timeout"` 单独归类为「外网噪声超时」（或在阻断验收前过滤 `external_noise_ids`），仅当干净题出现 `evaluation_error` / `timeout` / `missing_prediction` 时阻塞自动验收；
  2. 在通用评测汇总脚本中同样区分 `clean_infra_failures` 与 `noise_infra_failures`。
- **验收标准**：26 道干净题零基础设施失败时，报告脚本正常完成验收流且清晰标注外网噪声题状态。
- 已用原始评分重生成 Day 3 报告。Boost 和 Full-prefix 的 `requests-2317` 仍分别记录为噪声题超时，干净题没有评测中断。回归测试覆盖噪声超时和干净题缺少预测的不同验收结果。 [四组报告](../runs/week3/day3/report.md)

---

### <a id="fix-021"></a>FIX-021 · 切换默认上下文策略为「全前缀不可变」，并将 LLM Compaction 重定位为超长安全阀

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Harness / Context | **目标阶段**：Week 3 Day 4
- **相关位置**：`src/harness/config.py`（L71–L78、L103–L106）、`src/harness/context/manager.py`（L89–L116）、`.env.example`
- **现象与证据**：
  - 当前 `ContextConfig.keep_recent_observations` 默认值为 `16`（启用滑动 Masking），在 `boost-30` 上缓存命中率仅 `84.00%`、成本 `¥12.43`；
  - Day 3 实验 B 设置 `HARNESS_KEEP_RECENT_OBSERVATIONS=0` 后，缓存命中率跃升至 `97.68%`、成本降至 `¥8.02`（-35.5%）、去噪 Pass@1 升至 `21/26（80.8%）`，且 40 步内零上下文超限（`E3 = 0`）。
- **根因**：
  - 早期默认参数面向无缓存/小窗口模型设计，在支持 10× 前缀缓存的现代网关上会主动触发重复的 KV Cache 失效。
- **建议修复**：
  1. 将默认 `keep_recent_observations`（或独立开关）调整为 `0`（默认保留完整不可变前缀），同时保留 `HARNESS_KEEP_RECENT_OBSERVATIONS > 0` 兼容历史消融复现；
  2. Day 4 的 LLM 语义级 Compaction 默认阈值设为安全高水位（如 `45,000 ~ 60,000` 估算 Token），仅在极端超长轨迹逼近窗口上限时作为兜底触发，平时绝不打断 `97.7%` 前缀缓存，并保留最近 6 轮原始消息。
- **验收标准**：默认配置下前缀 100% 不可变，单测覆盖 `keep=0` 全前缀路径与超长轨迹 LLM 语义压缩兜底路径。
- 默认窗口为 0，正值可复现历史遮蔽实验。可选语义压缩默认 45K，正式校验四段结构、保留最近六轮，并将摘要请求用量计入总成本。实测网关返回了四段摘要，单测覆盖摘要失败时保留整段历史。

---

### <a id="fix-022"></a>FIX-022 · 剩余干净硬骨头与单次采样波动的定向攻关

- **状态**：`TODO` | **优先级**：`P2` | **类别**：Harness / Core | **目标阶段**：Week 3 Day 4 ~ Day 6 → Week 4 Day 6–7
- **相关位置**：`src/harness/repomap/mapper.py`、`src/harness/agent/explorer.py`、`src/harness/eval/selector.py`
- **现象与证据**：
  - Week 3 Day 3 `ablation-fullprefix` 留下的 5 道干净未过题（全 0 P2P 回归）中：
    - **已攻克 2 题（Week 3 Day 6 Best-of-3 `preflight-all-llm-review` 达 `24/30 · 去噪 23/26 = 88.5%`）**：
      - `pytest-dev__pytest-10356`（Day 4 `repomap-tool`、Day 5 `preflight`、Day 6 Best-of-3 与 Week 4 V0.3/V0.4 均已稳定通过）；
      - `pytest-dev__pytest-7324`（Day 6 `preflight-all-llm-review` 翻盘通过，Week 4 V0.4 单路未过留待 V0.5 复收）。
    - **收敛至最后 3 道跨类/旧基线硬骨头（`deepseek-flash` 与 `glm-5.3-flash` 同档模型在 Week 3 多轮均未稳定攻克）**：
      1. `django__django-13212`（常规 F2P `3/5` — 隐式跨 `django/forms/fields.py` 多字段校验器遗漏；注：Week 4 `v02-core` 曾单次攻克，证明在能力边界内）
      2. `matplotlib__matplotlib-26466`（F2P `0/1` — 隐式兄弟类 `OffsetFrom.__init__` 坐标拷贝生命周期边界遗漏）
      3. `sympy__sympy-14248`（Week 4 V0.3/V0.4 已推进至 F2P `1/2` 且 `0/433` P2P 回归 — 存在旧基线 `test_MatrixElement_printing` 断言冲突与多 printer 边界）
- **根因**：
  - 剩余 3 道硬骨头均为**未在 issue 文本显式点名的隐式兄弟类/多子类需求或旧基线测试冲突**（E4），需要更深层的跨模块代码推理能力而非单纯提示词微调。
- **建议修复**：
  1. **Week 3 Day 4–6（已完成）**：按需 `get_repo_map` + 只读 `Explorer` + `Best-of-3` 双门禁与 LLM Diff Reviewer 已吃掉单次采样波动并攻克 `pytest-10356` / `pytest-7324`；
  2. **Week 4 Day 6–7（进行中）**：在严格零泄露口径下，使用重型推理模型 **`qwen3.8-reasoner`** 与 **`smart/reasoning`** 对最后 3 道硬骨头做定向跨模型攻坚，并结合异构模型 Best-of-3 评估突破上限。
- **验收标准**：Week 3 已达成 30 题 `24/30 (80.0%)` / 去噪 `23/26 (88.5%)`；Week 4 Day 6–7 产出重型推理模型对 3 道硬骨头的零泄露实测结果与最终能力边界定论。

---

## 四、Day 4 实测复盘与新增待修项（`FIX-023` ~ `FIX-025`）

> 统一口径：冻结 30 题集、`deepseek-flash`、`--max-steps 40 --thinking enabled --pipefail --with-loop-recovery`、全前缀不可变基线（`ablation-fullprefix`）、新版 26 题去噪审计与统一 CNY 费率（¥2 / ¥0.2 / ¥2）。

| 实验组 | 30 题 Pass@1 | 26 题去噪 | 相对全前缀基线 | 缓存命中率 | 30 题费用 | 空补丁 / 循环 | 关键观察 |
| :--- | ---: | ---: | :---: | ---: | ---: | ---: | :--- |
| `ablation-fullprefix`（基线） | 22/30 (73.3%) | 21/26 (80.8%) | 基准 | 97.68% | ¥8.02 | 0 / 0 | 最佳基线 |
| `day4-repomap-tool`（按需工具） | **22/30 (73.3%)** | **21/26 (80.8%)** | +1 (`pytest-10356`) / -1 (`django-13401`) | 94.79% | ¥10.58 | 1 / 0 | 无负收益且攻克硬骨头 `pytest-10356`，但 `get_repo_map` 仅调 1 次；`pytest-7324` 第 5 步空响应早退 |
| `day4-semantic-compaction`（45K 语义压缩） | 19/30 (63.3%) | 18/26 (69.2%) | +0 / -3 (`django-13401/13794`, `sklearn-25102`) | 87.07% | ¥10.96 | 0 / 0 | 11 题触发 30 次压缩，其中 `sklearn-25102` 单独抖动 19 次打穿缓存（34.1%） |

### <a id="fix-023"></a>FIX-023 · 语义压缩缺少步数冷却与净缩减门禁，引发连续 19 步压缩抖动

- **状态**：`DONE` | **优先级**：`P0` | **类别**：Harness / Context | **目标阶段**：Week 3 Day 4 收口
- **相关位置**：`src/harness/context/manager.py`（L127–L135、L178–L205）、`src/harness/config.py`
- **现象与证据**：
  - `runs/week3/day4-semantic-compaction` 中 30 题共触发 30 次压缩，其中 **`scikit-learn__scikit-learn-25102` 单独触发 19 次**（第 11~28 步每步连续压缩 + 第 34 步），第 13 步甚至 `53,295 → 53,034`（仅省 261 Token 却打穿 KV Cache），使其缓存命中率跌至 **34.1%**、消耗 1.64M Token 并从 PASS 退化为 `max_steps` FAIL。
  - `django__django-13794` 在 45.6K 时被压缩 1 次后退化为 `max_steps` FAIL（在全前缀基线未压缩时顺利通过）。
- **根因**：
  1. `should_compact()` 仅检查 `history_size >= self._last_compaction_size + 512`（~128 Token），无轮次冷却；当保留的最近 6 轮本身已接近/超过 45K 时，每新增一步都会立即再次触发压缩。
  2. `compact()` 仅检查 `compacted < original`（省 1 字节即接受），没有对被压缩旧历史段要求显著缩减比例。
  3. 45K 默认阈值对于 128K 上下文的全前缀模式偏低，过早打断原本可高缓存通过的任务。
- **建议修复**：
  1. 在 `ContextManager` 增加**轮次冷却**（距上次压缩或推迟至少新增 `RETAINED_TURNS` = 6 轮 assistant 对话后才允许再次触发）与**显著增长门禁**（较 `_last_compaction_size` 增长 `max(512, threshold_bytes // 8)` 字节）；
  2. 在 `should_compact()` 与 `compact()` 中均要求**旧历史段净缩减 ≥ 25%**（且至少缩减 `512` 字节），收益不足时直接推迟并保护 KV Cache；
  3. 默认安全阀 `compaction_trigger_tokens` 提至 `65_000`（作为真正超长兜底安全阀）。
- **验收标准**：单测覆盖「高占空保留 6 轮不连续抖动」与「净缩减不足自动推迟」；远端重跑 `scikit-learn-25102` 与 `django-13794` 消除连环压缩并恢复高缓存与通过状态。
- **实施与验证**：已落地 6 轮冷却、旧段 25% 缩减门禁与 65K 默认安全阀；`day4-fix-recheck` 中 `scikit-learn-25102` 压缩 `19→2` 次、缓存 `34.1%→84.8%` 且与 `django-13794` 双双恢复 PASS（详见下方 Day 4 复验表）。

---

### <a id="fix-024"></a>FIX-024 · `finish_reason="stop"` 且空内容/无工具调用导致静默空补丁早退

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Harness / Controller | **目标阶段**：Week 3 Day 4 收口
- **相关位置**：`src/harness/agent/controller.py`（L165–L195）
- **现象与证据**：
  - `runs/week3/day4-repomap-tool/trajectories/pytest-dev__pytest-7324.jsonl` 第 5 步，模型返回 `{'content': '', 'tool_calls': [], 'finish_reason': 'stop'}`，`AgentController` 直接标记 `status="finished"` 退出，留下 0 字符空补丁（浪费剩余 35 步）。
- **根因**：
  - 此前仅对 `finish_reason == "length"` 做了空工具调用纠偏，未覆盖 thinking 模型偶发输出「纯空文本 + 空工具调用 + `finish_reason="stop"`」的异常响应。
- **建议修复**：
  1. 当 `not response.tool_calls` 且 `not response.content.strip()` 时（无论 `finish_reason` 为 `length` 还是 `stop`），向模型注入明确纠偏提示要求立刻输出工具调用或显式调用 `finish`（设连续空响应上限如 3 次防死循环）；
  2. 补充单元测试覆盖 `content=""` + `tool_calls=[]` + `finish_reason="stop"` 自动恢复。
- **验收标准**：空文本零工具调用不再静默终止任务；远端重跑 `pytest-7324` 正常走完修复与验证流程。
- **实施与验证**：已在 `AgentController` 补齐 `stop`/`length` 空响应统一纠偏（上限 3 次）与回归单测；`day4-fix-recheck` 中 `pytest-7324` 彻底消除第 5 步空补丁早退（正常执行 32 步并输出补丁，缓存 `94.7%`）。

---

### <a id="fix-025"></a>FIX-025 · 按需 `get_repo_map` 调用率过低（1/30），需强化跨文件场景触发引导

- **状态**：`DONE` | **优先级**：`P2` | **类别**：Harness / RepoMap | **目标阶段**：Week 3 Day 4 收口
- **相关位置**：`src/harness/agent/controller.py`（L50–L53）、`src/harness/tools/aci.py`（L394–L403）
- **现象与证据**：
  - `day4-repomap-tool` 全量 30 题中仅 `psf__requests-6028` 调用了 1 次 `get_repo_map`（其余 29 题均未调用），未能对多子类遗漏型硬骨头（`django-13212`、`sympy-14248`、`matplotlib-26466`）产生覆盖。
- **根因**：
  - 工具说明与系统提示词仅笼统提及“可按需调用 `get_repo_map`”，未明确指出修改基类/共享函数或排查多子类时的具体触发条件，模型默认沿用 `search_code` 惯性。
- **建议修复**：
  1. 保留 `"get_repo_map on demand"` 关键词并补充明确触发时机：修改基类、共享工具函数或排查多子类/多模块边界前，优先调用 `get_repo_map(focus_files=[...], query=...)` 枚举兄弟实现与跨文件引用。
- **验收标准**：单测全绿，且在多子类难例重测中模型能按需调用 `get_repo_map`。
- **实施与验证**：强化提示后在 `day4-fix-recheck` 4 题复验中 `scikit-learn-25102` 主动调用 1 次并通过（触发率 `1/4`）；Week 4 V0.3 50 题中 2 次调用 `2/2` 全过、零负收益。

### Day 4 修复实测验收结果（`runs/week3/day4-fix-recheck`）

在远端 `win-docker` 联合启用 `--with-repomap-tool --with-compaction --thinking enabled --pipefail --with-loop-recovery`（57/57 单测与 Ruff 全绿）对 4 道目标题复验：

| 实例 | 修复前（Day 4） | 修复后（`day4-fix-recheck`） | 关键变化 |
| :--- | :--- | :--- | :--- |
| `scikit-learn__scikit-learn-25102` | `unresolved`（19 次压缩，缓存 34.1%） | **`resolved`（F2P 2/2, P2P_fail=0）** | 压缩降至 **2 次**（`70.4K→37.4K`, `89.2K→22.5K`）+ 1 次优雅 defer，缓存升至 **84.8%**（+50.7%），主动调用 `get_repo_map` 1 次 |
| `django__django-13794` | `unresolved`（45.6K 被误压缩，缓存 89.1%） | **`resolved`（F2P 3/3, P2P_fail=0）** | 0 次误压缩，缓存升至 **95.9%**，费用 ¥0.282 |
| `pytest-dev__pytest-7324` | `empty_patch`（第 5 步空响应早退） | `unresolved`（F2P 1/3, P2P_fail=0） | 消除第 5 步静默早退，完整执行 32 步产出 549 字符补丁，缓存 **94.7%** |
| `django__django-13212` | `unresolved`（F2P 3/5） | `unresolved`（F2P 3/5, P2P_fail=0） | 缓存 **95.6%**、0 误压缩，仍属多 validator 遗漏（归入 Day 5 Explorer / Day 6 Best-of-3） |

证据：[4 题复验批跑](../runs/week3/day4-fix-recheck/results.jsonl) · [官方评分](../runs/week3/day4-fix-recheck-score/summary.json)

---

## 五、Day 5 实测复盘与新增待修项（`FIX-026` ~ `FIX-031`）

> 统一口径：冻结 30 题集、`deepseek-flash`、`--max-steps 40 --thinking enabled --pipefail --with-loop-recovery`、新版 26 题去噪审计与统一 CNY 费率（¥2 / ¥0.2 / ¥2）。

### 1. 代码完成度与实验结果评价

- **代码实现质量**：新增 [src/harness/agent/explorer.py](../src/harness/agent/explorer.py)（只读 3 工具白名单、独立上下文、8 步上限、JSON 报告路径/行号强校验、事件流与父任务费用熔断联动）、[src/harness/eval/selector.py](../src/harness/eval/selector.py)（零泄露独立 worktree 候选回归筛选器）、[scripts/select_verified_patches.py](../scripts/select_verified_patches.py)、[scripts/run_week3_day5.sh](../scripts/run_week3_day5.sh) 及路径穿越防护；全套测试增至 **65/65 通过（+2 subtests）**、`ruff` **0 告警**，工作区干净并同步双端（`88d89fb`）。
- **两轮实验结果汇总**：

| 实验组 | 通过率 | 26 题去噪 | Explorer 触发 | 缓存命中率 | 总费用 | 空补丁 / 循环 | 关键观察 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `ablation-fullprefix`（基线） | 22/30 (73.3%) | 21/26 (80.8%) | 0 | 97.68% | ¥8.02 | 0 / 0 | 基准 |
| `day5/explorer-30`（`tool` 初版） | 22/30 (73.3%) | 21/26 (80.8%) | **0/30 题** | 94.92% | ¥9.22 | 0 / 0 | 零触发空转消融（+`pytest-7324`, -`matplotlib-25960`） |
| `day5/hard6`（旧 6 题定向） | 1/6 (16.7%) | — | **0/6 题** | — | — | 0 / 0 | 仅 `django-13401` 通过；`matplotlib-25960`（P2P 挂 7）与 `sympy-14248`（P2P 挂 1）均死于回归 |
| **`day5/preflight-v3-hard6`**（前置触发） | **1/6 (16.7%)** | — | **6/6 启动（5/6 出报告）** | **95.59%** | **¥3.792**（Explorer 仅 ¥0.179） | 0 / 0 | 翻盘 `pytest-10356` PASS、`sympy-14248` P2P 归零；`django-13401` 回退、`django-13212` Explorer 报告超长重试超时（`FIX-030`）；门控脚本正确跳过 30 题浪费 |
| **`day5/regression-selector-native`**（2 回归题筛选） | **1/2 (50.0%)** | — | — | — | — | — | **`matplotlib-25960` 淘汰 7 项回归并官方 PASS**；`sympy-14248` 淘汰 2 个回归候选，但选中仅改 `str.py` 的半成品候选 3（P2P 0 失败、F2P 0/2，暴露 `FIX-031`） |

### <a id="fix-026"></a>FIX-026 · `explore_codebase` 在 30 题中触发率为 `0/30`（空转消融）

- **状态**：`DONE` | **优先级**：`P0` | **类别**：Harness / Explorer | **目标阶段**：Week 3 Day 5 收口
- **相关位置**：`src/harness/agent/explorer.py`（L75–L205）、`src/harness/agent/controller.py`（L45–L195）、`scripts/run_agent_batch.py`、`runs/week3/day5/revalidate-preflight.sh`
- **现象与证据**：
  - `runs/week3/day5/comparison.json` 显示 `explorer_calls=0`、`explorer_steps=0`、`explorer_reports=0`；扫描 30 条轨迹文件 `explore_codebase` 出现次数为 `0/30`。
  - 额外注册 `explore_codebase` 工具却从未被调用，反使缓存命中率从 `97.68%` 略降至 `94.92%`、费用从 `¥8.02` 增至 `¥9.22`。
- **根因**：
  1. 主 Agent 自身已具备 `search_code` + 300 行 `view_file` + 全前缀记忆，且 `DEFAULT_SYSTEM_PROMPT` 第 2 条明确引导直接并行调用 `search_code`/`view_file`，文末一句软提示无法改变模型工具选择习惯；
  2. `Explorer.__init__` 向 `build_default_tool_registry` 传入了空的 `repo_map_query=""`，未能把父任务问题描述作为子 Agent `get_repo_map` 的默认种子。
- **已落地修复与实测结论**：
  1. 已实现 `--explorer-mode preflight|tool`，并把父任务描述透传为 `repo_map_query` 种子；新增独立 report-only JSON 汇总请求解决网关伪工具文本问题（`b3ca305`）。
  2. `preflight-v3-hard6`（20:25 ~ 21:00）实测确认 **6/6 全量触发**（5/6 成功产出含 7~10 个符号的结构化报告，Explorer 仅耗 ¥0.179，整体缓存 **95.59%**）。
  3. 官方评分结果 **1/6（16.7%）**：`pytest-dev__pytest-10356` 翻盘 PASS、`sympy__sympy-14248` P2P 回归清零，但 `django-13401` 回退、`matplotlib-25960` 仍有 5 项 P2P 回归、`django-13212` 触发 `FIX-030` 超时。门控脚本 [revalidate-preflight.sh](../runs/week3/day5/revalidate-preflight.sh) 按预案跳过 30 题复跑，避免无谓消耗。
  4. **架构定论**：当前剩余难例的主瓶颈已不在“找不到文件”，而在**多分支遗漏与 P2P 回归控制**。Explorer 不作为单路默认必开项，保留 `preflight` 能力作为 **Day 6 Best-of-3 的差异化采样支路**（1 路 `preflight` + 2 路 `fullprefix`，提升候选多样性）。
  - 证据：[preflight-v3 日志](../runs/week3/day5/preflight-v3.log) · [preflight-v3 官方评分](../runs/week3/day5/preflight-v3-hard6-score/summary.json)

---

### <a id="fix-027"></a>FIX-027 · `matplotlib-25960` 与 `sympy-14248` 目标 F2P 全过却死于 P2P 回归

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Harness / Verification | **目标阶段**：Week 3 Day 5 ~ Day 6
- **相关位置**：`runs/week3/day5/hard6-score/summary.json`、`src/harness/context/manager.py`、`src/harness/eval/selector.py`（Day 6 待建）
- **现象与证据**：
  - `day5/hard6-score` 中：`matplotlib__matplotlib-25960` 目标 F2P **1/1 全过**，但 **7 个 P2P 回归失败**；`sympy__sympy-14248` 目标 F2P **2/2 全过**，但 **1 个 P2P 回归失败**。
  - 加上 Day 3/4 数据，剩余干净硬骨头已收敛为两类：① **多点遗漏**（`django-13212` F2P 3/5、`matplotlib-26466`、`pytest-10356`）；② **修对但引入回归**（`matplotlib-25960`、`sympy-14248`）。
- **根因**：
  - 模型在验证阶段常仅运行单个复现脚本或 `-k` 单用例，未运行修改文件对应测试模块的完整套件，导致隐性 P2P 回归漏网。
- **建议修复**：
  1. 在系统提示词验证规则中明确要求：提交前除跑通目标复现外，**必须运行被修改文件对应的完整既有测试模块**（禁止只跑单个 `-k` 用例即提交）；
  2. 在 Day 6 的 **Best-of-3 + 独立 Sandbox Verifier** 中，把「修改文件关联模块的既有测试零回归」作为核心硬筛选条件，自动淘汰引入 P2P 回归的候选补丁。
- **验收标准**：`matplotlib-25960`、`sympy-14248` 回归清零并转化为官方 PASS，30 题冲击 ≥ 23/30（去噪 ≥ 22/26 = 84.6%）。
- 提示要求先确认复现，再按改动源码运行完整相关既有模块。候选筛选在两个独立工作树中比较补丁前后的模块失败清单。筛选阶段只读取仓库内代码和测试。真实 Matplotlib 旧候选因 7 项新增失败被淘汰，选出的替代补丁通过官方评分。SymPy 原生模块筛选淘汰了两个回归候选，替代补丁的官方 P2P 失败归零，两个目标用例仍失败。 [候选筛选](../scripts/select_verified_patches.py) · [筛选明细](../runs/week3/day5/regression-selector-native/decisions.json) · [官方复评](../runs/week3/day5/regression-selector-native-score/summary.json)

---

### <a id="fix-028"></a>FIX-028 · `runs/week3/day5/run.sh` 完成后仍持续循环重启

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Eval / Infra | **目标阶段**：Week 3 Day 5 收口
- **相关位置**：`runs/week3/day5/run.sh`、`runs/week3/day5/run.log`
- **现象与证据**：
  - `runs/week3/day5/run.log` 显示 `19:35:21` 已完成全量评分与对比，随后在 `19:35:31`、`19:35:46`、`19:35:51`、`19:36:02`、`19:36:12` 每 ~10 秒反复重启执行 `--resume`。
- **根因**：
  - 外层保活机制（如 `launchd` / 守护循环）在脚本正常退出 `0` 后仍在不断重拉，且脚本自身无完成哨兵文件拦截。
- **建议修复**：
  1. 排查并卸载/停止针对 `runs/week3/day5/run.sh` 的重复保活任务；
  2. 后续长跑脚本统一写入 `$day/.done` 完成哨兵与 `flock`/PID 互斥检查，已完成的批跑不再重复拉起。
- **验收标准**：`ps aux | grep day5` 无残留进程，`run.log` 不再持续增长。
- 已卸载 `local.coding-harness.week3-day5` 的重复保活。完成批次设置了 `.done`。新入口用系统文件锁避免并发重复执行。已有进程持锁或批次已完成时，入口在读取环境配置前静默退出。原日志大小保持不变。 [可复用入口](../scripts/run_week3_day5.sh)

---

### <a id="fix-029"></a>FIX-029 · 收口并提交 Day 5 Explorer 代码、容器路径安全加固与 60 项测试

- **状态**：`DONE` | **优先级**：`P2` | **类别**：Repo / Git | **目标阶段**：Week 3 Day 5 收口
- **相关位置**：`src/harness/agent/explorer.py`、`tests/test_explorer.py`、`src/harness/runtime/docker.py`、`src/harness/runtime/local.py` 及相关修改文件（共 11 个文件）
- **现象与证据**：
  - Day 5 完成 Explorer 子 Agent、路径穿越防护、候选回归筛选器与 60+ 项单元测试后，11 个代码与文档文件停留在本地未提交工作区，且尚未同步至 GitHub 与 Gitee。
- **根因**：
  - 等待 `FIX-026`（真实前置触发验证）与 `FIX-028`（卸载重复保活脚本）闭环后统一按主题拆分提交，避免未验证代码直接入库。
- **建议修复**：
  - 完成 `FIX-026`（Explorer 真正触发实测）与 `FIX-028`（停掉重复循环脚本）后，全量跑通 `pytest -v && ruff check src tests scripts && git diff --check`，按代码与文档拆分 Commit 推送双端。
- **验收标准**：工作区干净，GitHub 与 Gitee 同步到最新 Day 5 里程碑。
- **实施与验证**：提交 `b3ca305` 与 `88d89fb` 固化了 Explorer、路径边界、候选筛选和任务入口并推送双端，65 项测试、Ruff 和 `git diff --check` 全绿。

---

### <a id="fix-030"></a>FIX-030 · `Explorer` 报告校验失败重试时未回传错误原因，致 `django-13212` 耗尽思考预算超时

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Harness / Explorer | **目标阶段**：Week 3 Day 6 前置
- **相关位置**：`src/harness/agent/explorer.py`（L49–L104、L150–L177）、`runs/week3/day5/preflight-v3-hard6/trajectories/django__django-13212.jsonl`
- **现象与证据**：
  - `preflight-v3-hard6` 中 `django__django-13212` 的 Explorer 在前 4 步（耗时 53s）顺利完成 8 次读取，并在第 5 步（`12:27:29Z`）已输出完整合法 JSON，仅因长度 **5020 字符** 超过 `_report()` 的 `4000` 硬上限而被拒；
  - 随后第 6 步重试空转 **121 秒**（`12:27:29Z → 12:29:30Z`），消耗近 16K reasoning token（`finish_reason="length"`, `content=""`），触发 `Explorer reached its elapsed time budget between requests.`，单次 Explorer 费用飙升至 `¥0.069`（其余 5 题仅 `¥0.019 ~ ¥0.026`）。
- **根因**：
  1. `explore()` 捕获 `_report()` 抛出的 `ValueError` 后仅设置 `report_only = True` 并 `continue`，下一轮调用 `self.report_messages(context)` 重建消息时**完全没有附带上一次校验失败的具体错误信息**（模型根本不知道需要缩短字数）；
  2. report-only 阶段复用父级 `thinking="enabled"` + `max_tokens=16384`，在缺乏失败反馈下容易陷入长思考截断；且 `4000` 字符硬阈值对涉及多个子类/验证器的跨文件问题（如 `django-13212`）略偏紧。
- **建议修复**：
  1. 在 `report_messages(context, rejection_reason: str | None = None)` 中注入上次校验失败的明确提示（例如 `Previous JSON draft was rejected: Report exceeds 4000 characters. Compress summaries and keep only the highest-signal symbols.`）；
  2. 将 `_report()` 字符上限放宽至 `6000`（或对超长合法 JSON 做确定性字段裁剪兜底，优先保留全部 `root_cause_candidates` 与前 N 条 `related_symbols`），避免浪费整轮重试；
  3. 补充单元测试覆盖「首轮报告超长被拒 → 次轮收到具体拒绝原因并压缩后一次通过」。
- **验收标准**：`Explorer` 在报告超限或 Schema 报错时次轮必带明确反馈，不再出现盲目长思考超时，6 题 `preflight` 报告成功率达到 `6/6`。

- **实现与验证**：字符上限 6000。超长、JSON 截断和结构错误会在下一轮报告请求中附上具体原因。报告请求关闭深度思考，输出最多 4096 token。历史六题报告回放 6/6 通过，包含原先被拒的 5020 字符 Django 报告。 同一六题的线上 Explorer 复跑也全部产出有效报告（6/6）。

---

### <a id="fix-031"></a>FIX-031 · 零回归筛选器单独使用会误选“局部改动、零回归但未修复问题”的半成品补丁

- **状态**：`DONE` | **优先级**：`P0` | **类别**：Harness / Verification | **目标阶段**：Week 3 Day 6（Best-of-3 Sandbox Verifier）
- **相关位置**：`src/harness/eval/selector.py`（L91–L129）、`scripts/select_verified_patches.py`、`runs/week3/day5/regression-selector-native/decisions.json`、`runs/week3/day5/regression-selector-native-score/summary.json`
- **现象与证据**：
  - 在 `regression-selector-native` 2 题实测中：
    - `matplotlib__matplotlib-25960`：准确识别候选 1 在 `test_figure.py` 引入的 7 项回归并淘汰，选出候选 3 后官方评分 **PASS（F2P 1/1, P2P 0 fail）**；
    - `sympy__sympy-14248`：准确淘汰引入 `test_MatrixElement_printing` 回归的候选 1 与候选 2，但最终选中的候选 3 在官方评分为 **`unresolved`（F2P 0/2, P2P 0 fail）**。
  - 核查 [runs/week3/day5/regression-selector-native/predictions.jsonl](../runs/week3/day5/regression-selector-native/predictions.jsonl) 发现：候选 3 **仅修改了 `sympy/printing/str.py`**（完全漏改 `pretty.py` 与 `latex.py`，且改动逻辑本身未修对），因此 `related_modules` 只运行了 `test_str.py`，既有测试自然 0 回归，被判定为 `"verified"`。
- **根因**：
  - 仅凭「改动源码关联的既有模块零回归（`after - before == ∅`）」只能拦截**破坏既有功能**的补丁（必要条件），无法验证补丁**确实修复了目标问题**（充分条件），在多候选排序中会系统性偏爱改动范围更窄、甚至漏改核心文件的半成品补丁。
- **建议修复（Week 3 Day 6 核心架构）**：
  - 将 Day 6 的 **Best-of-3 + 零泄露 Sandbox Verifier** 升级为**双门控排序管线**（严格零评测泄露，仅基于 `problem_statement` 与仓内代码）：
    1. **第一门（已有，硬淘汰）**：保留 [selector.py](../src/harness/eval/selector.py) 的独立 worktree 既有模块零回归检查（`after - before == ∅`），过滤掉所有引入 P2P 回归的候选（已在 `matplotlib-25960` 与 `sympy-14248` 验证有效）；
    2. **第二门（新增，正向修复验证）**：独立生成/提取**零泄露复现测试（Fail-on-Base → Pass-on-Patch）**——先在干净基线 worktree 验证该复现脚本确实失败（排除假阳性），再逐个在各候选补丁 worktree 上运行，按「复现通过数 > 既有测试零回归 > 多候选补丁覆盖一致性/评审打分」排序选优；
    3. **候选多样性策略**：Best-of-3 采用 `2 路 fullprefix` + `1 路 preflight Explorer`（已实证可翻盘 `pytest-10356`），最大化候选池的真实解覆盖率。
- **验收标准**：在 `sympy-14248`、`matplotlib-25960` 等硬骨头与 30 题全量 Best-of-3 评测中，双门控 Verifier 既拦截 P2P 回归、又拒绝未通过复现验证的半成品补丁，推动 30 题 Pass@1 突破 `22/30`（目标 ≥ `24/30`，去噪 ≥ `23/26`）。

- **实施与验证**：同一份独立复现在干净基线上必须明确失败，在零回归候选上必须全部通过；两题先导复验中 Matplotlib 拦下 7 项回归并选中正确候选，SymPy 拦下 2 个回归并拒绝半成品候选。随后结合 `FIX-036` 升级为 4 级分层非空排序 + 零泄露 LLM Diff Reviewer 同 Tier 决胜器，完成 30 题全量 6 并发官方冷评：`archived-llm-review` 达 **`23/30（76.7%）` / 去噪 `22/26（84.6%）`**，`preflight-all-llm-review` 达 **`24/30（80.0%）` / 去噪 `23/26（88.5%）`**（`+2/-0`，0 空补丁、打满三池干净 Oracle 上限），正式闭环 `DONE`。 [批跑入口](../scripts/run_best_of_k.py) · [复现清单](../tests/fixtures/selector_reproducers.json) · [最终 30 题评分](../runs/week3/day6/tiered-replay/preflight-all-llm-review/score/summary.json)

---

## 六、非 API 执行提速与宿主机资源配额优化（`FIX-032` ~ `FIX-035`）

> 性能剖析基线：采样 Day 6 `runs/week3/day6/best-of-3/preflight` 前 19 题真实轨迹（累计墙钟 `10,454.6s`，均单题 `550.2s`）：
> - **LLM 请求 + 18 RPM 排队**：`72.2%`（主 Agent `65.4%` + Explorer `6.8%`）
> - **`tool:run_command`**：`19.2%`（`2,012s`，469 次调用，均耗 `4.29s`，最慢 3 次 `121s`）
> - **轻量读写工具跨隧道开销**：`7.9%`（`821s`，`view_file` 均 `1.86s`、`explorer_observation` 均 `2.07s`、`edit_file` 均 `2.29s`、`search_code` 均 `1.68s`）
> - **容器启停等其他开销**：`0.7%`

### <a id="fix-032"></a>FIX-032 · Windows 16C32T/32GB 宿主机配额未吃满且跨隧道轻量工具均耗 1.7~2.3s

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Infra / Docker | **目标阶段**：Week 3 Day 6 跑完后 / Day 7
- **相关位置**：Windows `C:\Users\<USER>\.wslconfig`、`src/harness/config.py`（L59–L68）、`.env`、`scripts/run_swebench_eval.py`
- **现象与证据**：
  - 远端 Windows 宿主机为 **16 物理核 / 32 线程 / 32 GB 内存**，但 `docker info` 实测 WSL2 仅分配 **11.68 GiB** 内存；单沙箱容器默认锁死 `SANDBOX_CPU_CORES=2.0`、`SANDBOX_MEMORY_LIMIT=2g`（4 并发仅占 8/32 线程）；
  - 经 Mac → 阿里云 → Windows SSH 隧道执行 `view_file`/`search_code`/`edit_file` 单次均耗 `1.7~2.3s`（前 19 题累计 `821s`）。
- **根因**：
  - WSL2 默认仅分配一半以下物理内存且未配置 `.wslconfig` 扩容；同时未按仓库错峰排程，高并发评测时 `matplotlib` C++ 扩展编译扎堆争抢 CPU/I/O。
- **建议修复**：
  1. 等当前 Day 6 流水线结束后，调整 Windows `.wslconfig` 为 `memory=20GB`、`processors=24`、`swap=4GB`（留 12 GB / 8 线程给宿主机）并执行 `wsl --shutdown` 重启 Docker Desktop；
  2. 不调 API 的评测与双门禁验证阶段（`run_swebench_eval.py`、`evaluate.py`）将 `--workers` 提升至 **`6 ~ 8`**（吃满 16 物理核与 20 GB 内存，评测耗时减半）；
  3. Agent 4 并发批跑时，`.env` 单容器配额放宽至 `SANDBOX_CPU_CORES=4.0`、`SANDBOX_MEMORY_LIMIT=4g`；
  4. 大规模批跑（如 Week 4 50 题）支持直接在 Windows WSL2 本地运行控制脚本直连本机 Docker，将单次工具调用延迟从 `~2.0s` 降至 `~0.15s`。
- **验收标准**：`docker info` 显示 WSL2 内存约 20 GB，30 题官方评测 6~8 并发稳定无 OOM 且总耗时较 4 并发明显下降。

- **实施与验证**：
  1. **配额与入口落地**：已提供 Windows 配额脚本和 WSL2 Docker 直连入口，筛选与评分默认 6 并发，本地 `.env` 同步为 `SANDBOX_CPU_CORES=4.0`、`SANDBOX_MEMORY_LIMIT=4g`。
  2. **Windows 重启生效（2026-11-30 12:23）**：Mac 端经 `win-docker` 实测 `docker info` 返回 **`CPUs=24`、`MemTotal=20,969,086,976`（19.53 GiB，由 11.68 GiB 提升 +67%）、`Server=29.9.3`**。
  3. **6 并发 30 题冷启动官方复评验收（[fix-032-verify-6workers/summary.json](../runs/week3/day6/fix-032-verify-6workers/summary.json)）**：
     - **稳定性全优**：**`22/30（73.3%）`、去噪 `21/26（80.8%）`** 与 4 并发完全一致；**`0 OOM`、`0 连接重试`（旧 4 并发有 1 次重试）、`0 干净题基础设施失败`**（仅已知外网噪声题 `psf__requests-2317` 300s 超时）。
     - **分仓库耗时与错峰排程验证（`913faa0`，[fix-032-verify-6workers-staggered/summary.json](../runs/week3/day6/fix-032-verify-6workers-staggered/summary.json)）**：未错峰前因 `swebench_verified_30.jsonl` 按仓库字母序连续排列，6 并发导致 5 个 `matplotlib` 容器同时编译 C/C++ 扩展，单题均耗膨至 `237.5s`、总墙钟 `579.0s`；在 `runner.py` 新增 `interleave_by_repo()` 接入 `run_swebench_eval.py` 与 `select_verified_patches.py` 后，6 并发 30 题冷启动实测 **`319.6s`（较未错峰 -44.8%，并优于旧 4 并发 `331.6s`）**，`matplotlib` 均耗从 `237.5s` 降至 **`92.8s`（-60.9%）**，`django` 从 `48.4s` 降至 **`27.4s`（-43.4%）**，全程 **22/30（去噪 21/26）、0 OOM、0 重试、0 超时**。 [配额脚本](../scripts/configure_wsl_resources.ps1) · [直连入口](../scripts/wsl_benchmark.sh)

---

### <a id="fix-033"></a>FIX-033 · `run_command` 存在 121s 超时卡死与过度全量测试，占总耗时 19.2%

- **状态**：`DONE` | **优先级**：`P1` | **类别**：Harness / Prompt | **目标阶段**：Week 3 Day 7 / Week 4
- **相关位置**：`src/harness/context/manager.py`（`DEFAULT_SYSTEM_PROMPT`）、`src/harness/tools/aci.py`
- **现象与证据**：
  - Day 6 `preflight` 前 19 题中 `run_command` 累计消耗 `2,012s`（占总耗时 **19.2%**）：
    - `django__django-13212` 连续 3 次单条 `run_command` 耗时 **`121s`**（共 6 分钟）；
    - `django__django-13401` 验证阶段一口气运行了 **30+ 个完整 Django 测试模块**；
    - `psf__requests-1724 / 2931 / 6028` 在断网容器内运行含 `httpbin.org` 的外网测试，4 次卡满 **`69~70s`** 触发强杀。
- **根因**：
  - 系统提示词要求运行“完整既有测试模块”时未区分「快速首错诊断」与「最终关联模块验证」，也未明确约束断网容器内跳过公网测试与范围上限。
- **建议修复**：
  1. 在系统提示词中细化验证范围纪律：保留「运行修改文件直接对应的完整既有测试模块」（维持 `FIX-027` 零回归防线），但明确**禁止顺带扫几十个无关模块**，优先使用 `-x`（首错即停）快速定位失败，在断网容器内跳过明显依赖公网 DNS/HTTP 的外网用例；
  2. 为 `run_command` 补充合理的默认超时提示，避免无上限拉长单次等待。
- **验收标准**：同题集上不损失 P2P 零回归覆盖率的前提下，`run_command` 累计耗时下降 ≥ 30%，消除无意义 120s 级卡死。

- **实施与验证**：提示词把首错诊断和最终完整模块验证分开。离线外网用例要求记录覆盖缺口，同一条命令超时后先缩小范围。工具默认使用运行时配置的秒数并拒绝非正超时。2026-12-01 在 Week 4 V0.3（[v03-reasoning-20261201-194301](../runs/week4/day3/v03-reasoning-20261201-194301/score/summary.json)）旧 26 题同题集实测验收：`run_command` 累计耗时从 Week 3 `ablation-fullprefix` 的 `3,207.7s`（`123.4s/题`）降至 **`1,799.4s`（`69.2s/题`，-43.9%，超额达成 ≥30% 目标）**，`≥30s` 慢命令从 `23` 降至 `12`，命令数下降 `11.0%`，且全量 50 题实现 **0 例 P2P 回归**，正式闭环 `DONE`。

---

### <a id="fix-034"></a>FIX-034 · `DockerSandboxRuntime` 每次调用拉起 CLI 子进程且同轮只读工具串行执行

- **状态**：`DONE` | **优先级**：`P2` | **类别**：Harness / Runtime | **目标阶段**：Week 3 Day 7 / Week 5
- **相关位置**：`src/harness/runtime/docker.py`、`src/harness/agent/controller.py`
- **现象与证据**：
  - 每次 `view_file` / `search_code` / `edit_file` 均通过 `subprocess.run(["docker", "exec", ...])` 拉起独立 `docker` CLI 进程并新建连接；
  - 当 LLM 在同一轮批量发出多个只读 `tool_calls` 时，控制器按顺序串行执行，放大跨隧道延迟。
- **根因**：
  - 每次轻量只读调用都通过 `subprocess.run(["docker", "exec", ...])` 新建短连接与 CLI 进程，叠加 SSH 隧道往返与串行工具循环，放大了只读探索的墙钟开销。
- **建议修复**：
  1. 在 `DockerSandboxRuntime` 支持复用常驻 `docker.DockerClient` 的 HTTP keep-alive 长连接执行 `exec_run`（保留 CLI 回退路径与全部超时/进程组强杀语义）；
  2. 在 `AgentController` 对同一轮中纯只读工具集合（`view_file`、`search_code`、`get_repo_map`）使用线程池并发执行，并保持返回 `Observation` 与事件流顺序与原始 `tool_calls` 严格一致（确保前缀确定性）。
- **验收标准**：单测验证并发只读工具返回顺序确定性与异常隔离；远端隧道下批量 5 个 `view_file` 调用墙钟耗时压缩至原来的 `1/3` 以下。

- **实施与验证**：Docker SDK 复用 Engine API 连接，同轮独立只读工具并发，按调用顺序提交观察结果，保持写入和混合轮次串行。真实隧道上五次读取耗时从 CLI 串行 5.084s 降至 SDK 串行 2.636s、SDK 并发 0.722s（约原耗时的 14%，读取内容逐项一致）。真实容器确认标准输出、标准错误、退出码和超时强杀。

---

### <a id="fix-035"></a>FIX-035 · Best-of-K 全量无差别跑满 K 路采样，缺少双门禁早停与分层调度

- **状态**：`IN_PROGRESS` | **优先级**：`P2` | **类别**：Eval / Best-of-K | **目标阶段**：Week 3 Day 6 收口 / Week 4
- **相关位置**：`scripts/run_best_of_k.py`、`src/harness/eval/selector.py`
- **现象与证据**：
  - 当前 Best-of-3 对全部 30 题无差别跑齐 3 路完整 40 步采样（共 90 次 Agent 运行），在单 Key 20 RPM 约束下每多跑 1 路需额外等待 ~1.5 小时，而其中 20+ 题在第 1 路即可高置信通过。
- **根因**：
  - 固定 K 路采样未利用第 1 路已通过双门禁验证的高置信信号提前截断，在网关 20 RPM 限速下对简单题重复浪费 2/3 的采样算力与等待时间。
- **建议修复**：
  1. 为 `run_best_of_k.py` 新增可选 `--early-exit`（按需分层采样模式）：第 1 路（`fullprefix`）完成后立即跑双门禁验证（独立复现转绿 + 关联模块零回归），已高置信通过的题目直接锁定、跳过第 2/3 路；仅对未通过双门禁或复现未验证的题目自动补跑第 2 路与 `preflight` Explorer 第 3 路；
  2. 保留全量固定 K 路模式以支持严谨对照消融。
- **验收标准**：在 30 题 Best-of-3 评测中，开启早停后总采样耗时与费用下降 **30% ~ 50%**，同时最终官方 Pass@1 与全量 K=3 持平。

- **实施与验证**：`--early-exit` 只锁定双门均通过的候选，其余题进入下一路。受控调度测试验证两题采样 4 次，固定模式 6 次。Week 4 的 50 题零泄露回放双轨均为 `43/50`，通过集合一致。总采样由 `150` 降至 `102`（`32.0%`），估算采样费由 `¥43.43` 降至 `¥32.08`（`26.1%`）。线上费用和耗时仍待验收。[Week 4 对照](week4-fix.md#fix-048)

---

### <a id="fix-036"></a>FIX-036 · 双门禁筛选器“无法验证即弃权交空补丁”造成严重误杀（`archived` 仅 `10/30`）

- **状态**：`DONE` | **优先级**：`P0` | **类别**：Harness / Verification | **目标阶段**：Week 3 Day 6 收口
- **相关位置**：`scripts/select_verified_patches.py`（L67–L97）、`src/harness/eval/selector.py`（L32–L129）、`runs/week3/day6/best-of-3/evaluate.py`、`runs/week3/day6/best-of-3/archived/decisions.json`、`runs/week3/day6/best-of-3/archived/comparison.json`
- **现象与证据**：
  - Day 6 `Stage 2/4` 在已归档 3 候选池（`ablation-fullprefix` 22/30 + `day4-repomap-tool` 22/30 + `day5/explorer-30` 22/30）上执行双门禁筛选与官方评分，结果仅 **`10/30（33.3%，去噪 10/26 = 38.5%）`**，较单路 `fullprefix` 基线倒退 12 题。
  - **高精确率、极低召回率**：筛选器实际放行选出的 **12 题中，官方 PASS 达 10/12（83.3%）**；但其余 **18 题全部因 `selected=None` 被直接输出空补丁（`""`）**，直接扔掉了 12 道原本基线已 PASS 的题目：
    - **3 题 `independent_reproducer_unavailable`**：自动复现生成失败（`django-13315`、`matplotlib-25311`、`scikit-learn-14496`），`evaluate.py` 直接输出空补丁；
    - **3 题 `baseline_unverified`**：既有模块基线测试输出被截断、超时或解析返回 `None`（`django-13401`、`matplotlib-25287`、`scikit-learn-25102`），3 个候选全部被拒；
    - **2 题 `no_existing_test_modules`**：`related_modules()` 文件名启发式未匹配到既有测试模块（`django-13112`、`psf__requests-2931`），3 个候选全部被拒；
    - **3 题 `reproduction_failed`**：LLM 自动生成的复现脚本本身断言过严或跑偏（`sympy-13372`、`sympy-13551`、`sympy-14531`），把 3 个正确补丁全部毙掉；
    - **1 题 `pytest-dev__pytest-7205`**：候选 1 命中 `non_source_changes`，候选 2/3 命中 `regression`，最终输出空补丁。
- **根因**：
  1. [select_verified_patches.py](../scripts/select_verified_patches.py) 与 [evaluate.py](../runs/week3/day6/best-of-3/evaluate.py) 将双门禁设计为**全阻断一票否决（fail-closed abstention）**——只要自动复现缺失、复现写偏或既有模块启发式/解析异常，就直接丢弃全部非空候选并提交空补丁，把验证器的自身盲区转化成了 100% 必败；
  2. `selector.py` 在 `no_existing_test_modules` / `baseline_unverified` 时提前返回，连独立复现检查（`reproducers`）都未执行。
- **建议修复**：
  1. **分离门禁评估信号**：在 `verify_candidate()` 中将「既有模块零回归状态（`clean` / `unverified` / `regression`）」与「独立复现状态（`passed` / `failed` / `unavailable`）」解耦独立评估，不再因 `no_existing_test_modules` 或 `baseline_unverified` 跳过复现检查；
  2. **升级为分层排序与非空安全兜底（Tiered Ranking，禁止对存在合法非空候选的题目弃权交空补丁）**：
     - **Tier 1（最高优先）**：双门全过（零回归 `clean` + 复现 `passed`）；
     - **Tier 2**：复现 `passed` 且无确认回归（含既有模块 `no_existing_test_modules` / `baseline_unverified`）；
     - **Tier 3**：既有模块零回归 `clean`（当复现不可用或自动复现未通过时），按跨候选源码路径共识 + 补丁精简度排序；
     - **Tier 4（安全兜底）**：所有验证器均无法确认（`unverified` / 复现不可用）或全员受限时，优先淘汰已证实 `regression` 的候选，从剩余非空源码候选中按多候选共识与主基线（`candidate 1`）优先级兜底输出，保留全量 `decisions.json` 证据链；
  3. 同步改进 `selector.py` 对 Django / Matplotlib / scikit-learn 测试输出解析（降低 `baseline_unverified` 比例）与 `related_modules` 召回，并补充单测覆盖 4 级分层排序与非空兜底；
  4. 代码修复后直接复用已生成的 `archived` 与 `preflight-all` 候选池重跑筛选与官方评分验证。
- **验收标准**：`archived` 3 候选池官方 Pass@1 消除误杀并达到 **≥ 22/30（去噪 ≥ 21/26）**，`preflight-all` 3 候选池冲击 **≥ 23~24/30（去噪 ≥ 22~23/26）**，0 无故弃权空补丁。

- **实施与验证**：回归和复现信号独立记录。四级排序优先保留验证证据，证据不足时仍择优提交合法源码补丁。Tier 2 在证据打平时优先主候选。混合补丁先剔除非源码段，再对剩余源码重新应用和验证，移除的路径写入判定记录。
- **官方复评**：
  - 初版 4 级分层（无 LLM 决胜器）：归档池与 Preflight 池均提交 30/30 个非空源码补丁，均为 `22/30`（去噪 `21/26`）。
  - **接入零泄露 LLM Diff Reviewer 同 Tier 决胜器（`--llm-reviewer`）后 6 并发错峰 30 题全量官方冷评验收通过**：
    - **`archived-llm-review`**（`fullprefix + repomap-tool + explorer-30`）：**`23/30（76.7%）`、去噪 `22/26（84.6%）`**，`+1 / -0`（翻盘 `pytest-10356`），0 空补丁、0 基础设施失败、耗时 `318.5s`；
    - **`preflight-all-llm-review`**（`fullprefix + repomap-tool + preflight`）：**`24/30（80.0%）`、去噪 `23/26（88.5%）`**，`+2 / -0`（同时翻盘 `pytest-10356` 与 `pytest-7324`，**零退化且 100% 打满三池干净 Oracle 上限**），0 空补丁、0 基础设施失败；候选分布 `{1: 17, 2: 5, 3: 8}`，验证 `preflight` Explorer 差异化支路直接贡献全部新增通过题。
    - 剩余干净未过题收敛至最后 3 题：`django__django-13212`、`matplotlib__matplotlib-26466`、`sympy__sympy-14248`。
  - 证据：[archived-llm-review 评分](../runs/week3/day6/tiered-replay/archived-llm-review/score/summary.json) · [preflight-all-llm-review 判定](../runs/week3/day6/tiered-replay/preflight-all-llm-review/decisions.json) · [preflight-all-llm-review 评分](../runs/week3/day6/tiered-replay/preflight-all-llm-review/score/summary.json)
