# Coding Agent Harness 开发日志（Week 4 Day 1–7）

> 日期 2026-12-01 至 2026-12-04
>
> [总执行计划](../plan.md) · [Week 2–3 复盘](devlog-week2-3.md) · [Week 4 计划](week4-plan.md) · [Week 4 问题台账](week4-fix.md) · [项目进展](progress.md)

## 一、Day 1–4 · 50 题零噪声基准与单路消融

Day 1–2 锁定 50 道 SWE-bench Verified 题，保留 Week 3 的 26 道干净题，从 8 个仓库分层补齐 24 道。题集经 SHA-256 锁定，断网对照得 **Gold 50/50（100.0%）、Empty 0/50（0.0%）**，外网失败与超时均为 0。[SHA-256 清单](../data/swebench_verified_50.sha256) · [离线双对照](../runs/week4/day1/controls-50.json)

Day 3–4 在同一题集上用 `deepseek-flash` 完成 V0.1 至 V0.4 单路阶梯，官方 Pass@1 从 **24/50（48.0%）** 单调升至 **44/50（88.0%）**。Day 5 的 V0.5 Preflight 首路早停回放持平这一成绩。

| 配置 | Pass@1 | 缓存 | 采样费 | E1 / E2 / E3 / E4 / E5 / E6 |
| :--- | ---: | ---: | ---: | :---: |
| V0.1 · 36 步，关思考，滑动遮蔽 | 24/50 (48.0%) | 60.46% | ¥12.77 | 3 / 0 / 0 / 9 / 4 / 10 |
| V0.2 Core · 全前缀，关思考 | 25/50 (50.0%) | 96.37% | ¥8.39 | 2 / 0 / 0 / 6 / 1 / 16 |
| V0.2 Core · 同配置复跑 | 25/50 (50.0%) | 96.77% | ¥8.90 | 2 / 0 / 0 / 14 / 1 / 8 |
| V0.3 · 开思考、按需 RepoMap、65K 压缩安全阀 | 41/50 (82.0%) | 95.76% | ¥14.56 | 2 / 0 / 0 / 6 / 0 / 1 |
| V0.4 · 只读 Preflight Explorer | **44/50 (88.0%)** | 95.26% | ¥16.06 | 0 / 0 / 0 / 6 / 0 / 0 |
| V0.5 · 原顺序 fixed | 43/50 (86.0%) | 95.91% | ¥43.43 | 1 / 0 / 0 / 6 / 0 / 0 |
| V0.5 · 原顺序 early | 43/50 (86.0%) | 95.69% | ¥32.08 | 1 / 0 / 0 / 6 / 0 / 0 |
| V0.5 · Preflight 首路 early | **44/50 (88.0%)** | 95.62% | ¥32.08 | 0 / 0 / 0 / 6 / 0 / 0 |

E1 为定位偏差，E2 为应用或编辑失败，E3 为上下文窗口错误，E4 为在相关位置修改后仍未修复目标行为，E5 为目标通过但伴随回归，E6 为耗尽步数或循环且未产出补丁。每题归到单一类别。V0.5 的费用为归档回放计入的采样估算。[完整费用与归因规则](week4-fix.md#fix-048)

两轮 V0.2 都通过 25 题，逐题并集为 33/50，表明相同总分仍有覆盖差异。V0.3 比首轮 V0.2 净增 16 题（`+18/-2`），比 V0.1 新增 17 题并保留其全部通过集合。旧 26 题的 `run_command` 累计耗时下降 `43.9%`，完成 `FIX-033` 验收。V0.4 比 V0.3 再增 3 题（`+3/-0`），50 道题均产出合法 Explorer 报告，空补丁和循环归零。[单路逐阶段复盘](week4-fix.md)

## 二、Day 5 · 零泄露审计与 V0.5 双轨回放

`FIX-044` 切断复现制备的 Gold 过滤，以公开 issue 和干净基线制备 35 条复现，50 题全部纳入官方评分。原顺序 `fixed` 与 `early` 同为 `43/50（86.0%）`，通过集合一致。`FIX-046` 将 V0.4 Preflight 置首后，`fixed` 仍为 `43/50`，`early` 达 **`44/50（88.0%）`**，额外通过 `sympy-15875`。早停精确率 `23/25（92.0%）`，总采样 `150 → 100`，后两路省 `50.0%`，估算采样费省 `¥11.34`。早停验证耗时 `26m02s`，全量为 `25m33s`。[原顺序回放](../runs/week4/day5/zero-leakage/result.json) · [Preflight 首路回放](../runs/week4/day5/zero-leakage-preflight-first/result.json)

推理、Explorer、复现制备和 LLM Diff Reviewer 均隔离官方评测字段。V0.5 对归档的两路全前缀和一路 Preflight 候选应用双门禁四级排序，使用独立复现与既有回归验证作为排序信号。原顺序回放的后两路采样节省为 `48.0%`，真实线上成本留待 `FIX-035` 实测。[零泄露修复](week4-fix.md#fix-044) · [候选顺序修复](week4-fix.md#fix-046)

## 三、Day 6 · 三档异构模型与逐题互补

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

在 `47/50` 三支路并集里，Qwen 独有 `sympy__sympy-14248` 和 `pytest-dev__pytest-7324`，GLM 与 Qwen 共同补上 `sphinx-doc__sphinx-8056`。V0.2 Core 曾通过 `django__django-13212`，将历史覆盖推至 `48/50`。历史仅余 `matplotlib__matplotlib-26466` 与 `sphinx-doc__sphinx-9229`，加上 `django-13212` 的稳定解共 3 题，留待更强推理模型。Oracle 按已通过题目取并集，线上异构候选选择仍待实测。[V0.2 Core 评分](../runs/week4/day3/v02-core-score/summary.json)

## 四、Day 6–7 · 工程加固与交付

- [FIX-042](week4-fix.md#fix-042) 完成 Python 批跑编排和 19 项离线单测，支持 SHA-256 校验、`fcntl.flock` 互斥、`--resume`、`--force` 归档和全量脱敏。
- [FIX-050](week4-fix.md#fix-050) 清洗畸形回放参数，合法 JSON 逐字节保留，并限制脱敏的 HTTP 4xx 摘要为 400 字符，防止 Qwen/LiteLLM 回放触发 HTTP 400。
- [FIX-051](week4-fix.md#fix-051) 定位并恢复 USTC 网关吞掉的 `edit_file` 参数尾括号。修复前归档评分轨迹的错误率为 `228/249（91.6%）`，重跑目录全部保留轨迹为 `2/77（2.6%）`，正式评分从 `31/50` 升至 `35/50`。
- [FIX-052](week4-fix.md#fix-052) 落地多 Key 任务级强亲和、独立限流桶、硬熔断后永久重绑和全 Key 脱敏。工程验收记录中，正常强亲和路径的跨 Key 缓存丢失为 `0%`，8 并发提速 `2.2×`。
- [FIX-053](week4-fix.md#fix-053) 连续 3 次无工具 `finish_reason="length"` 截断后熔断并保留工作区 diff，终止 Qwen 的 16K 思考过载循环。

## 五、Week 5 衔接

全仓测试从 Week 3 封板的 **95 passed** 增至 **142 passed, 36 subtests passed**。Week 5 承接异步沙箱池、资源预算与清理、隧道健康恢复、轨迹回放和消融看板，同时追踪真实线上早停成本（`FIX-035`）、验证性能（`FIX-045`）、执行面限时（`FIX-041`）及剩余硬题与补测（`FIX-022`、`FIX-043`、`FIX-049`）。[Week 5 计划](week5-plan.md)
