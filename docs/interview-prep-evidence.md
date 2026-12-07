# Week 8 面试实证库 · 8 道必问题与 2 道加分题

源码行号以 Stage 1 提交 `a27ca05` 的 Git 对象为准。成绩、费用和轨迹行为来自 Week 1–7 已归档记录。30 题全量、26 题去噪子集和冻结的 50 题分别标注。Pass@1 指单路每题一次采样，回放得分指实际交出的候选，Oracle 指对已有评分的候选事后取通过并集。问答顺序对应学习指南第 6.2 节和总计划。 [学习指南](coding-agent-study-guide.md) · [总计划](../plan.md) · [技术白皮书](architecture-and-benchmark-report.md)

## Q1 · 为什么用 Tree-sitter RepoMap 和 ripgrep／正则检索，而非普通向量 RAG？

### 30 秒核心结论

修代码常从报错字符串、类名和调用入口起步。正则给我可核对的文件和行，RepoMap 在怀疑跨文件影响时给出定义、引用和关联文件，再用窄范围读取确认。普通向量切片适合从自然语言找同义实现，但固定块边界可能切开作用域，语义相似也无法直接说明符号关系。本仓库用 Tree-sitter 索引 Python 定义和标识符引用，用查询词与关注文件给 Personalized PageRank 加权，在约 1.5K Token 预算内给模型一个按需的结构索引。

### 本项目实测数据与对比

| 实验 | 实测 | 失败轨迹与解释 |
| --- | --- | --- |
| Week 2 冻结 30 题、36 步 | 基线 **17/30 → 12/30**（静态前置 RepoMap） | 地图在第一条有用观察之前占了输入预算，无关符号可能把模型引向旁路。归档支持该配置的负收益 |
| Week 3 Day 4 冻结 30 题、全前缀 | 全前缀 **22/30**，按需 `get_repo_map` 组也是 **22/30**（均 **21/26** 去噪） | 按需组首次通过 `pytest-10356`，初版仅 **1/30** 题调用。两周底座不同，22/30 与早期 12/30 的差额包含其他改动 |
| Week 7 万文件合成仓，5 轮 | `search_code` P50 **820.22 → 245.23 ms（3.34×）**，`repomap_ranked_warm` **2352.17 → 633.16 ms（3.71×）** | 同种子、同输入的六条路径输出 SHA-256 全一致。搜索对安全表达式整文件预筛，热图复用文件内容相同的索引。耗时对比的两端均为本仓库实现 |

