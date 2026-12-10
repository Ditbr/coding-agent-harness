# Coding Agent Harness · Week 1–4 统一交付

## 1. 交付快照与文档索引

交付周期为 **2026-11-24 ~ 2026-12-04**。基线提交 **`ea0f292`**，本地 `HEAD` 与 GitHub `origin/main`、Gitee `gitee/main` 的远端跟踪引用一致。Week 4 封板测试记录为 **`142 passed, 36 subtests passed`**，Ruff 验收记录为 **0 警告**。[Week 4 开发日志](devlog-week4.md) · [Ruff 验收记录](week4-fix.md#fix-048)

`FIX-001` 至 `FIX-053` 共 **53 项**，其中 **46 `DONE`、5 `IN_PROGRESS`、2 `TODO`、0 `BLOCKED`**。[总台账](../fix.md)

| 用途 | 入口 |
| --- | --- |
| 项目入口与路线图 | [README](../README.md) · [总执行计划](../plan.md) · [项目进展](progress.md) |
| Week 1 · 框架、冻结题集与远端执行 | [计划](week1-plan.md) · [开发日志](devlog-week1.md) |
| Week 2–3 · 根因拆解与 Best-of-3 | [Week 3 计划](week3-plan.md) · [阶段开发日志](devlog-week2-3.md) · [Week 3 修复分卷](week3-fix.md) |
| Week 4 · 50 题消融与异构对照 | [计划](week4-plan.md) · [开发日志](devlog-week4.md) · [修复分卷](week4-fix.md) · [Day 6 结构化报告](../runs/week4/day6/report.json) |
| Week 5 · 执行面与可观测性 | [Week 5 计划](week5-plan.md) |
| 知识与验证记录 | [学习手册](coding-agent-study-guide.md) · [技术笔记](../learn.md) · [验证与踩坑](../result.md) |

## 2. 系统架构与已交付工程能力

Apple Silicon 开发机运行控制面，负责模型调用、ReAct、上下文、调度、事件与产物落盘。远端 Windows WSL2 的原生 `x86_64` Docker 承载官方镜像、任务工作树、测试和隔离评分。两端经云中转的反向 SSH 隧道连接，Docker API 和转发入口仅绑定回环接口，使用独立公钥鉴权与保活。本机也支持 Local 和 Docker Runtime。每题有独立上下文和工作树，Explorer 只读，主 Agent 负责写入。批跑以独立 `AgentTask` 投影输入，官方评分进程消费预测和封存题集。[架构与实测](progress.md) · [数据投影](../src/harness/eval/models.py)

| 模块 | 已交付能力 |
| --- | --- |
| [`config.py`](../src/harness/config.py) | 模型、上下文及沙箱配置，预算与计费换算，多 Key 配置和脱敏。 |
| [`llm/client.py`](../src/harness/llm/client.py) | OpenAI 兼容客户端、Thinking 与工具调用解析、计费，任务级 Key 强亲和、独立限流和故障转移。 |
| [`context/manager.py`](../src/harness/context/manager.py) | 不可变全前缀、回放参数清洗、预算触发的语义压缩与保留近期原文。 |
| [`agent/controller.py`](../src/harness/agent/controller.py) | ReAct 循环、单写多读、按调用顺序回填并发只读结果、步数及成本预算、循环与截断恢复。 |
| [`agent/explorer.py`](../src/harness/agent/explorer.py) | 只读定位子代理，支持 `preflight` 与按需 `tool`，输出结构化定位报告。 |
| [`repomap/mapper.py`](../src/harness/repomap/mapper.py) | Tree-sitter + Personalized PageRank 仓库图，AST 回退，按需检索和 Token 预算。 |
| [`runtime/docker.py`](../src/harness/runtime/docker.py) | 官方镜像工作区、Docker SDK 长连接与 CLI 回退、超时清理和启动退避自愈，与 Local Runtime 共用接口。 |
| [`eval/selector.py`](../src/harness/eval/selector.py) | 合法源码候选提取、独立复现与既有回归双门禁、四级选择、同层 Reviewer、验证缓存。 |
| [`__main__.py`](../src/harness/__main__.py) | `coding-harness solve/repomap`，支持本地或容器执行、推理与上下文开关、Best-of-K 及补丁导出。 |
| 工具与轨迹 | [ACI](../src/harness/tools/aci.py) 提供搜索、窗口阅读和 AST 编辑保护。[事件流](../src/harness/events/stream.py) 记录 JSONL 操作、结果与计费。 |
| CI 与批跑 | [GitHub Actions CI](../.github/workflows/ci.yml) 对 `main` 的 Push / PR 执行 Python 3.12、Ruff 和 pytest。[生成](../scripts/run_agent_batch.py)、[官方评分](../scripts/run_swebench_eval.py)、[Best-of-K](../scripts/run_best_of_k.py) 和 [Day 6 编排](../scripts/run_week4_day6.py) 支持分阶段归档与断点恢复。 |

## 3. 四周基准评测全景（严格零泄露 · 官方离线评分）

早期历史基线保留其原实验口径。Week 2 的旧护栏消融曾暴露评测派生路径，由 `FIX-017` 修复。Week 3 的零泄露重跑及 Week 4 的严格零泄露回放隔离推理、验证和官方评分数据。Week 4 官方评分使用 `--network none`。[早期口径与纠偏](devlog-week2-3.md) · [Week 4 复现制备审计](week4-fix.md#fix-044)

### Week 1 · 五题冒烟与原生 x86 执行

分层冻结 30 题及 5 题冒烟集，缓存 30 个官方 `linux/amd64` Instance 镜像。官方冒烟对照 **Gold 5/5、Empty 0/5**，DeepSeek Flash **2/5（40.0%）**，Prompt Cache **67.8%**，估算费用 **$0.052131**。远端四并发 Gold 将墙钟从本机 **210.9 s** 压至 **77.7 s**，提速 **2.71×**。[Week 1 实测](devlog-week1.md) · [远端对照](progress.md)

### Week 2–3 · 冻结 30 题与去噪 26 题

去噪口径排除 4 道存在外网噪声的 Requests 题。除表中 GLM 对照外，主线使用 `deepseek-flash`。[30 题与去噪矩阵](devlog-week2-3.md)

| 配置 | 官方 30 题 | 去噪 26 题 | 缓存 / 采样费 |
| --- | ---: | ---: | --- |
| V0.1 · 20 步 | 10/30（33.3%） | — | — |
| V0.1 · 36 步 | 17/30（56.7%） | 16/26（61.5%） | 66.8% / ¥4.74 |
| Week 3 Boost · 零泄露护栏、40 步、开 Thinking | 21/30（70.0%） | 20/26（76.9%） | 84.0% / ¥12.43 |
| 全前缀单路 | 22/30（73.3%） | 21/26（80.8%） | 97.68% / ¥8.02 |
| 按需 RepoMap 单路 | 22/30（73.3%） | 21/26（80.8%） | 96%+ / 约 ¥8.50 |
| Best-of-3 · 归档池 + Reviewer | 23/30（76.7%） | 22/26（84.6%） | — |
| **Best-of-3 · Preflight 三池 + Reviewer** | **24/30（80.0%）** | **23/26（88.5%）** | 较 22/30 单路 `+2/-0`，达到三池干净 Oracle |
| `glm-5.3-flash` · 无额外调参，全前缀单路 | 20/30（66.7%） | 19/26（73.1%） | 95.47% / ¥9.81 |

Week 2 首轮三项独立消融中，静态 RepoMap、旧 Guardrails 和 60K Compaction 分别为 **12/30、16/30、15/30**。按需 RepoMap 保持 22/30，并首次通过 `pytest-10356`。[首轮消融](../plan.md) · [按需工具复盘](devlog-week2-3.md)

### Week 4 · 50 题离线对照与 V0.1→V0.5 消融

保留 26 道干净旧题并分层补齐 24 道，锁定 50 题 SWE-bench Verified 集。SHA-256 为 `881e44a51b64b03fa1f12e56b42b611fd4466c93672538a9a5b60e4d40add330`。离线 **Gold 50/50、Empty 0/50**，外网噪声和超时均为 0。[校验清单](../data/swebench_verified_50.sha256) · [双对照](../runs/week4/day1/controls-50.json)

| DeepSeek 配置 | 官方 Pass@1 | 采样 | 主 Agent 均步 | 缓存 | 采样费 | E1 | E2 | E3 | E4 | E5 | E6 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| V0.1 · 36 步、关思考、滑动遮蔽 | 24/50（48.0%） | 50 | 31.32 | 60.46% | ¥12.77 | 3 | 0 | 0 | 9 | 4 | 10 |
| V0.2 Core · 全前缀、关思考 | 25/50（50.0%） | 50 | 30.04 | 96.37% | ¥8.39 | 2 | 0 | 0 | 6 | 1 | 16 |
| V0.2 Core · 同配置复跑 | 25/50（50.0%） | 50 | 31.62 | 96.77% | ¥8.90 | 2 | 0 | 0 | 14 | 1 | 8 |
| V0.3 · 开思考、按需 RepoMap、65K 压缩安全阀 | 41/50（82.0%） | 50 | 30.20 | 95.76% | ¥14.56 | 2 | 0 | 0 | 6 | 0 | 1 |
| V0.4 · 加只读 Preflight Explorer | **44/50（88.0%）** | 50 | 29.34 | 95.26% | ¥16.06 | 0 | 0 | 0 | 6 | 0 | 0 |
| V0.5 · 原顺序 fixed | 43/50（86.0%） | 150 | 30.18 | 95.91% | ¥43.43 | 1 | 0 | 0 | 6 | 0 | 0 |
| V0.5 · 原顺序 early | 43/50（86.0%） | 102 | 31.14 | 95.69% | ¥32.08 | 1 | 0 | 0 | 6 | 0 | 0 |
| V0.5 · Preflight 首路 fixed | 43/50（86.0%） | 150 | — | — | ¥43.43 | — | — | — | — | — | — |
| V0.5 · Preflight 首路 early | **44/50（88.0%）** | 100 | 30.82 | 95.62% | ¥32.08 | 0 | 0 | 0 | 6 | 0 | 0 |

E1 定位偏差，E2 应用或编辑失败，E3 上下文窗口错误，E4 修改相关位置后仍未修复目标行为，E5 目标通过但伴随回归，E6 耗尽步数或循环且无补丁。破折号表示阶段消融表未单列该指标。采样统一按每百万未缓存输入、缓存输入、输出 Token **¥2 / ¥0.2 / ¥2** 计价，复现制备、验证与 Reviewer 开销另计。[完整消融与归因](week4-fix.md#fix-048) · [Preflight 首路双轨](../runs/week4/day5/zero-leakage-preflight-first/result.json)

两轮 V0.2 各通过 25 题，并集 **33/50**。V0.3 较首轮 V0.2 为 `+18/-2`，旧 26 题的 `run_command` 累计耗时下降 **43.9%**。V0.4 再增 `+3/-0`，50 题均产出有效 Explorer 报告，空补丁和循环归零。Day 5 使用公开 issue 与干净基线制备 35 条复现。Preflight 首路早停精确率 **23/25（92.0%）**，较同次 fixed 新增通过 `sympy-15875`，省 **¥11.34** 估算采样费，验证墙钟 **26m02s / 25m33s**。[Week 4 开发日志](devlog-week4.md)

### Day 6 · 三档模型与异构 Oracle

| 模型 / 配置 | 官方 Pass@1 | 旧 26 / 新 24 | 空补丁 | finished / max_steps / loop | 均步 | 缓存 | 采样费 / 每通过一题 | P2P 失败项 |
| --- | ---: | --- | ---: | --- | ---: | ---: | --- | ---: |
| `deepseek-flash` V0.3 | 41/50（82.0%） | 20/26 / 21/24 | 1 | 36 / 14 / 0 | 30.20 | 95.8% | ¥14.56 / ¥0.355 | 0 |
| `glm-5.3-flash` V0.3 | 38/50（76.0%） | 20/26 / 18/24 | 0 | 42 / 8 / 0 | 29.66 | 93.2% | ¥17.57 / ¥0.462 | 0 |
| `qwen3.8-reasoner` V0.3 · 修复前 | 31/50（62.0%） | — | — | — | — | — | — | — |
| `qwen3.8-reasoner` V0.3 · 修复后 | 35/50（70.0%） | 17/26 / 18/24 | 9 | 39 / 3 / 8 | 25.90 | 45.0% | ¥47.99 / ¥1.371 | 0 |
| `deepseek-flash` V0.4 Preflight · 对照 | **44/50（88.0%）** | 22/26 / 22/24 | 0 | 43 / 7 / 0 | 29.34 | 95.3% | ¥16.06 / ¥0.365 | 1 |

Qwen 的 hard5 先导为 **0/5**，并暴露 HTTP 400 回放问题。正式重跑较修复前 `+9/-5`，首次官方通过 **`sympy-14248`**，也通过 `pytest-7324` 与 `sphinx-8056`。GLM 与 Qwen 各将 Sphinx 提至 **2/3**。V0.4 的 1 项 P2P 失败来自未通过的 `sphinx-8056`。[Day 6 报告](../runs/week4/day6/report.json) · [Qwen 修复前评分](../runs/week4/day6/v03-qwen3.8-reasoner-50/previous-m2zd8cy9/score/summary.json) · [逐题复盘](week4-fix.md#day6-review)

| Oracle 并集口径 | 官方通过题覆盖 |
| --- | ---: |
| 同 Harness · DeepSeek V0.3 ∪ GLM V0.3 ∪ Qwen V0.3 | **46/50（92.0%）** |
| 换入 V0.4 · DeepSeek Preflight ∪ GLM V0.3 ∪ Qwen V0.3 | **47/50（94.0%）** |
| 历史累计 · 纳入先前运行，含 V0.2 Core | **48/50（96.0%）** |

Oracle 取归档单路官方通过题并集。V0.2 Core 曾通过 `django-13212`，历史覆盖尚缺 `matplotlib-26466` 与 `sphinx-9229`。[Oracle 口径与互补题](devlog-week4.md)

### Day 6 · 异构三池纯零泄露回放

目录为 `runs/week4/day6/heterogeneous-best-of-3/`。候选顺序为 DeepSeek V0.4 Preflight → GLM V0.3 → Qwen V0.3。两轨复用归档候选，官方离线评分均覆盖 50 题，基础设施失败均为 0。[early 官方评分](../runs/week4/day6/heterogeneous-best-of-3/early/score/summary.json) · [fixed 官方评分](../runs/week4/day6/heterogeneous-best-of-3/fixed/score/summary.json)

| 轨道 | 官方 Pass@1 | 总采样 | DeepSeek / GLM / Qwen 采样 | 估算采样费 | 官方评分耗时 |
| --- | ---: | ---: | --- | ---: | ---: |
| **early** | **44/50（88.0%）** | **101/150** | **50 / 26 / 25** | **¥50.53** | 371.084 s |
| fixed | 42/50（84.0%） | 150/150 | 50 / 50 / 50 | ¥81.61 | 341.297 s |

`early` 相对 DeepSeek V0.4 单路为 **`+0/-0`**，逐题通过集合一致。相对同次 `fixed` 省 **49 次采样（32.7%）**，估算采样费省 **¥31.08（38.1%）**，Qwen 仅采 **25/50**。费用为回放计入的归档采样费用，按 7.2 换算人民币。逐题对比同次 `fixed`，`early` 新增通过 `xarray-2905`、`scikit-learn-12973`、`sympy-15875`，少通过 `sphinx-8056`，即 **`+3/-1`**。[early 采样](../runs/week4/day6/heterogeneous-best-of-3/early/selection/sampling.json) · [fixed 采样](../runs/week4/day6/heterogeneous-best-of-3/fixed/selection/sampling.json) · [V0.4 单路评分](../runs/week4/day3/v04-preflight-20261202-090116/score/summary.json)

`early` 距三池 Oracle 的 3 道差额题均可从筛选记录定位：

| 差额题 | Oracle 中的正确候选 | `early` 未选出原因 |
| --- | --- | --- |
| `sympy-14248` | Qwen | 三路都通过独立复现，但均被既有回归门判为有回归，落在 Tier 4。Reviewer 未给出有效选择，回退首路 DeepSeek。原有断言与 issue 要求的行为有冲突，Qwen 在官方评分中通过。 |
| `pytest-7324` | Qwen | 无可用独立复现。三路均显示既有回归干净并落在 Tier 3，Reviewer 同层选择了首路 DeepSeek。 |
| `sphinx-8056` | GLM、Qwen | 首路 DeepSeek 的局部复现和所选既有回归检查都通过，Tier 1 触发早停，后两路未采。官方评分识别到该候选的回归。`fixed` 三路均为 Tier 1，Reviewer 选中 GLM 并官方通过。 |

[early 逐题决策](../runs/week4/day6/heterogeneous-best-of-3/early/selection/decisions.json) · [fixed 逐题决策](../runs/week4/day6/heterogeneous-best-of-3/fixed/selection/decisions.json) · [旧断言案例](devlog-week2-3.md)

`fixed` 的交接断点是筛选完成及 50 条预测已落盘，当时只剩官方补评。整理时磁盘已出现随后完成的 50 题评分汇总，最新状态为 **42/50（84.0%），补评已完成**。[fixed 预测](../runs/week4/day6/heterogeneous-best-of-3/fixed/selection/predictions.jsonl) · [fixed 评分汇总](../runs/week4/day6/heterogeneous-best-of-3/fixed/score/summary.json)

## 4. 核心工程发现与关键修复沉淀

1. **全前缀缓存。** 滑动遮蔽改写历史并打断 KV Cache，规则压缩还会丢失已读代码。全前缀将缓存从 **84.0%** 拉到 **97.68%**，成本 **¥12.43 → ¥8.02**，成绩 **21/30 → 22/30**。可选语义压缩阈值为 65K Token，配合 6 轮冷却、旧段净缩减 25% 门槛及最近 6 轮原文保留。[拆因与缓存实测](devlog-week2-3.md)
2. **推理深度与 Harness 协同。** 同一 40 步 Harness 上开 Thinking 将 **13/30 提至 21/30（`+8/-0`）**，空补丁与循环归零。RepoMap 从静态前置改为按需调用，Explorer 用只读 Preflight 提供差异化定位，V0.4 在 50 题上较 V0.3 为 `+3/-0`。[Thinking 拆因](devlog-week2-3.md) · [Explorer 消融](devlog-week4.md)
3. **零泄露贯穿生成与择优。** `AgentTask` 只暴露任务标识、仓库、基线提交、公开题面和镜像。复现制备以公开题面和干净基线为输入，提交门禁基于工作树，Reviewer 以公开任务、候选 diff 和独立验证信号决胜。官方判分字段仅在独立评测侧使用。[推理隔离](../fix.md#fix-017) · [零泄露复现](week4-fix.md#fix-044)
4. **双门禁、四级排序与 Reviewer。** 分别验证既有回归和独立复现。依次优先双门通过、复现通过且无已确认回归、既有回归干净、合法源码候选兜底。同层不足以区分时调用 LLM Diff Reviewer。旧版一票否决因 18/30 弃权仅得 10/30，四级分层加 Reviewer 后达 **24/30**。异构 `sphinx-8056` 仍显示 Tier 1 会受局部复现覆盖限制。[筛选规则与验收](week3-fix.md#fix-036) · [异构决策](../runs/week4/day6/heterogeneous-best-of-3/early/selection/decisions.json)
5. **执行面错峰与 SDK 长连接。** 六并发按仓库轮询使 30 题冷评从 **579.0 s → 319.6 s（降 44.8%）**，缓解同仓 C/C++ 编译争抢。连接复用加同轮只读并发使跨隧道五次读取从 **5.084 s → 0.722 s（约 7×）**，观察结果仍按工具调用顺序提交。[错峰实测](devlog-week2-3.md) · [SDK 复用](week3-fix.md#fix-034)
6. **Qwen 参数恢复 `FIX-051`。** 修复前归档评分轨迹中 `edit_file` 参数解析失败 **228/249（91.6%）**，定位为网关吞掉末尾 `}`。仅当错误定位于尾部、补一个 `}` 后能解析为 JSON 对象才恢复。重跑正式评分对应轨迹为 **2/73（2.7%）**，全部保留轨迹为 **2/77（2.6%）**。[修复与验收](week4-fix.md#fix-051)
7. **HTTP 400 回放清洗 `FIX-050`。** 在历史回放边界清洗畸形工具参数，合法 JSON 逐字节保留，维持前缀缓存。HTTP 4xx 只记录最多 400 字符的脱敏响应摘要。[修复与验收](week4-fix.md#fix-050)
8. **单 Key 缓存池强亲和 `FIX-052`。** 多 Key 调度按任务动态绑定，同一任务整条轨迹复用该 Key，各 Key 独立限流，硬熔断后永久重绑并对全部配置 Key 脱敏。正常强亲和路径跨 Key 缓存丢失 **0%**，八并发实测提速 **2.2×**。[修复与验收](week4-fix.md#fix-052)
9. **连续无工具截断熔断 `FIX-053`。** 针对 Qwen 16K 思考过载，前两次无工具 `finish_reason="length"` 允许纠偏，第三次连续命中时结束并保留工作树 diff，正常响应重置计数。[修复与验收](week4-fix.md#fix-053)
10. **Python 编排 `FIX-042`。** 运行中的 Shell 文件曾因原地编辑导致 Bash 偏移错读。Day 6 改用 Python 编排，支持锁定题集 SHA-256 校验、`fcntl.flock` 互斥、`--resume`、`--force` 归档及命令与日志脱敏，19 项离线单测覆盖关键路径。[编排修复](week4-fix.md#fix-042)

## 5. 未关闭事项台账（Open FIX Items）

状态与台账阶段以 [`fix.md`](../fix.md) 为准，承接列给出下窗口入口。

| 条目 | 当前状态 | 剩余缺口 | 台账阶段与承接 |
| --- | --- | --- | --- |
| [FIX-022](week4-fix.md#fix-022) | `IN_PROGRESS` | Qwen 已首过 `sympy-14248`。仍需 `django-13212` 的稳定解和 `matplotlib-26466` 的官方通过结果。 | Week 4 Day 6–7 / Week 5，进入硬题定向复验。 |
| [FIX-035](week3-fix.md#fix-035) | `IN_PROGRESS` | 归档回放已有节省实证。固定输入、模型与预算，对照真实线上 `early` / `fixed` 的候选生成费用、端到端耗时和通过集合。 | Week 3 Day 6 收口 / Week 4，线上验收由 Week 5 承接。 |
| [FIX-038](week4-fix.md#fix-038) | `IN_PROGRESS` | 生成侧错峰已落地，四轮 50 题生成及六并发评分零重试和基础设施失败。仍需共享隧道健康探针、熔断自愈、沙箱资源池与远端恢复验收。 | Week 4 Day 3 / Week 5，接 Week 5 Day 1–3。 |
| [FIX-041](week4-fix.md#fix-041) | `TODO` | 补 `run_command` 可配置硬上限 `max_command_timeout_seconds`、截断提示及测试，收敛 576–600 s 长尾并复验覆盖。 | Week 5（消融后），随执行面改造承接。 |
| [FIX-043](week4-fix.md#fix-043) | `IN_PROGRESS` | GLM 和 Qwen 各自单路通过 `sphinx-8056`，同仓各达 2/3。余 `sphinx-9229` 待定向攻关及官方复验。 | Week 4 Day 6 / Week 5，纳入 Sphinx 硬题补测。 |
| [FIX-045](week4-fix.md#fix-045) | `IN_PROGRESS` | 跨阶段验证缓存与去重测试已完成，瞬时运行错误不固化。固定复现、候选池、宿主与并发，做缓存开关性能拆分，验证 `early` 快于同次 `fixed`。 | Week 4 Day 5 收口 / Week 5，验证性能封板。 |
| [FIX-049](week4-fix.md#fix-049) | `TODO` | V0.4 仍缺同构方差基线。补采 `temp=0.4` Preflight 或先定向补剩余 6 题，核验 `2 preflight + 1 fullprefix` 并集及零泄露筛选结果。 | 台账原排 Week 4 Day 5 收口 / Day 6，未完成补测移交 Week 5。 |

## 6. 下一窗口交接与 Week 5 启动清单

### 入口 ① · 约五分钟量级的 fixed 官方补评命令

当前归档已有 50 题官方汇总，正常交接直接读取汇总即可。若从原断点恢复，在仓库根目录、已有远端 Docker context 或可用本地官方镜像的环境下运行以下命令。保留同一输入、`--network none` 和评分清单，`--resume` 会复用可用逐题记录。此次归档评分记录为 **341.297 s（约 5 分 41 秒）**。只需评分，使用已落盘候选。[评分入口](../scripts/run_swebench_eval.py) · [fixed 评分汇总](../runs/week4/day6/heterogeneous-best-of-3/fixed/score/summary.json)

```bash
replay_dir=runs/week4/day6/heterogeneous-best-of-3/fixed
.venv/bin/python scripts/run_swebench_eval.py \
  --dataset data/swebench_verified_50.jsonl \
  --mode predictions --predictions "$replay_dir/selection/predictions.jsonl" \
  --workers 6 --timeout 600 --docker-timeout 30 --network none \
  --output-dir "$replay_dir/score" --resume
```

### 入口 ② · 启动 Week 5

- **Day 1–3** 实现 `SandboxPool` 和 `SyncSandboxPool`，统一并发、内存/CPU 配额、同仓错峰和租约。接入标签化僵尸容器 GC、共享隧道健康探针、熔断恢复与优雅停机。接入生成、官方评分和 Best-of-K 批跑后，实测远端并发、GC 和中断续跑。GC 仅处理框架托管且不在活跃租约内的容器，镜像由独立流程维护。[Week 5 执行计划](week5-plan.md)
- **Day 4–7** 用 Week 2–4 归档构建只读看板，交付多版本消融总览、逐题 Diff 与选择理由、ReAct/Explorer 时间线。支持仅本机回环监听的懒加载服务及静态导出，用真实历史产物联调并完成全量回归。[Week 5 验收标准与命令](week5-plan.md)

**工作纪律**。推理、Explorer、复现与 Reviewer 严格隔离 `patch`、`test_patch`、`FAIL_TO_PASS`、`PASS_TO_PASS` 真实内容，官方评测保持断网独立运行。日志及交付物保持零密钥、零真实 IP、零个人主机名。每次实验锁定输入与指纹并按单变量设计。长实验使用独立后台进程和运行目录，启动后交接日志与恢复入口，避免前台轮询或原地编辑运行中的编排脚本。[总计划工程红线](../plan.md) · [编排修复](week4-fix.md#fix-042) · [Week 5 安全约束](week5-plan.md)
