# Coding Agent Harness 学习笔记

## Week 1 · 从仓库修复到可复现评测

[执行计划](docs/week1-plan.md) · [实测、验证命令与踩坑记录](result.md)

这一周要建立一条可核对的因果链。给定固定问题和代码快照，模型在容器里产生补丁，评测器在独立环境中应用该补丁和官方测试，再用同一个实例 ID 把分数追溯到模型的操作。离线测试、真实网关联调、对照评测和批跑分别验证这条链路上的不同环节。

## Day 1 · 评测体系与本机环境

**如何选择评测集。** Full（2,294 题）覆盖原始任务范围，Lite（300 题）减少迭代成本，Verified（500 题）经过人工核查，适合作为本仓库抽取固定题集的起点。题集越小，越容易反复运行校验，也越容易被单题波动影响。因此，5 题用于验证链路，30 题用于后续同条件的版本比较。一次冒烟通过率描述的是这 5 题和当次配置。

**代码与依赖如何一起固定。** SWE-bench 将系统基础、仓库依赖、题目快照分别放在 Base、Environment、Instance 三层。Base 层包含通用系统工具，Environment 层准备特定时期的构建和测试依赖，Instance 层提供每题的代码快照。单独检出 `base_commit` 只能复原源码，历史依赖、编译产物和测试工具还需要对应环境。抽样优先复用环境层，运行仍按实例选择镜像。

**本地检查各自说明什么。** Python 虚拟环境和 pytest 检查宿主项目的依赖、导入与单元行为，Ruff 检查源码规则。Docker CLI 连接成功只证明守护进程可达。在 Apple Silicon 上，还要实际启动 `linux/amd64` 容器才能确认目标架构可运行。相关配置见 [pyproject.toml](pyproject.toml) 和[学习手册第 1 章](docs/coding-agent-study-guide.md)。

## Day 2 · Agent 范式与 V0.0 模块

**三种范式在本项目里的位置。** SWE-agent 的 ACI 把文件阅读、搜索、编辑做成边界明确的工具，降低自由文本操作的歧义。mini-swe-agent 的无状态命令思想体现在 Runtime，每次命令独立启动，但同一任务共用工作树。Agentless 把定位、修复、验证视为可分别分析的阶段。本仓库借用这个划分来读轨迹，代码仍由 Controller 动态决定调用顺序，最终验证交给官方评测。

| 模块 | 职责与设计取舍 |
| --- | --- |
| [Controller](src/harness/agent/controller.py) | 按轮调用模型和工具，把 Observation 放入下一轮上下文。步数、费用和连续重复调用分别约束运行长度、开销和循环。 |
| [ACI](src/harness/tools/aci.py) 与 [ToolRegistry](src/harness/tools/registry.py) | 分页读代码、聚合匹配，并在编辑时要求唯一匹配及 Python AST 可解析。语法合法只满足写入条件，业务正确性仍由测试判断。 |
| [Runtime](src/harness/runtime/base.py) | 统一命令、文件和 Git 操作。Local 适合离线验证与小型联调，Docker 为基准任务提供指定镜像和进程边界。 |
| [EventStream](src/harness/events/stream.py) | Controller 直接调用工具，事件流记录动作、观察和用量，JSONL 订阅者逐条持久化。这个结构能按步骤复盘模型决策。 |
| [RepoMapper](src/harness/repomap/mapper.py) | 可选地生成 AST 代码骨架，帮助定位文件与符号。模型仍通过 ACI 按需读取实现。 |

读 [Mock 修复测试](tests/test_agent_loop.py) 时，按“复现失败 → 编辑 → 复测 → 导出 diff”追踪状态变化。这个测试用脚本化模型响应验证组件的接线和输出，真实模型如何选文件、是否主动验证，要看网关联调和官方评测。

## Day 3 · 分层抽样与固定题集

**先定义后续对比的单位。** 每条样本以 `instance_id` 标识，通过 `repo`、`base_commit`、`image` 指向工作环境，通过 `problem_statement` 说明任务。官方补丁、测试补丁和 F2P/P2P 清单保存在评测数据中。批跑给模型的是问题描述和容器工作树，评测器单独读取参考补丁和测试信息。

**抽样如何权衡覆盖与镜像复用。** [抽样脚本](scripts/sample_swebench.py) 对 6 个仓库各选 5 题。候选先按实例 ID 排序，再用固定种子打乱。每个仓库优先填预定的难度档，档位缺题时从该仓库剩余候选补位。在可选候选中，优先选择已经用过的 `(version, environment_setup_commit)` 组合，再看该组合在候选池中的频次。这样既保留跨仓库覆盖，也减少为少量题目引入额外依赖层。冒烟集从 30 题里选 5 个不同仓库的样本，优先选较易且官方用例数量较少的题目。

**可复现依赖三道约束。** 上游数据固定修订和 Parquet 校验和，抽样固定种子，导出的两份 JSONL 有稳定序列化。脚本会核对已存在的文件，遇到内容不同就退出。固定题目后，后续可以把分数变化归因到待比较的实现或模型，同时记录镜像摘要、预算等会影响结果的条件。

## Day 4 · 先校准评测器，再测模型

**F2P 与 P2P 回答两个问题。** `FAIL_TO_PASS` 衡量目标问题是否解决，`PASS_TO_PASS` 衡量原有行为是否保持。SWE-bench 先在独立容器应用待评补丁，按官方定义注入测试补丁，再由官方逻辑读取测试日志判定每题是否解决。Pass@1 用解决实例数除以整个输入题集的实例数。