[Week 2–3 实验](devlog-week2-3.md) · [FIX-025](week3-fix.md#fix-025) · [Week 7 性能实测](devlog-week7.md)

### 源码精准定位

- 建图输入、排序先验和输出预算见 [src/harness/repomap/mapper.py L66–L110 · `build_ranked_map` / `nx.pagerank`](../src/harness/repomap/mapper.py#L66-L110)。
- 文件指纹复用、Tree-sitter 解析与引用边见 [src/harness/repomap/mapper.py L112–L162 · `_get_ranked_index` / `graph.add_edge`](../src/harness/repomap/mapper.py#L112-L162)。
- 工具入口和正则执行分别见 [src/harness/tools/aci.py L382–L398 · `get_repo_map`](../src/harness/tools/aci.py#L382-L398) · [src/harness/runtime/search.py L65–L104 · `search_files` / `prefilter`](../src/harness/runtime/search.py#L65-L104)。

### 面试官常见追问与防御话术

- **底层每次都调用 ripgrep？** “`rg` 是 Shell 中可用时的补充手段。结构化 `search_code` 当前由共享 Python 正则实现，按行返回匹配，遇到无效正则按字面量处理。3.34× 对应这条结构化路径。”
- **这个图能找全调用者吗？** “它用定义和标识符引用做启发式排序。动态分派、同名符号和别名仍要到具体实现核对。若问题只有自然语言描述，我会把向量检索当作候选召回策略，并用独立对照测实际通过率。”

## Q2 · SWE-agent 强调定制 ACI，mini-swe-agent 用纯 Bash 也能拿高分，怎么看？

### 30 秒核心结论

强模型能靠 Bash 完成大部分仓库操作，定制接口的收益要看模型能力、失败分布和编辑的可控性。我保留每次命令独立执行、工作树持续存在的 Shell 能力，再给常见操作五个窄接口。最容易反复出错的文本替换有唯一性和语法护栏，失败会带回可重试的信息。SWE-agent 的论文支持接口设计能改善交互，mini-swe-agent 的结果说明简单接口也能有很强的表现。 [SWE-agent 论文](https://arxiv.org/abs/2405.15793) · [mini-swe-agent 官方文档](https://mini-swe-agent.com/latest/)

### 本项目实测数据与对比

| 接口或对照 | 职责及证据 |
| --- | --- |
| `view_file`、`search_code` | 行号窗口读取和按文件聚合搜索，分别回答局部内容和全仓位置 |
| `edit_file` | 第一级唯一精确匹配，第二级容忍行末空白，第三道护栏为 Python AST 语法校验。歧义拒绝，近似命中最多提示位置，校验通过后才写入 |
| `run_command`、`git_status_diff` | 单次命令提供超时和退出码，工作树 Diff 可单独检查。`finish` 属于控制流，启用验证时另有 `run_test` |
| `FIX-051`，同一 Qwen 模型前后 | `edit_file` 参数错误 **228/249（91.6%）→ 2/77（2.6%）**，后者计入重跑所有保留轨迹。对齐最终评分轨迹为 **2/73（2.7%）**。正式评分 **31/50 → 35/50**，逐题 **+9/-5** |

失败发生在 ACI 执行之前。网关吞掉 JSON 对象末尾的 `}`，模型即使定位正确也写不进去。客户端只在解析错误落到输入尾端并且补一个括号能得到合法 JSON 对象时恢复，其余错误交回控制器处理。 [FIX-051](week4-fix.md#fix-051)

### 源码精准定位

- 工作区工具注册与三道编辑检查见 [src/harness/tools/aci.py L271–L341 · `registry.register`](../src/harness/tools/aci.py#L271-L341) · [src/harness/tools/aci.py L111–L217 · `edit_file` / `ast.parse`](../src/harness/tools/aci.py#L111-L217)。
- 命令委派和每次 Shell 执行见 [src/harness/tools/aci.py L229–L248 · `run_command`](../src/harness/tools/aci.py#L229-L248) · [src/harness/runtime/docker.py L324–L354 · `_execute`](../src/harness/runtime/docker.py#L324-L354)。
- 网关尾括号恢复和坏调用反馈见 [src/harness/llm/client.py L327–L361 · `_parse_response` / `repaired`](../src/harness/llm/client.py#L327-L361) · [src/harness/agent/controller.py L351–L369 · `__parse_error__`](../src/harness/agent/controller.py#L351-L369)。

### 面试官常见追问与防御话术

- **能证明五个工具优于纯 Bash 吗？** “这组证据证明接口链路上的参数恢复和编辑护栏有明确作用。接口形态的净收益需要同模型、同题集、同预算的 Shell-only 对照。论文和榜单展示的是各自配置下的能力。”
- **AST 过了就安全了吗？** “AST 保证 Python 文法可解析。语义正确性交给复现、工作树回归和独立复验。”

## Q3 · Agentless 的固定流水线很强，为什么还做自主循环 Agent？

### 30 秒核心结论

我用 Hybrid。定位范围清楚时，定位、修补、验证的固定阶段足够好。遇到 CI 日志不完整、命令失败或搜索命中多个实现时，下一步由新的观察决定。主循环负责这种动态排障，外层固定 CI 复现、补丁检查、独立复验和发布顺序。评测侧在可丢弃工作树上分别判断公开复现和既有回归。 [Agentless 论文](https://arxiv.org/abs/2407.01489)

### 本项目实测数据与对比

| 范围 | 结果 | 排障证据 |
| --- | --- | --- |
| Week 3 冻结 30 题 | 全前缀单路 **22/30**，Preflight 三池归档选择 **24/30** | 18K 组出现循环和空补丁。恢复完整观察后，主循环可以用新的搜索、编辑或测试继续定位 |
| Week 4 冻结 50 题 | V0.3 **41/50**，V0.4 **44/50**，主循环均步 **30.20／29.34**，仍有 **14／7** 题耗尽 40 步预算 | V0.3 在 `sphinx-8056` 到第 36 步才改错文件。V0.4 缩小到相关文件且生成了补丁，仍未通过，定位和修复是两个需分别观测的阶段 |
| Week 6 真实 CI | 三类故障的 **3/3 Draft PR Actions 转绿**。主 Agent 分别 **6、6、7 步**，合计 **¥0.0579** | 失败 SHA 先复现，再修复，干净容器独立应用补丁并运行复现和回归。6 次租约均释放，0 受管容器残留 |

[Week 2–3 复盘](devlog-week2-3.md) · [Week 4 轨迹归因](week4-fix.md#v03-review) · [Week 6 实战](devlog-week6.md)

### 源码精准定位

- 回合预算、工具观察回填、退出取 Diff 见 [src/harness/agent/controller.py L196–L215 · `self.config.max_steps` / `build_messages`](../src/harness/agent/controller.py#L196-L215) · [src/harness/agent/controller.py L318–L376 · `add_observation`](../src/harness/agent/controller.py#L318-L376) · [src/harness/agent/controller.py L383–L399 · `git_diff`](../src/harness/agent/controller.py#L383-L399)。
- 同工作树验证记录复现和当前源码 Diff 的成功摘要，结束时检查测试及临时文件污染。 [src/harness/tools/verification.py L207–L248 · `VerificationGate` / `verified_patch`](../src/harness/tools/verification.py#L207-L248) · [src/harness/tools/verification.py L278–L298 · `finish_issue`](../src/harness/tools/verification.py#L278-L298)。
- 两条独立证据为候选新增失败差集和基线先失败的公开复现。CI 使用自己的复现及隔离复验流程。 [src/harness/eval/selector.py L265–L348 · `verify_candidate` / `after - before`](../src/harness/eval/selector.py#L265-L348) · [src/harness/ci/healer.py L335–L396 · `_repair_and_verify` / `verify_dir`](../src/harness/ci/healer.py#L335-L396)。

### 面试官常见追问与防御话术

- **`VerificationGate` 一定要求改之前先复现吗？** “它记录基线复现，但通过 `finish` 的硬条件是当前业务源码 Diff 有成功验证记录，而且工作树符合交付约束。独立候选的复现门要求基线失败，CI 外层还有独立的改前复现环节。”
- **3/3 能证明自主循环更强吗？** “这三例证明流程能走到真实 CI 转绿。30 题和 50 题的轨迹显示下一步随观察变化的场景。要衡量循环本身的增量，还需同题同预算的固定流水线对照。”

## Q4 · 第 40 步上下文快爆了，压缩完怎样避免重复踩坑？

### 30 秒核心结论

平时保留不可变全前缀。是否压缩按估算请求大小判断，步数上限是单独约束。启用语义压缩时用 **65K** 安全阀，只压旧段，保留最近 **6 轮**及其工具观察。摘要必须包含 `Failed Attempts`、关键位置、当前 Diff 和剩余验证边界。摘要不合格就推迟压缩并进入冷却，已接受摘要还记入事件流。

### 本项目实测数据与对比

| 策略或轨迹 | 结果 | 归因 |
| --- | --- | --- |
| Week 3 的 18K 正则压缩组 | **10/30**，触发 12 次，5 题循环停止、6 题空补丁 | 规则摘要删掉后续编辑仍需引用的代码。早期滑动遮蔽另有失忆实例，`django-13112` **49 次** `view_file`，其中 **23 次**精确重复 |
| 全前缀组 | **22/30**、缓存 **97.68%** | 原始观察还在，模型可核对过去读过的代码和试错结果 |
| 45K 语义压缩 → `FIX-023` 65K 安全阀 | 45K 组 **19/30**。定向复验中最严重样本 **19 → 2 次**压缩、缓存 **34.1% → 84.8%**，两个复验样本均恢复通过 | 旧策略冷却缺失，一次仅省约 261 个估算 Token 也会重写前缀。新策略要求距上次处理至少 6 轮、历史显著增长，并在接受时保证旧段净缩减约 **25%** 且至少 **512 字节** |

[18K 与 49 次重复阅读](progress.md) · [Week 2–3 开发日志](devlog-week2-3.md) · [FIX-023](week3-fix.md#fix-023)

### 源码精准定位

- 默认值和全前缀分支见 [src/harness/config.py L99–L105 · `compaction_trigger_tokens` / `auto_compact`](../src/harness/config.py#L99-L105) · [src/harness/context/manager.py L108–L143 · `build_messages`](../src/harness/context/manager.py#L108-L143)。
- 轮次、增长与触发估算见 [src/harness/context/manager.py L145–L170 · `should_compact` / `RETAINED_TURNS`](../src/harness/context/manager.py#L145-L170)。
- 四段结构、历史摘要请求、净缩减和事件落盘入口见 [src/harness/context/manager.py L23–L29 · `failed_attempts`](../src/harness/context/manager.py#L23-L29) · [src/harness/context/manager.py L176–L206 · `compaction_messages`](../src/harness/context/manager.py#L176-L206) · [src/harness/context/manager.py L208–L241 · `compact` / `saved_bytes`](../src/harness/context/manager.py#L208-L241) · [src/harness/agent/controller.py L75–L98 · `_compact_context` / `EventType.COMPACTION`](../src/harness/agent/controller.py#L75-L98)。

### 面试官常见追问与防御话术

- **保留 `Failed Attempts` 就一定不会重复吗？** “代码校验结构和缩减幅度。摘要内容仍可能遗漏，尤其是旧段被截取时。我会把原始工具事件、最近轮次和当前 Diff 当作可回查事实。碰到完全相同的连续工具调用，还有循环护栏。”
- **65K 是精确窗口吗？** “实现以消息和工具 schema 的 JSON 字节量估算。它是可选安全阀和预算阈值，主循环的 40 步上限仍单独生效。”

## Q5 · 开启 Prompt Caching 后，怎样防止缓存失效？

### 30 秒核心结论

把能复用的字节留在请求前部。系统提示固定，初始任务和成功的 Preflight 报告只写入一次，工具 schema 在循环前生成并保持顺序。时间、步数和工具结果都走后续消息。默认关闭滑动 Observation Masking，同一道题通过整个任务周期绑定同一个 Key，并在该 Key 的限流桶等待。硬熔断时允许永久重绑，用一次缓存重新预热换取任务继续运行。

### 本项目实测数据与对比

| 变更 | 数据 | 机制与边界 |
| --- | --- | --- |
| Week 3 Boost 滑动遮蔽 → 全前缀 | 缓存 **84.0% → 97.68%**，未缓存输入约 **3.59M → 0.63M**，费用 **¥12.43 → ¥8.02（−35.5%）**，**21/30 → 22/30** | 滑窗每轮可能改写更早的工具结果，从改写处开始失去前缀复用。全前缀输入总量增加，未缓存部分及总费用下降 |
| `FIX-052` 多 Key 强亲和 | 正常绑定路径跨 Key 缓存丢失 **0%**，工程验收 8 并发 **2.2×** | 网关按 Key 隔离缓存。普通 429 在原桶退避，Key 被标记不可用才改变绑定。0% 的口径只覆盖正常绑定造成的跨 Key 损失 |

[Week 2–3 缓存对照](devlog-week2-3.md) · [FIX-052](week4-fix.md#fix-052)

### 源码精准定位

- 静态布局、观察不遮蔽分支、主循环复用 schema 见 [src/harness/context/manager.py L32–L56 · `ContextManager`](../src/harness/context/manager.py#L32-L56) · [src/harness/context/manager.py L116–L143 · `build_messages`](../src/harness/context/manager.py#L116-L143) · [src/harness/tools/registry.py L38–L45 · `schemas` / `fixed registration order`](../src/harness/tools/registry.py#L38-L45) · [src/harness/agent/controller.py L177–L212 · `tool_schemas`](../src/harness/agent/controller.py#L177-L212)。
- 批跑绑定、独立限流、异常重绑及统计见 [scripts/run_agent_batch.py L265–L275 · `bind_key`](../scripts/run_agent_batch.py#L265-L275) · [src/harness/llm/client.py L132–L181 · `bind_key` / `_pinned_index` / `_wait_for_rate_slot`](../src/harness/llm/client.py#L132-L181) · [src/harness/llm/client.py L292–L310 · `disabled_reason` / `cooldown_until`](../src/harness/llm/client.py#L292-L310) · [src/harness/llm/client.py L363–L377 · `cached_tokens` / `_estimate_cost`](../src/harness/llm/client.py#L363-L377)。

### 面试官常见追问与防御话术

- **为什么不轮流选最快的 Key？** “吞吐用不同任务分给不同 Key 扩展。同一题逐轮换 Key 会重新支付长前缀的未缓存费用。限流先在原桶排队，有硬故障才重绑。”
- **缓存率是不是每个请求命中率的平均值？** “这里用累计缓存输入 Token 除以累计输入 Token。压缩会有意改写旧段，重绑也可能重新预热。解释整体成本时两项都要单看。”

## Q6 · 为什么不让“架构师＋开发＋测试”三个 Agent 一起写代码？

### 30 秒核心结论

我把同一个补丁的写权限交给一个主 Agent，避免多个写者各自过一遍上下文并做出冲突的隐含决策。只读 Explorer 提供带证据的定位报告，主 Agent 核对后动手。独立容器中的 Verifier 验证候选；公开 issue、候选 Diff、验证状态与计数组成 Diff Reviewer 的输入。只有客观证据打平才发起评审。

### 本项目实测数据与对比

| 版本／轨道 | 实测 | 失败轨迹与决策 |
| --- | --- | --- |
| Week 3 Explorer `tool` | **0/30** 触发，单路 **22/30** | 主 Agent 用自己的读工具完成探索。即使通过集合有变化，也不能将变化归功于从未触发的 Explorer |
| Week 3 `preflight` | **100%** 触发，三池选择 **24/30**。初版存在报告失败，修复后定向 **6/6** 有报告 | `FIX-030` 记录一次报告超限后模型盲重试、耗尽思考预算的轨迹。把拒绝原因反馈给子流程后才可修正报告 |
| Week 4 V0.3 → V0.4 `preflight` | 单路 **41/50 → 44/50（+3/-0）**，**50/50** 合法报告，子流程 **¥1.31** | 主 Agent `search_code` **215 → 105（−51.2%）**，空补丁 **1 → 0**。剩余 6 题仍需更好的修复或验证能力 |

[Week 3 Explorer 对照](devlog-week2-3.md) · [FIX-030](week3-fix.md#fix-030) · [Week 4 Preflight](devlog-week4.md)

### 源码精准定位

- Explorer 的只读工具白名单和独立回合见 [src/harness/agent/explorer.py L18–L36 · `READ_TOOLS`](../src/harness/agent/explorer.py#L18-L36) · [src/harness/agent/explorer.py L79–L89 · `select(*READ_TOOLS)`](../src/harness/agent/explorer.py#L79-L89) · [src/harness/agent/explorer.py L134–L166 · `explore` / `ContextManager`](../src/harness/agent/explorer.py#L134-L166)。
- 前置报告注入和只读并发见 [src/harness/agent/controller.py L172–L187 · `explorer.explore`](../src/harness/agent/controller.py#L172-L187) · [src/harness/agent/controller.py L294–L321 · `READ_TOOLS` / `ThreadPoolExecutor`](../src/harness/agent/controller.py#L294-L321)。
- 独立候选容器和零泄露评审见 [src/harness/eval/selector.py L309–L348 · `runtime_factory` / `apply_patch`](../src/harness/eval/selector.py#L309-L348) · [src/harness/eval/selector.py L386–L426 · `review_tied_candidates`](../src/harness/eval/selector.py#L386-L426) · [src/harness/eval/selector.py L429–L468 · `rank_candidates` / `top_tied`](../src/harness/eval/selector.py#L429-L468)。

### 面试官常见追问与防御话术

- **独立 Verifier 是第三个写者吗？** “它在独立的候选工作区应用已经产出的 Diff，写入仅用于实验。主任务工作树只有一个补丁作者。”
- **Preflight 是否必开？** “同底座 50 题对照多了 3 个通过样本，采样总费增加 ¥1.50，边际 ¥0.50/题。单点定位明确时，可以用这笔额外成本和运行时间判断是否前置探索。”

## Q7 · 沙箱里跑模型生成的未知代码，怎样保护宿主机和工作区？

### 30 秒核心结论

把未知代码放在受限 Docker 执行面，用默认断网 `--network=none`、`--memory`、同值 `--memory-swap`、CPU 与 `--pids-limit` 控制资源，用 `--cap-drop=ALL` 和 `no-new-privileges` 降权。每条命令用容器内 `timeout --signal=KILL` 收口，工作区文件 API 校验边界，池在容器额度之上再控制并发总量并回收租约。实机结论以已归档的六项有界检查为限。

### 本项目实测数据与对比

| 证据 | 实测 | 根因与修复 |
| --- | --- | --- |
| `FIX-057` | Docker 工作区边界检查通过 | 文件 API 原有边界不一致，现校验目标与写入父路径，拒绝越界并过滤外部或损坏软链接 |
| `FIX-058` | 本地超时与共用搜索边界修复已归档 | 只处理父进程会遗漏同组进程，本地改用独立进程组并在超时清理整组，返回 124。搜索过滤外部及损坏软链接 |
| Week 7 `win-docker` | **2 GiB／256 PID：6/6、44.941s、0 残留**。**256 MiB／256 PID：6/6、40.244s、0 残留** | 两档均检查内存与 swap、PID、工作区、网络、超时清理、权限。超时检查确认返回 124 后仍可导出 Diff |

[FIX-057](devlog-week7.md#fix-057) · [FIX-058](devlog-week7.md#fix-058) · [Week 7 实机审计](devlog-week7.md)

### 源码精准定位

- 容器限制、超时与工作区检查见 [src/harness/runtime/docker.py L142–L163 · `build_run_args` / `no-new-privileges`](../src/harness/runtime/docker.py#L142-L163) · [src/harness/runtime/docker.py L324–L378 · `--signal=KILL` / `truncate_head_tail`](../src/harness/runtime/docker.py#L324-L378) · [src/harness/runtime/docker.py L45–L78 · `workspace_path`](../src/harness/runtime/docker.py#L45-L78) · [src/harness/runtime/docker.py L422–L487 · `write_file` / `list_files`](../src/harness/runtime/docker.py#L422-L487)。
- 本地清理和共享搜索边界见 [src/harness/runtime/local.py L65–L109 · `start_new_session` / `os.killpg`](../src/harness/runtime/local.py#L65-L109) · [src/harness/runtime/search.py L22–L63 · `_workspace_symlink_file`](../src/harness/runtime/search.py#L22-L63)。
- 配额、回收与实机判定见 [src/harness/runtime/pool.py L154–L165 · `_fits`](../src/harness/runtime/pool.py#L154-L165) · [src/harness/runtime/pool.py L278–L308 · `_release`](../src/harness/runtime/pool.py#L278-L308) · [src/harness/runtime/health.py L93–L163 · `ZombieReaper` / `active_names`](../src/harness/runtime/health.py#L93-L163) · [scripts/run_security_stress.py L314–L322 · `audit_checks`](../scripts/run_security_stress.py#L314-L322) · [scripts/run_security_stress.py L465–L477 · `residual_container_count`](../scripts/run_security_stress.py#L465-L477)。

### 面试官常见追问与防御话术

- **6/6 能保证永远不会逃逸吗？** “这证明指定镜像和执行面在这六项检查满足边界。Docker 共享执行端内核，内核、容器守护进程和镜像也在信任边界内。本地后端的进程组清理只负责超时回收，未知代码走受限 Docker。”
- **截断输出就能限制宿主内存吗？** “头尾截断限制返回给模型的观察大小。当前执行路径可在截断之前捕获输出，所以输出截断与容器资源配额各有自己的作用，宿主侧缓冲仍有上界问题要单独测。”

## Q8 · 怎样证明架构优化有效，而不是玄学调 Prompt？

### 30 秒核心结论

先锁 50 题的 SHA-256，用离线 Gold **50/50** 和 Empty **0/50** 校验评分链路。然后固定题集、模型与计费口径，记录每版通过集合、均步、缓存和失败类别。单次采样的变化用复跑估方差，组合配置和单因素对照分别解释。若换成多候选，还同时报告采样次数、实际选中成绩和事后 Oracle。

### 本项目实测数据与对比

50 题保留旧题中的 26 道干净题，分层新增 24 道。离线双对照 0 超时、0 外网失败。下表每行 E1–E6 分别为定位错误、编辑或补丁失败、明确窗口错误、相关改动未修好目标、目标通过但引入回归、循环或耗尽步数且无补丁。E4 等按归档归因口径解读，代码中的枚举名作事件类别标识。 [冻结题集校验清单](../data/swebench_verified_50.sha256) · [Week 4 验收与归因](devlog-week4.md) · [FIX-048](week4-fix.md#fix-048)

| 配置 | 通过 | 均步 | 缓存 | 采样费／每通过一题 | E1–E6 |
| --- | ---: | ---: | ---: | ---: | --- |
| V0.1，36 步、关思考、滑动遮蔽 | 24/50（48%） | 31.32 | 60.46% | ¥12.77／¥0.532 | 3/0/0/9/4/10 |
| V0.2 Core，40 步、全前缀、关思考 | 25/50（50%） | 30.04 | 96.37% | ¥8.39／¥0.336 | 2/0/0/6/1/16 |
| V0.2 同配置复跑 | 25/50（50%） | 31.62 | 96.77% | ¥8.90／¥0.356 | 2/0/0/14/1/8 |
| V0.3，开思考＋按需图＋65K 等组合 | 41/50（82%） | 30.20 | 95.76% | ¥14.56／¥0.355 | 2/0/0/6/0/1 |
| V0.4，加 Preflight | 44/50（88%） | 29.34 | 95.26% | ¥16.06／¥0.365 | 0/0/0/6/0/0 |
| V0.5，原顺序全量 `fixed` | 43/50（86%） | 30.18 | 95.91% | ¥43.43／¥1.010 | 1/0/0/6/0/0 |
| V0.5，原顺序 `early` | 43/50（86%） | 31.14 | 95.69% | ¥32.08／¥0.746 | 1/0/0/6/0/0 |
| V0.5，Preflight 首路 `early` 三池归档选择 | 44/50（88%） | 30.82 | 95.62% | ¥32.08／¥0.729 | 0/0/0/6/0/0 |

主线成绩 **24 → 25 → 41 → 44 → 44** 非递减。V0.2 同分两跑互换 **+8/-8**，并集 **33/50**，E4 和 E6 的变化提示只看总分会漏掉方差。V0.4 将 E1/E6 清零，六道剩余失败均为 E4。V0.5 原顺序两种回放均为 **43/50**；Preflight 首路的 `early` 把采样 **150 → 100**，在这一计费口径下单位通过成本仍高于 V0.4。 [FIX-048 消融矩阵](week4-fix.md#fix-048) · [FIX-046](week4-fix.md#fix-046)

| 同 V0.3 的三档模型 | 冻结 50 题单路 | 采样费／每通过一题 |
| --- | ---: | ---: |
| `deepseek-flash` | 41/50（82%） | ¥14.56／¥0.355 |
| `glm-5.3-flash` | 38/50（76%） | ¥17.57／¥0.462 |
| `qwen3.8-reasoner` 正式重跑 | 35/50（70%） | ¥47.99／¥1.371 |

同 V0.3 三路 Oracle **46/50**，将 DeepSeek 换入 V0.4 后 Oracle **47/50**，当时异构回放实交 `early` **44/50**、`fixed` **42/50**。前三个模型在同 Harness 比较；V0.4 换入后的并集用于衡量互补潜力。采样费按每百万未缓存输入／缓存输入／输出 Token **¥2／¥0.2／¥2** 计算。V0.4 对 V0.3 多花 **¥1.50**、净增 **3** 题，边际 **¥0.50/题**；V0.5 回放费用口径另列复现、验证和评审开销。 [Week 4 横评](devlog-week4.md) · [FIX-048 计费口径](week4-fix.md#fix-048) · [FIX-054 异构回放](week4-fix.md#fix-054)

### 源码精准定位

- 固定数据的完整性验证见 [scripts/run_week4_day5.sh L61–L69 · `verify_dataset`](../scripts/run_week4_day5.sh#L61-L69) · [scripts/run_week4_day6.py L65–L79 · `expected_sha256` / `hashlib.file_digest`](../scripts/run_week4_day6.py#L65-L79)。
- 运行结果分类标识与评测汇总见 [src/harness/eval/models.py L10–L17 · `FailureCategory`](../src/harness/eval/models.py#L10-L17) · [src/harness/eval/runner.py L128–L153 · `summarize_results`](../src/harness/eval/runner.py#L128-L153)。

### 面试官常见追问与防御话术

- **怎么检验优化有没有过拟合开发集？** “冻结 V0.4 Preflight，代码和 Prompt 改动均为 0。Held-out 50 与历史 30 题、开发集 50 题的 ID 均零重叠，单路拿到 **42/50（84.0%）**，比开发集 **44/50（88.0%）** 低 **4.0 个百分点**。全新 3 仓通过 **5/7**，`<1h` 题通过 **40/43（93.0%）**。” [盲测实证](architecture-and-benchmark-report.md#held-out-50-零调参盲测泛化验证)
- **V0.3 提升 16 题都来自开 Thinking？** “V0.3 同时改变推理开关、按需图和压缩配置。开关本身用 Week 3 同 Harness 实验回答，为 **13/30 → 21/30**。换到底座不同的 50 题仍要重新拆因。”
- **为什么不报 94% 为通过率？** “94% 是事后知道正误才能得到的候选覆盖。实际部署要用当时可见的复现和回归证据选解，报归档选择的 **44/50**，并把采样费用一起给出。”

## Q9（加分题） · 如何防止 Benchmark Data Leakage？

### 30 秒核心结论

用物理投影隔离评分数据。推理和验证入口只加载 `AgentTask` 的五个字段，分别是 `instance_id`、`repo`、`base_commit`、`problem_statement` 和 `docker_image`。主 Agent 从工作树发现代码和既有测试。独立复现以公开 issue 与干净基线制备，候选验证和打平评审都只能消费允许的证据。Gold/Empty 双对照属于独立评分流程，汇总数字用于质检。

### 本项目实测数据与对比

| 泄露路径 | 排查与处置 | 验收证据 |
| --- | --- | --- |
| `FIX-017`，直接透传 | 验证器曾收取从评分元数据派生的 `test_modules`，会将评分侧提示暴露给模型。批跑改用五字段对象，工作树门禁按实际补丁和测试行为记录验证 | 修复后 30 题护栏 **15/30**，后续零泄露 Boost **21/30**。历史带提示的护栏结果只用于诊断。合成回归覆盖真实批跑入口、工具 schema、模型请求和轨迹 |
| `FIX-044`，间接筛选 | 复现草案来自公开 issue，但制备时曾以 Gold 结果控制哪些草案能进入验证器。将导出收口到干净基线上的明确失败 | **35 条可用复现、15 题基线未确认**，评分仍覆盖 **50 题**，修复后原顺序双轨均 **43/50**。字段访问保护回归验证制备不会碰评分字段 |
| 候选验证与评审 | 既有回归从容器内文件列表按改动路径推断，按基线失败差集计新增回归。Reviewer 仅看公开题面、候选 Diff、相关文件名和验证状态或数量 | 客观排名打平才调用 Reviewer。没有可信复现时按证据层级处理，保留未知状态 |

[FIX-017](../fix.md#fix-017) · [FIX-044](week4-fix.md#fix-044) · [FIX-054](week4-fix.md#fix-054)

### 源码精准定位

- 字段白名单和构造新对象的入口见 [src/harness/eval/models.py L20–L33 · `AgentTask` / `EvalInstance`](../src/harness/eval/models.py#L20-L33) · [src/harness/eval/runner.py L105–L116 · `load_agent_tasks_jsonl`](../src/harness/eval/runner.py#L105-L116) · [scripts/run_agent_batch.py L188–L201 · `load_agent_tasks_jsonl`](../scripts/run_agent_batch.py#L188-L201)。
- 公开任务生成、基线制备和验证输入分别见 [scripts/prepare_week4_reproducers.py L45–L90 · `author` / `baseline`](../scripts/prepare_week4_reproducers.py#L45-L90) · [scripts/prepare_week4_reproducers.py L106–L119 · `baseline_failed`](../scripts/prepare_week4_reproducers.py#L106-L119) · [src/harness/eval/selector.py L281–L305 · `related_modules`](../src/harness/eval/selector.py#L281-L305) · [src/harness/eval/selector.py L386–L426 · `review_tied_candidates`](../src/harness/eval/selector.py#L386-L426)。
- 合成回归覆盖模型调用和轨迹，以及对评分字段的访问保护。 [tests/test_fix_regressions.py L473–L498 · `test_batch_does_not_expose_grading_inputs_to_verification`](../tests/test_fix_regressions.py#L473-L498) · [tests/test_week4_reproducers.py L13–L52 · `test_default_reproducer_export_does_not_read_official_answers`](../tests/test_week4_reproducers.py#L13-L52)。

### 面试官常见追问与防御话术

- **模型没看到答案，事先用 Gold 挑复现可以吗？** “挑选动作会改变候选验证器手里的信息，影响最后交哪个补丁，所以也属于实验信息泄露。导出只看公开资料和干净基线。”
- **如何证明零泄露？** “合成反例会把评分专用哨兵塞进输入，再扫描实际 prompt、schema 和轨迹，另用访问保护拦住制备期的评分字段读取。这个结论覆盖仓库的运行管线与数据边界。模型预训练是否记住公开数据是另一项评估，五字段投影无法判定。”

## Q10（加分题） · 怎样做单因子消融归因和负收益反转？

### 30 秒核心结论

我先写下假设、唯一开关和预期变化的过程指标，再冻结题集、模型、预算与评分规则，比较同一题的通过集合和失败轨迹。负收益先定位到首个失效环节，用可直接复测的修复反转；涉及两个改动就拆开验证，遇到思考深度与 Harness 的交互就报告条件效应。五个案例的证据强度分别标注。

### 本项目实测数据与对比

| 案例 | 负收益或失败轨迹 | 修复／对照与证据边界 |
| --- | --- | --- |
| 静态 RepoMap | Week 2 **17/30 → 12/30**，首轮索引挤占观察前的工作上下文 | Week 3 按需组 **22/30**，与同周全前缀持平、补到 `pytest-10356`。跨周提升包含底座变化。 [FIX-025](week3-fix.md#fix-025) |
| 滑动 Observation Masking | Boost **21/30**、缓存 **84.0%**，滚动改写旧观察使前缀失效 | 禁用后 **22/30**、**97.68%**、费用 **¥12.43 → ¥8.02**。先用缓存和未缓存输入验证机制，再看通过率的一题变化。 [FIX-021](week3-fix.md#fix-021) |
| 关 Thinking 与新 Harness 交互 | 新 Harness 关思考 **13/30**，低于旧 36 步基线 **17/30**。4 例回归和 4 例空补丁／死循环 | 同新 Harness 开思考 **21/30（+8/-0）**。这是新底座上的开关效应，完整交互量化还需要在旧底座也测开关两档。 [Week 3 拆因](devlog-week2-3.md) |
| 一票否决双门禁 | 单路 **22/30**，硬门禁回放 **10/30**。18 道弃权成空补丁，其中 12 道单路本来已通过 | 先按四层证据排序恢复 **22/30**，再加入同级 Diff Reviewer，归档三池 **23/30**，替换为 Preflight 支路的三池回放 **24/30**。**10/30 → 24/30** 是分步恢复。 [FIX-036](week3-fix.md#fix-036) |
| `FIX-051` 网关截断 | Qwen 正式 **31/50**，`edit_file` 参数错误 **228/249（91.6%）** | 尾括号窄恢复，所有保留轨迹 **2/77（2.6%）**，对齐评分轨迹 **2/73（2.7%）**。整批 **35/50（+9/-5）**，参数错误率直接验证根因，过题变化仍受生成方差影响。 [FIX-051](week4-fix.md#fix-051) |

按以下四步复用这套方法。

1. 用数据哈希与运行配置锁定输入，固定评分、模型、温度、种子（可控时）、预算和采样次数。预先写明什么变化算支持假设，哪些依赖或外网异常单列。
2. 每轮只换一个开关，记录逐题 `+/-`、费用、终止原因和一项机制指标，例如无缓存输入、参数解析失败或门禁弃权。对同配置复跑，估计噪声。需要判断交互时做完整的两因素四组。
3. 把失败定位到第一处异常，例如字段解析、上下文呈现、编辑或验证。用最小修复确认该指标先恢复，再复核通过集合。筛选策略尽量重放同一批候选，隔离生成波动。
4. 保留原结果，分别报告窄修复、后续组合和部署口径。把覆盖率、回归、成本及采样量放在同一张表，检查增量是否值得上线成本。

### 源码精准定位

- 可控开关和历史呈现见 [scripts/run_agent_batch.py L144–L166 · `--thinking` / `--with-repomap-tool`](../scripts/run_agent_batch.py#L144-L166) · [src/harness/context/manager.py L116–L143 · `keep_recent_observations`](../src/harness/context/manager.py#L116-L143)。
- 分层、决胜与参数恢复见 [src/harness/eval/selector.py L52–L73 · `tier`](../src/harness/eval/selector.py#L52-L73) · [src/harness/eval/selector.py L429–L455 · `primary_key`](../src/harness/eval/selector.py#L429-L455) · [src/harness/llm/client.py L327–L352 · `json.JSONDecodeError` / `repaired`](../src/harness/llm/client.py#L327-L352)。

### 面试官常见追问与防御话术

- **总分涨了，怎样排除撞运气？** “用同指纹 V0.2 两轮的 **+8/-8** 校准方差。看改动是否先改善预期过程指标，再看逐题效果是否在复跑中出现。单轮小差额保留为观察。”
- **消融选出的配置换一批题还能跑好吗？** “固定 V0.4 Preflight 做零调参盲测，Held-out 50 达 **42/50（84.0%）**，较开发集低 **4.0 个百分点**。全新 3 仓通过 **5/7**，`<1h` 题通过 **40/43（93.0%）**。这组结果检验整套配置的迁移表现，单因子增益仍由固定题集的对照实验估计。” [盲测实证](architecture-and-benchmark-report.md#held-out-50-零调参盲测泛化验证)
- **为什么不能把 10/30 到 24/30 全归给门禁？** “第一步四级分层恢复候选覆盖到 **22/30**。同级评审和换入 Preflight 改变了后续排序、候选来源。分别报告才能知道每步解决了哪个问题。”
