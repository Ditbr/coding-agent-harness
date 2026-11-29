# Week 3 问题修复台账与 Day 3 复盘清单（Week 3 Fix Log）

> 更新日期：2026-11-29
> 关联文档：[总执行计划](../plan.md) · [Week 3 计划](week3-plan.md) · [项目进展](progress.md) · [全局问题台账](../fix.md)

---

## 一、Week 3 问题总览（Day 1 ~ Day 3）

| ID | 优先级 | 类别 | 状态 | 阶段 | 问题与修复摘要 |
| :--- | :---: | :--- | :---: | :---: | :--- |
| `FIX-016` | P2 | Harness / ACI | `DONE` | Day 2 | 上下文失忆修复 + 300 行阅读窗 + 系统提示词升级 + 软循环恢复；空补丁与循环熔断均降至 `0` |
| `FIX-017` | P0 | Eval / Integrity | `DONE` | Day 2 | 推理批跑改用独立 `AgentTask` 投影，切断 `test_patch` / `test_modules` 透传，实现严格零评测泄露 |
| `FIX-018` | P1 | Harness / Verification | `DONE` | Day 2 | `VerificationGate` 仅对业务源码 diff 计算验证摘要，还原测试文件/删除临时脚本后不再触发二次误拒 |
| `FIX-019` | P1 | Harness / Context | `DONE` | Day 2 | 18K 规则正则压缩 30 题实测 `10/30`（证伪）；转用非破坏性全前缀策略，缓存升至 `97.68%` 且 Pass@1 达 `22/30` |
| **`FIX-020`** | P1 | Eval / Reporting | `DONE` | Day 3 收口 | 已审计的噪声题超时单独列出，干净题中断继续阻塞验收 |
| **`FIX-021`** | P1 | Harness / Context | `DONE` | Day 4 前置 | 默认保留完整前缀，45K 时可选语义压缩，原样保留最近六轮 |
| **`FIX-022`** | P2 | Harness / Core | `TODO` | Day 4 ~ 6 | 剩余 4 道双轮未过干净题（`django-13212`、`matplotlib-26466`、`pytest-10356`、`sympy-14248`，均 0 回归）及单次采样波动（`pytest-7324`）的定向攻坚（按需 `get_repo_map` + Explorer + Best-of-3） |
| **`FIX-023`** | P0 | Harness / Context | `DONE` | Day 4 收口 | 语义压缩新增 6 轮冷却、旧段 25% 净缩减门禁与 65K 安全阀；`sklearn-25102` 压缩 `19→2` 次、缓存 `34.1%→84.8%`，与 `django-13794` 双双恢复 PASS |
| **`FIX-024`** | P1 | Harness / Controller | `DONE` | Day 4 收口 | 空文本零工具 `stop` 响应自动纠偏（最多 3 次）；`pytest-7324` 消除第 5 步空补丁早退（32 步正常产出补丁，缓存 94.7%） |
| **`FIX-025`** | P2 | Harness / RepoMap | `DONE` | Day 4 收口 | 强化 `get_repo_map` 基类/多子类场景引导，4 题复验中 `sklearn-25102` 主动调用并通过（触发率 1/4） |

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

### <a id="fix-022"></a>FIX-022 · 剩余 4 道干净硬骨头与单次采样波动的定向攻关

- **状态**：`TODO` | **优先级**：`P2` | **类别**：Harness / Core | **目标阶段**：Week 3 Day 4 ~ Day 6
- **相关位置**：`src/harness/repomap/mapper.py`、`src/harness/agent/explorer.py`（待建）、`src/harness/eval/selector.py`（待建）
- **现象与证据**：
  - `ablation-fullprefix` 中仅剩 5 道干净未过题，且全部 **0 回归（`P2P_fail = 0`）**：
    - **双轮（`boost-30` 与 `fullprefix`）均未攻克的 4 道硬骨头**：
      1. `django__django-13212`（`finished` 38 步，F2P `3/5` — 多 validator / 字段类遗漏）
      2. `matplotlib__matplotlib-26466`（`finished` 34 步，F2P `0/1` — 坐标数组/拷贝生命周期边界遗漏）
      3. `pytest-dev__pytest-10356`（`finished` 38 步，F2P `0/1` — MRO 多继承 mark 合并逻辑偏差）
      4. `sympy__sympy-14248`（`max_steps` 40 步，F2P `1/2` — 多 printer 子类未改全）
    - **单次采样波动 1 题**：
      5. `pytest-dev__pytest-7324`（`boost-30` 通过、`fullprefix` 第 40 步 F2P `1/3`）