**负、正对照覆盖不同故障。** Empty 模式跳过模型补丁，仍执行官方测试。低分只能说明未通过，额外检查每题确实有预期 F2P 失败，才能证明测试跑到了应有的断言。Gold 模式应用官方参考补丁，验证镜像、补丁应用、测试运行和评分路径在已知正确输入上能够达成预期。两组对照使用同一题集和评测逻辑。

**保留机器可读的失败原因。** [评测脚本](scripts/run_swebench_eval.py) 使用官方 `run_instance`，汇总每题的状态、F2P/P2P 成败、耗时和日志目录。缺少预测、提交空补丁、应用补丁失败、超时、环境错误和测试未通过在汇总里有不同状态，最终分母仍覆盖整个输入题集。排查时按状态进入相应日志，比只看总分更容易定位故障所在。

## Day 5 · 上下文工程与 LLM 网关

**上下文是每轮调用的工作记录。** 固定系统指令，并尽量复用早期消息前缀，为提示词缓存创造条件。随着代码片段和测试日志增加，模型需要在更多噪声中找回关键线索。 [ContextManager](src/harness/context/manager.py) 保留最近的工具结果，对更早且较长的 Observation 加占位符，原始记录仍可复盘。旧消息被遮蔽时，缓存前缀也会从该位置发生变化。Compaction 接口接收外部生成的结构化摘要，任务执行路径未自动触发这一接口。

**网关兼容性要逐项验证。** [客户端](src/harness/llm/client.py) 将 `tool_calls` 转为内部调用对象，保留调用 ID，用于将工具结果写回对应消息。计费读取输入、缓存和输出 Token。DeepSeek 的 `prompt_cache_hit_tokens` 优先，字段缺失或为 null 时解析 OpenAI 风格的 `prompt_tokens_details.cached_tokens`，并把缓存数限制在输入 Token 范围内。HTTP 限流、超时和服务端错误走带退避的重试，常见的请求或认证错误会直接返回。

**区分费用与停止时机。** 估算费用是未命中输入、命中输入和输出三部分按独立费率加总。控制器收到该轮用量后检查累计费用，再决定是否运行模型刚请求的工具。费用上限约束的是继续执行的决定，最终费用以已收到的用量为基础。 [网关单元测试](tests/test_llm_client.py) 覆盖工具调用、两种缓存字段和环境配置默认值。

## Day 6 · 容器批跑、补丁导出与评测交接

**每题是一个独立的执行单元。** [批跑脚本](scripts/run_agent_batch.py) 读取任务，创建指定官方镜像的容器，检查 Git 基线，并为该题创建独立 Controller 和轨迹。每轮工具调用在 `/testbed` 独立执行，Conda 的 `testbed` 路径由 Runtime 每次注入，工作树上的文件修改由容器保留。批跑把步数限制在最多 20 步，单题费用阈值限制在最多 $0.15。

**将交互输出与交付文件分别处理。** 命令输出提供给模型时可以头尾截断，读取文件和导出补丁需要完整内容。 [Docker Runtime](src/harness/runtime/docker.py) 用临时 Git index 从容器初始 HEAD 计算差异，覆盖已暂存、未暂存和未被忽略的新增文件。某些官方镜像以 `base_commit` 的直接子提交作为初始 HEAD，Runtime 先核对父提交以及约定的提交说明，再以镜像实际起点导出。源码搜索交给容器内单次执行，避免为每个文件单独发起 Docker 调用。

**输出契约给评分和复盘提供共同标识。** `predictions.jsonl` 向评测器传递 `instance_id`、`model_name_or_path`、`model_patch`。 `results.jsonl` 记录每题状态、步数与费用，逐题轨迹保存模型回复、动作和观察。结果写完逐题刷新，三类文件通过实例 ID 对应。官方评测在各自容器运行，从导出的补丁重新构造候选修复。

## Day 7 · 复盘方法与交付核对

**从分数逆向定位到动作。** 先从评分报告确定任务处于哪种状态，再看预测文件确认是否有补丁，最后沿事件流寻找首个影响最终结果的操作。编辑是否成功、命令是否把真实测试退出码传回、验证是否覆盖完整行为，都要分别从工具观察和官方日志核对。缓存命中率按总命中输入除以总输入计算，复盘时结合每题成本、步数和日志长度理解差异。

**验收以可追溯的证据为准。** 对照报告、真实评分、预测文件和轨迹需要使用同一题集及实例 ID。镜像检查逐题核对平台与摘要。项目测试验证 Harness 自身，官方评分验证模型补丁在基准中的效果。提交记录和两个远端的分支 SHA 用于核对分发状态。实际结果和排查证据见 [result.md](result.md)。

## Week 2 · 冻结 30 题基线与首轮消融

**这一周把冒烟链路变成可比较的实验。** 先用固定题集和对照评测确认什么能稳定出分，再比较步数预算、静态地图、提交护栏和上下文策略。批跑、评分与噪声审计分别留下记录，便于追溯模型、执行与环境三方面的失败。本周按阶段合并记录。 [总执行计划](plan.md) · [修复台账](fix.md) · [项目进展](docs/progress.md)

## Day 1–2 · 从冒烟集扩展到冻结 30 题

**扩大题集后重新校准评测器。** Week 1 的 5 题对照验证了小样本链路。扩到冻结 30 题后，历史依赖的构建方式、证书和网络路由都能改变评分。禁用 pip 构建隔离后，默认网络下 Gold 取得 26/30，四道 Requests 题留下连接超时或证书错误的证据。已知正确修复的评分有助于把环境问题从模型结果中识别出来。 [Week 1 结果](result.md) · [FIX-012](fix.md#fix-012) · [项目进展](docs/progress.md)

**去噪分母由独立对照决定。** 20 步首轮 V0.1 为 10/30，按当时的审计另报 10/27。默认网络的 Gold 结果与隔离网络的表现有差别，Week 3 用新增对照把子集统一为 26 题。原始成绩与旧审计仍有复盘价值，候选补丁的成绩也无需参与决定哪些题要排除。 [评测入口](scripts/run_swebench_eval.py) · [对照审计脚本](scripts/audit_swebench_controls.py) · [FIX-012](fix.md#fix-012)

**批跑和评分都需要逐题容错。** 本机通过隧道控制远端 Docker，生成与官方评分分别运行。评测脚本记录连接错误、超时、测试失败等不同状态，并支持从已落盘的结果续跑。Docker 调用环境保护回环地址的 `NO_PROXY` 设置，避免本地转发请求误走代理。 [评测入口](scripts/run_swebench_eval.py) · [Docker 调用环境](src/harness/runtime/docker_env.py) · [FIX-001](fix.md#fix-001) · [FIX-003](fix.md#fix-003)

## Day 3–4 · 36 步基线与分组选项

**增加步数给定位、编辑和验证留出余量。** [批跑脚本](scripts/run_agent_batch.py) 将步数和费用改为可配置，并支持并发和续跑。补齐异常实例后，36 步基线为 17/30，28 题交出非空补丁。相较 20 步首轮，两轮间还修复了执行链路，因此这两个分数适合标记历史进展，无法单独量化步数的贡献。 [FIX-004](fix.md#fix-004) · [FIX-013](fix.md#fix-013)

**四组共享题集、模型和基本预算。** 归档使用 `deepseek-flash`、36 步、关闭 Thinking。生成通常为 3 路，基线的异常实例用单路续跑，评分统一为 4 路。下表同时列出原始评分与 Week 3 按新版审计重算的结果，选项指当时的实现。 [实验配置与评分](docs/progress.md) · [FIX-013](fix.md#fix-013)

| 组别 | 当时的配置差异 | 官方 30 题 | 新版去噪 26 题 |
| --- | --- | ---: | ---: |
| 36 步基线 | 默认选项 | 17/30 | 16/26 |
| RepoMap | `--with-repomap`，启动时附加静态地图 | 12/30 | 11/26 |
| Guardrails | `--with-loop-recovery --with-verification` | 16/30 | 15/26 |
| Compaction | `--with-compaction`，同时停用滑动遮蔽 | 15/30 | 14/26 |

**打开选项后还要检查机制是否触发。** 静态地图让简单任务也承担前置阅读成本。Guardrails 同时启用循环恢复和提交验证，分数只反映组合效果。Compaction 组阈值为 60K，30 条轨迹均无压缩事件，这组结果主要反映关闭遮蔽后的历史增长与前缀复用。 [FIX-007](fix.md#fix-007) · [FIX-008](fix.md#fix-008) · [FIX-019](fix.md#fix-019)

## Day 5–7 · 观察遮蔽、缓存价差与批跑收口

**遮蔽同时影响记忆和缓存。** [ContextManager](src/harness/context/manager.py) 在构建请求时替换较早且过长的工具结果，原始消息仍保留。窗口向前移动时，旧 Observation 变成占位文本，缓存可复用的前缀随之变化。Week 2 无遮蔽组命中率由约 66.8% 升到 95.9%，累计输入也从 5.61M 增到 8.66M，循环由 1 题增到 6 题。容量、可见证据与命中量需要同时观测。 [FIX-019](fix.md#fix-019)

**费用需要经过核实的费率。** 当时三项网关费率配置为零，日志的零金额无法反映支出，费用熔断也没有有效依据。Week 3 核实未缓存输入与缓存输入的单价之比为 10:1，才有条件把输入量和费用分开验证。后文的 Week 2 人民币基线采用事后统一重算口径。 [FIX-011](fix.md#fix-011) · [Week 3 成本对照](docs/week3-fix.md)

**测试失败、命令超时和补丁丢失需要分别处理。** 管道最后一段成功可能掩盖前段测试失败，启用 `pipefail` 才能把失败带回工具观察。远端一条命令超时也可能只是连接异常，Runtime 将超时映射为退出码 124 并保留容器，导出 diff 超时会再尝试一次。基线因此可以只补失败实例，再对完整的预测集合评分。 [FIX-005](fix.md#fix-005) · [FIX-015](fix.md#fix-015) · [Docker Runtime](src/harness/runtime/docker.py)

**失败归因要回到实际动作。** 评分状态、预测与工具事件可以区分定位偏差、编辑失败、上下文超限、目标行为仍失败、回归、循环或步数耗尽。终止状态和补丁质量是两个观测量，碰到步数上限时可能已有有效修复，非空补丁也可能夹带测试或临时产物。 [FIX-013](fix.md#fix-013) · [FIX-016](fix.md#fix-016) · [失败归因背景](docs/coding-agent-study-guide.md)

## Week 3 · 零泄露固化、单因子拆因与独立择优

**这一周把首轮消融的问题拆成可验证的环节。** 先审计推理与评分的输入边界，再用同题集对照 Thinking 和前缀策略，最后验证地图、只读探索和候选筛选各自能提供什么证据。 [执行计划](docs/week3-plan.md) · [修复台账](docs/week3-fix.md) · [阶段开发日志](docs/devlog-week2-3.md)

## Day 1 · 收口 36 步实验与噪声审计

**把 Week 2 的四组结果封为参考点。** Docker 执行修复、可选消融框架与基线记录按主题归档。最后补齐的 Compaction 组为 15/30，零压缩事件为下一轮检验触发阈值提供了直接线索。 [Week 3 计划](docs/week3-plan.md) · [FIX-010](fix.md#fix-010) · [FIX-013](fix.md#fix-013)

**用网络隔离复核异常样本。** 新版审计合并冻结题集的 Gold 和 Empty 以及 Requests 隔离对照，默认对照有 26/30 符合预期。Week 3 并列报告 30 题全量与固定 26 题去噪结果。已知噪声样本的超时单独记录，干净样本的超时仍是基础设施诊断信号。 [项目进展](docs/progress.md) · [FIX-020](docs/week3-fix.md#fix-020) · [评测辅助函数](src/harness/eval/runner.py)

## Day 2 · 工作树门禁、18K 压缩证伪与人民币计费

**在加载入口切开推理和评分。** 推理通过 `AgentTask` 投影取得实例 ID、仓库、基线提交、公开问题描述和镜像。早期门禁曾从评测元数据取得官方测试文件路径，后来改为按工作树识别需恢复的既有测试和临时产物。评测专用材料留在独立评分链路。修复后的护栏组为 15/30，去噪 14/26。 [任务模型](src/harness/eval/models.py) · [任务加载器](src/harness/eval/runner.py) · [FIX-017](fix.md#fix-017) · [Week 3 计划](docs/week3-plan.md)

**把通过的验证绑定到源码变更。** [VerificationGate](src/harness/tools/verification.py) 要求有源码改动和针对当前源码差异的成功测试证据，识别到既有测试被改或有临时文件时要求清理。哈希只取源码 diff，清理附带文件后证据仍可复用，继续改源码则须重新验证。局部测试的覆盖取决于实际选择的模块，独立 Verifier 和官方评分各自重新判断。 [FIX-018](fix.md#fix-018)

**降低阈值后暴露了规则压缩的信息损失。** 18K 实验记录 12 次压缩，仅过 10/30，出现 5 次循环和 6 份空补丁。旧摘要丢失已读代码和失败尝试，模型不得不重复定位。随后把阅读窗上限从 150 行调到 300 行，近期观察保留量从 5 条调到 16 条，遮蔽阈值从 600 字符调到 3,000 字符，并保护编辑结果和工作树 diff。加入工程提示与 Thinking 后，组合配置为 21/30、去噪 20/26，空补丁和循环均为零。这个组合结果为 Day 3 拆因提供对照。 [FIX-019](fix.md#fix-019) · [Week 3 计划](docs/week3-plan.md) · [ACI](src/harness/tools/aci.py) · [ContextManager](src/harness/context/manager.py)

**接通网关用量和统一计费。** 每百万未缓存输入、缓存输入和输出 Token 分别为 ¥2、¥0.2、¥2。配置将 CNY 费率折成内部使用的 USD，有显式 USD 费率时优先采用。控制器收到响应后检查累计费用，统一口径下组合组为 ¥12.43。开启 Thinking 时客户端把输出预算下限设为 16,384 Token，控制器对无工具调用的截断响应提示继续，避免误记为正常结束。 [费用配置](src/harness/config.py) · [网关客户端](src/harness/llm/client.py) · [Controller](src/harness/agent/controller.py) · [Week 3 计划](docs/week3-plan.md)

## Day 3 · 单因子拆因与全前缀高缓存

**先固定新 Harness，再只改变 Thinking。** 40 步新 Harness 在关 Thinking 时为 13/30，打开后为 21/30，逐题新增 8 道通过、无丢失。旧 36 步基线的 17/30 是历史参考，阅读窗、提示词和预算同时变化的跨版本比较无法分别量化这些因素。 [四组拆因矩阵](docs/week3-fix.md)

**再固定 Thinking，只改变滑动遮蔽。** 将 `HARNESS_KEEP_RECENT_OBSERVATIONS` 设为 0 后，已有工具结果继续参与后续调用，稳定前缀可以反复命中缓存。总输入由 22.46M 增到 27.25M，未缓存输入却从 3.59M 降到 0.63M。命中率从 84.00% 升至 97.68%，费用从 ¥12.43 降至 ¥8.02，分数达到 22/30、去噪 21/26。 [FIX-021](docs/week3-fix.md#fix-021) · [ContextManager](src/harness/context/manager.py)

**把采样互补与实际择优分开度量。** 有遮蔽和全前缀两次采样的通过并集为 23/30、去噪 22/26，比任一单路都高。Oracle 需要事后知道哪份补丁通过官方评分，只说明已有候选里存在正确解，实际交付取决于独立验证能否选中它。 [Week 3 计划](docs/week3-plan.md) · [拆因复盘](docs/week3-fix.md)

## Day 4 · 按需 RepoMap 与语义 Compaction

**地图的开销留到确实需要它的步骤。** 按需 `get_repo_map` 将关注文件、查询和输出预算交给 [RepoMapper](src/harness/repomap/mapper.py)。实现用 Tree-sitter 提取 Python 符号定义与引用，按个性化 PageRank 排序，输出有预算限制的符号骨架。主 Agent 再读取实际实现。按需组为 22/30、去噪 21/26，首轮仅 1/30 调用，证据主要来自个别任务。 [ACI](src/harness/tools/aci.py) · [FIX-007](fix.md#fix-007) · [FIX-025](docs/week3-fix.md#fix-025)

**语义压缩作为长窗口安全阀。** 开启后，[ContextManager](src/harness/context/manager.py) 根据序列化历史与工具 schema 的字节量估算请求长度，默认阈值为 65K。独立模型请求根据较早历史和工作树差异生成四段摘要，分别保留关键位置、差异、已证伪尝试和剩余验证边界。成功后用摘要替换旧段，保留初始任务与最近 6 轮原文。 [默认配置](src/harness/config.py) · [Controller](src/harness/agent/controller.py) · [FIX-008](fix.md#fix-008)

**压缩失败也需要冷却。** 当前实现按 6 轮冷却，并检查历史增长和旧段大小。摘要须结构完整，实际节省的字节数须至少达到旧段的四分之一且不低于 512 字节。失败时保留历史并推迟下次尝试。历史复验同时引入压缩护栏和空响应纠偏，在 4 题中恢复 2 道通过，单项贡献留在组合结果中。 [FIX-023](docs/week3-fix.md#fix-023) · [FIX-024](docs/week3-fix.md#fix-024) · [ContextManager](src/harness/context/manager.py)

## Day 5 · 只读 Explorer 与单写多读

**通过工具白名单划定写入权。** [Explorer](src/harness/agent/explorer.py) 共享工作树视图，另建对话，只暴露 `search_code`、`view_file`、`get_repo_map`。子任务最多 8 步，报告给出根因候选、相对路径与行号、关联符号及未决问题。格式检查能约束证据的形状，主 Agent 负责核对引用、写入与验证。子任务用量和事件并入父任务。 [工具注册器](src/harness/tools/registry.py) · [Controller](src/harness/agent/controller.py) · [多 Agent 背景](docs/coding-agent-study-guide.md)

**按需模式与前置模式的调用机会不同。** `tool` 模式由主 Agent 决定何时委派，首轮 30 题零调用，22/30 的结果无法衡量 Explorer 的贡献。`preflight` 在主循环前主动探索，成功报告才附到初始任务，失败时主 Agent 继续运行。报告拒绝原因会进入后续无工具报告请求。修复后定向 6 题都给出合法报告。 [FIX-026](docs/week3-fix.md#fix-026) · [FIX-030](docs/week3-fix.md#fix-030) · [网关报告模式](src/harness/llm/client.py)

**定位只覆盖修复链的一段。** Explorer 有助于列出调用方和相邻实现，修改后仍需分别检查目标问题和兼容性。Week 3 将前置探索用于独立采样支路，把报告可用率、回归证据和最终得分分别评估，为 Day 6 提供互补候选。 [Week 3 计划](docs/week3-plan.md) · [FIX-027](docs/week3-fix.md#fix-027)

## Day 6 · Best-of-3 与独立 Verifier

**两道门禁分别检验回归和复现。** [Selector](src/harness/eval/selector.py) 按源码改动推断仓库里已有的整模块测试，在干净基线和应用候选的独立沙箱中比较失败集合，新增失败计为回归。复现门禁要求独立脚本在干净基线明确失败、应用候选后通过。选择器根据局部证据排序，最终用官方离线评分核对。 [候选筛选入口](scripts/select_verified_patches.py) · [FIX-031](docs/week3-fix.md#fix-031)

**证据缺失时分层保留候选。** 初版强制双门通过，归档池交出 18 份空补丁，仅得 10/30。现在先清理附带差异，再按证据给可评估的源码候选分层。空补丁、无可用源码或明确无法应用的补丁无有效层级。 [Selector](src/harness/eval/selector.py) · [FIX-036](docs/week3-fix.md#fix-036)

| 层级 | 候选证据 |
| --- | --- |
| Tier 1 | 既有测试无新增失败，独立复现通过 |
| Tier 2 | 独立复现通过，回归状态未验证 |
| Tier 3 | 既有测试无新增失败，复现未通过或无可用证据 |
| Tier 4 | 弱证据兜底，已确认回归也在此层，同层优先无已知回归者 |

**Reviewer 只处理领先候选的平局。** 排序先比较验证层级、回归证据和第一层的复现通过数。启用 Reviewer 后，它用公开 issue、候选源码 diff、改动路径和门禁摘要作判断，请求失败或选择无效时回到启发式排序。归档池加 Reviewer 为 23/30，含 Preflight 的三池为 24/30、去噪 23/26，达到该三池的干净题 Oracle。 [Selector](src/harness/eval/selector.py) · [FIX-036](docs/week3-fix.md#fix-036)

**同仓库任务错峰能减少构建争抢。** WSL2 扩容后的 6 路冷评按仓库队列轮转提交任务，30 题同并发墙钟从 579.0s 降至 319.6s。提交顺序得到改善，实际完成时间仍由构建和测试决定。Docker SDK 复用执行连接，Controller 对同轮满足条件的纯只读调用并发执行并按调用顺序回填，写操作仍串行。 [错峰调度](src/harness/eval/runner.py) · [Docker 执行连接](src/harness/runtime/docker_exec.py) · [Controller](src/harness/agent/controller.py) · [FIX-032](docs/week3-fix.md#fix-032) · [FIX-034](docs/week3-fix.md#fix-034)

## Day 7 · CLI、隧道自愈、CI 与跨模型初验

**CLI 与基准择优使用各自的证据。** `solve` 支持 Local 或 Docker、预算、地图、探索、压缩和多次尝试。`repomap` 优先使用排序地图，缺少依赖时可回退 AST。本地多次尝试按检查点隔离及恢复原工作树，CLI 依据完成状态、相同补丁共识和补丁大小选取结果。基准双门禁由独立的 [Best-of-K 编排](scripts/run_best_of_k.py) 执行。 [CLI](src/harness/__main__.py) · [Local Runtime](src/harness/runtime/local.py)

**连接恢复放在容器启动边界。** [隧道工具](scripts/win_docker_tunnel.sh) 管理本地转发。Runtime 启动时遇到瞬态错误或超时会清理可能残留的容器，退避后用 `docker info` 探活再重试，确定性启动错误直接返回。批任务仍用逐题结果和续跑处理后续中断。 [Docker Runtime](src/harness/runtime/docker.py) · [Week 3 计划](docs/week3-plan.md)

**CI 验证 Harness，官方评测验证候选。** 主分支 Push 和 PR 触发 [CI](.github/workflows/ci.yml)，安装开发和 RepoMap 依赖，运行 Ruff 与项目测试。同一套全前缀 40 步配置在 `glm-5.3-flash` 上取得 20/30、去噪 19/26，缓存 95.47%，统一口径费用 ¥9.81。这给出了 30 题跨模型参考点，50 题等条件横评留待 Week 4。 [阶段开发日志](docs/devlog-week2-3.md) · [项目进展](docs/progress.md)

## Week 4 · 50 题离线基准、单路演进与早停回放

**这一周检验扩大题集后，单路与多路分别带来什么。** 先用离线双对照准入 50 题，再用同一题集测量 V0.1 至 V0.4 的变化，最后固定归档候选池，观察验证信号、候选顺序和早停如何影响实际交付。 [执行计划](docs/week4-plan.md) · [修复台账](docs/week4-fix.md) · [项目进展](docs/progress.md)

## Day 1–2 · 锁定 50 题基准与预热镜像

**把无外网噪声变成准入条件。** 以固定种子保留 Week 3 的 26 道干净题，再分层补入 24 题，覆盖 9 个仓库。`--network none` 下逐题要求 Gold 能通过、Empty 能产生可评分的预期失败。首批 4 道候选因外网依赖、既有失败或无可评分输出被同仓候补替换。最终 Gold 50/50、Empty 0/50，台账记录零外网噪声、零超时。这个结论适用于锁定镜像和本次离线对照条件。 [50 题准入脚本](scripts/qualify_swebench_50.py) · [采样脚本](scripts/sample_swebench.py) · [Week 4 计划](docs/week4-plan.md)

**镜像预热和题集校验分别固定环境与样本。** 在远端预拉 `linux/amd64` 实例镜像，遇到本地缺失的两个 Matplotlib 实例，从官方归档恢复并核对镜像层，再执行对照。最终题集锁定 SHA-256，后续评分沿用同一题目和镜像。提前检查镜像，能把拉取失败和依赖准备耗时同候选的测试结果分开。 [镜像预拉脚本](scripts/pull_images.py) · [Week 4 台账](docs/week4-fix.md)

**把仓库错峰从评测扩展到生成。** 评分曾出现两次瞬时中断，重试与断点续跑负责恢复执行，按仓库轮转则减少重任务集中占用同一时段。两项措施分别作用于连接异常和资源争用。生成批跑也接入 `interleave_by_repo()`，并开始统一显示 CNY 报告费用，便于同评分矩阵核对。 [批跑入口](scripts/run_agent_batch.py) · [错峰函数](src/harness/eval/runner.py) · [FIX-038](docs/week4-fix.md#fix-038) · [FIX-040](docs/week4-fix.md#fix-040)

## Day 3–4 · V0.1 至 V0.4 单路消融与根因

**V0.1 是在较新快照上套用旧参数的基线。** `d68fb01` 已含更宽的阅读窗和更重的检查提示，50 题基线仍用 36 步、近期保留 5 条且超过 600 字符可遮蔽、关闭 Thinking 和软循环恢复。24/50 中有 11 道在用尽步数后仍通过，说明是否主动 `finish` 与官方正确性需要分别观察。6 道硬循环终止全部来自新 24 题且交出空补丁。遮蔽改写前缀以及模型在低步数内反复复现，是台账记录的主要解释。 [FIX-037](docs/week4-fix.md#fix-037)

**V0.2 首先恢复前缀复用，搜索和编辑效率仍受限。** 保持关 Thinking，改为全前缀、40 步、`pipefail` 和软循环恢复。两轮同配置都得 25/50，缓存分别为 96.37% 和 96.77%，费用降为 ¥8.39 和 ¥8.90。后一次运行 25 道未过题里有 8 道从未编辑，发生编辑的失败题也常在后段才动手。两轮同分却互换 8 道通过、8 道失分，通过并集达 33/50，说明总分稳定时逐题仍有采样波动。 [Week 4 台账](docs/week4-fix.md) · [Controller](src/harness/agent/controller.py)

**V0.3 提升推理预算，并加回按需结构信息和长窗口护栏。** 同一次升级开启 Thinking、按需地图和 65K 语义压缩，单路达到 41/50，循环为零，空补丁剩 1 份。Week 3 的 Thinking 对照支持推理深度是关键因素，但 Week 4 的版本差同时包含多个开关。旧 26 题的 `run_command` 累计耗时降 43.9%，与收窄测试范围的提示一起验收。仓库仍记录了单条命令长尾，当前 ACI 校验超时参数为正整数，Docker 按请求时长执行超时处理，统一硬上限留待后续。 [批跑配置](scripts/run_week4_day3.sh) · [ACI](src/harness/tools/aci.py) · [FIX-033](docs/week3-fix.md#fix-033) · [FIX-041](docs/week4-fix.md#fix-041)

**V0.4 单独加入 Preflight，减少主循环重复定位。** 单路官方成绩 44/50（88.0%），较 V0.3 新增 3 道通过且无失分，旧 26 题和新 24 题各通过 22 道。50 题均有合法探索报告，主 Agent 的 `search_code` 从 215 次降到 105 次，空补丁和循环均为零。Sphinx 的剩余失败表明，定位到相关模块后仍可能修错边界条件或引入回归。当前只有一轮 `temperature=0.0` 的 V0.4 全量记录，同策略方差有待补测。 [Explorer](src/harness/agent/explorer.py) · [FIX-043](docs/week4-fix.md#fix-043) · [FIX-049](docs/week4-fix.md#fix-049)

## Day 5 · V0.5 双门禁、Reviewer 与零泄露早停

**同一组三池用于比较固定三路与早停。** 复用 V0.3 和 V0.4，补采 `temperature=0.4` 的第二路全前缀。三池分别为 41/50、44/50 和 42/50，通过并集为 45/50。固定轨统一择优，早停轨每阶段验证仍待处理的题，选中 Tier 1 就锁定当前补丁并跳过后续候选，其余题继续到最后一阶段。Reviewer 仅处理领先候选之间的平局。 [Day 5 编排](scripts/run_week4_day5.sh) · [Best-of-K](scripts/run_best_of_k.py) · [Week 4 台账](docs/week4-fix.md)

**独立复现的来源和准入条件都要审计。** 早期复现导出曾用 Gold Patch 做过滤，[FIX-044](docs/week4-fix.md#fix-044) 将该轮从正式对照中移除。现在新草稿只依据仓库名与公开 issue，明确由干净、离线基线复现失败才导出，也可读取明确提供的既有独立复现，并重新跑基线。超时、截断或异常属于未验证。草稿检查点按公开任务、输入复现、提示与沙箱配置绑定。50 题中导出 35 条复现，余下 15 题仍参加官方评分。按原顺序重放，固定与早停均为 43/50，通过集合一致，采样计数从 150 降至 102。 [复现导出脚本](scripts/prepare_week4_reproducers.py) · [Selector](src/harness/eval/selector.py)

**优先回放更强的首路能改变早停结果。** `--preflight-first` 将归档顺序换为 V0.4、第二路全前缀、V0.3。该轮固定三路为 43/50，早停为 44/50（88.0%），比同轮固定轨多过一题。首路锁定 25 题，其中 23 题官方通过，早停精确率为 92.0%，仍有 2 例假阳性。台账计入 100/150 次采样，后两路少 50 次，估算省 ¥11.34。阶段之间复用按任务与验证输入隔离的基线证据和按补丁摘要索引的候选判定。此次验证耗时固定轨 25m33s、早停轨 26m02s，仍需同输入缓存开关对照及真实线上成本验收。 [FIX-035](docs/week3-fix.md#fix-035) · [FIX-045](docs/week4-fix.md#fix-045) · [FIX-046](docs/week4-fix.md#fix-046) · [验证缓存入口](scripts/select_verified_patches.py)

**Sphinx 暴露了模块匹配和同层择优的两个边界。** Napoleon 源文件原先匹配不到已有回归模块，复现通过的候选只能落在 Tier 2。修复保留精确名称优先，未命中时再用下划线拼接包内路径匹配。匹配恢复后，基线与候选仍可能含相同失败，门禁只检查新增失败，因此全量重放中三份候选仍可同时进入 Tier 1。定向与全量重放的 Reviewer 选择不同，说明补齐回归证据有助于比较，仍无法保证择优命中官方正确解。 [模块匹配与排序](src/harness/eval/selector.py) · [FIX-047](docs/week4-fix.md#fix-047)

## Day 6–7 · 进行中 / 待补

**Day 6 的定向攻关待补。** 周计划安排 `qwen3.8-reasoner` 与 `smart/reasoning` 复测剩余难题，检验跨类和跨文件边界能否被重型推理模型识别。工作区的 Day 6 编排已定义定向组和全量组，分别安排生成与离线评分，正式成绩待补。V0.4 的第二温度采样或剩余 6 题定向补测也仍待官方结果，目的是估计同策略方差和不同候选池的互补程度。 [Week 4 计划](docs/week4-plan.md) · [Day 6 编排](scripts/run_week4_day6.py) · [FIX-022](docs/week3-fix.md#fix-022) · [FIX-049](docs/week4-fix.md#fix-049)

**Day 7 的横评与阶段复盘待补。** 计划固定 V0.3 全前缀 Harness，对照 `deepseek-flash`、`glm-5.3-flash` 与 `qwen3.8-reasoner` 的通过率、缓存、步数、墙钟和人民币成本，再评估异构候选是否互补。Week 3 的 GLM 30 题结果可作背景，Week 4 的同条件横评、异构择优与阶段收口尚无正式结论。 [Week 4 计划](docs/week4-plan.md) · [项目进展](docs/progress.md)

## 跨周总结

**先用对照证明分数可解释。** Week 1 用 Empty 和 Gold 校准冒烟链路，Week 2 在冻结 30 题中发现默认网络噪声，Week 3 固定去噪分母，Week 4 把离线双对照用于题目准入。比较之前应固定题集、镜像和评分口径，并按状态追溯超时或环境错误。 [Week 1 结果](result.md) · [项目进展](docs/progress.md) · [Week 4 计划](docs/week4-plan.md)

**单因子对照、逐题变化和重复采样回答不同问题。** Week 3 先隔离 Thinking，再隔离遮蔽，能给出更清楚的因果线索。Week 4 V0.3 同时调整多个开关，适合判断整组配置是否可用。V0.2 两轮同分但通过集合不同，因此总分之外还应看新增、丢失、并集和失败状态。 [Week 3 台账](docs/week3-fix.md) · [Week 4 台账](docs/week4-fix.md)

**上下文容量、可见证据与成本一起衡量。** 全前缀保留过去的代码和观察，也让便宜的缓存输入占比提高。语义压缩在长窗口下用一部分精确信息换取空间，适合按触发、缩减和恢复效果检验。RepoMap 与 Explorer 将定位工作限制在有任务证据的范围，子任务可以读同一棵树，主 Agent 保持唯一写入责任。 [阶段开发日志](docs/devlog-week2-3.md) · [ContextManager](src/harness/context/manager.py) · [Explorer](src/harness/agent/explorer.py)

**验证器需要同时观察误杀和假阳性。** 缺少模块或复现时全量弃权会丢掉正确候选，轻量复现和已有模块覆盖偏窄时又会放过半成品。分层保留弱证据候选，用 Reviewer 处理平局，再用官方评分核对实际择优与早停，才能看清三池 Oracle、通过率和采样量分别改善了多少。 [FIX-036](docs/week3-fix.md#fix-036) · [FIX-046](docs/week4-fix.md#fix-046) · [FIX-047](docs/week4-fix.md#fix-047)

**零泄露需要覆盖输入、验证与产物。** 主 Agent、地图、Explorer、独立复现和 Reviewer 都依据公开问题、当前工作树或候选自身的证据。官方参考与测试信息留在评分链路。沿任务投影、提示、工具观察、验证缓存和导出文件检查数据来源，才能防止由旧脚本或缓存重新引入评测信息。 [FIX-017](fix.md#fix-017) · [FIX-044](docs/week4-fix.md#fix-044)

**同表汇总时保留分母与费用边界。** 下表的成本按统一人民币费率估算。Week 3 以固定 26 题并报去噪结果，Week 4 使用通过离线双对照的独立 50 题集。V0.5 只列归档回放计入的采样费用，复现准备、验证和 Reviewer 费用另计。破折号表示该对照没有统一可比的费用值。 [Week 3 拆因与择优记录](docs/week3-fix.md) · [FIX-048](docs/week4-fix.md#fix-048)

| 阶段与配置 | 关键改动 | 官方通过率 | 去噪 26 题 | 采样费用 | 结论 |
| --- | --- | ---: | ---: | ---: | --- |
| Week 2 V0.1（36 步） | 统一步数基线 | 17/30（56.7%） | 16/26 | ¥4.74 | 同题集消融参考点 |
| Week 3 Boost | 新 Harness 与 Thinking | 21/30（70.0%） | 20/26 | ¥12.43 | 组合改动清除空补丁和循环 |
| Week 3 全前缀 | 停用滑动遮蔽 | 22/30（73.3%） | 21/26 | ¥8.02 | 缓存 97.68%，以更长历史换取低未缓存输入 |
| Week 3 Best-of-3 | 含 Preflight 的三池与 Reviewer | 24/30（80.0%） | 23/26 | — | 达到该三池的干净题 Oracle |
| Week 4 V0.1 | 较新快照上的旧参数 | 24/50（48.0%） | — | ¥12.77 | 循环和步数耗尽是主要失分线索 |
| Week 4 V0.2，两轮 | 全前缀、40 步、软恢复 | 25/50（50.0%） | — | ¥8.39 / ¥8.90 | 缓存改善，逐题波动仍大 |
| Week 4 V0.3 | Thinking、按需地图、65K 压缩 | 41/50（82.0%） | — | ¥14.56 | 组合升级后循环为零 |
| Week 4 V0.4 单路 | 加入 Preflight | 44/50（88.0%） | — | ¥16.06 | 主 Agent 搜索减少，仍有 6 题未通过 |
| Week 4 V0.5 原顺序 | 固定三路 / 早停 | 43/50（86.0%） | — | ¥43.43 / ¥32.08 | 两轨通过集合一致 |
| Week 4 V0.5 Preflight 置首 | 归档早停回放 | 44/50（88.0%） | — | ¥32.08 | 计入 100/150 次采样，仍有早停假阳性 |