- **根因**：
  - 4 道硬骨头均为**多类/多子类遗漏或复杂抽象边界未一次看全**（E4），而非定位完全跑偏（E1=0）或循环卡死（E6=0）；`pytest-7324` 属于单次采样方差。
- **建议修复**：
  1. **Day 4**：落地按需 `get_repo_map(focus_files, query)`，辅助模型在修改父类/基类前快速枚举全部兄弟子类与调用点；
  2. **Day 5**：落地只读 Explorer Subagent（`explore_codebase`），在不污染主上下文的前提下专门排查多子类/MRO/调用链遗漏；
  3. **Day 6**：落地 `Best-of-3` + 独立 Sandbox Verifier 择优，吃掉单次采样波动（仅 2 次采样 Oracle 并集已达 `22/26 = 84.6%`）。
- **验收标准**：30 题官方 Pass@1 **≥ 23/30（76.7%）**，26 题去噪 **≥ 22/26（84.6%）**。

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

---

### <a id="fix-025"></a>FIX-025 · 按需 `get_repo_map` 调用率过低（1/30），需强化跨文件场景触发引导

- **状态**：`DONE` | **优先级**：`P2` | **类别**：Harness / RepoMap | **目标阶段**：Week 3 Day 4 收口
- **相关位置**：`src/harness/agent/controller.py`（L50–L53）、`src/harness/tools/aci.py`（L394–L403）
- **现象与证据**：
  - `day4-repomap-tool` 全量 30 题中仅 `psf__requests-6028` 调用了 1 次 `get_repo_map`（其余 29 题均未调用），未能对多子类遗漏型硬骨头（`django-13212`、`sympy-14248`、`matplotlib-26466`）产生覆盖。
- **建议修复**：
  1. 保留 `"get_repo_map on demand"` 关键词并补充明确触发时机：修改基类、共享工具函数或排查多子类/多模块边界前，优先调用 `get_repo_map(focus_files=[...], query=...)` 枚举兄弟实现与跨文件引用。
- **验收标准**：单测全绿，且在多子类难例重测中模型能按需调用 `get_repo_map`。

### Day 4 修复实测验收结果（`runs/week3/day4-fix-recheck`）

在远端 `win-docker` 联合启用 `--with-repomap-tool --with-compaction --thinking enabled --pipefail --with-loop-recovery`（57/57 单测与 Ruff 全绿）对 4 道目标题复验：

| 实例 | 修复前（Day 4） | 修复后（`day4-fix-recheck`） | 关键变化 |
| :--- | :--- | :--- | :--- |
| `scikit-learn__scikit-learn-25102` | `unresolved`（19 次压缩，缓存 34.1%） | **`resolved`（F2P 2/2, P2P_fail=0）** | 压缩降至 **2 次**（`70.4K→37.4K`, `89.2K→22.5K`）+ 1 次优雅 defer，缓存升至 **84.8%**（+50.7%），主动调用 `get_repo_map` 1 次 |
| `django__django-13794` | `unresolved`（45.6K 被误压缩，缓存 89.1%） | **`resolved`（F2P 3/3, P2P_fail=0）** | 0 次误压缩，缓存升至 **95.9%**，费用 ¥0.282 |
| `pytest-dev__pytest-7324` | `empty_patch`（第 5 步空响应早退） | `unresolved`（F2P 1/3, P2P_fail=0） | 消除第 5 步静默早退，完整执行 32 步产出 549 字符补丁，缓存 **94.7%** |
| `django__django-13212` | `unresolved`（F2P 3/5） | `unresolved`（F2P 3/5, P2P_fail=0） | 缓存 **95.6%**、0 误压缩，仍属多 validator 遗漏（归入 Day 5 Explorer / Day 6 Best-of-3） |

证据：[4 题复验批跑](../runs/week3/day4-fix-recheck/results.jsonl) · [官方评分](../runs/week3/day4-fix-recheck-score/summary.json)
