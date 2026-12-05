# Coding Agent Harness 开发日志（Week 5 Day 1–7）

> 2026-12-05 · [Week 5 计划](week5-plan.md) · [项目进展](progress.md) · [总执行计划](../plan.md) · [问题台账](../fix.md) · [Week 4 开发日志](devlog-week4.md)

---

## 一、Day 1–3 · 并发沙箱池与远端执行面

- Docker 沙箱统一打标 `coding-harness.managed=true`。`SandboxPool` 用 `Decimal` 记 CPU 配额，同时约束容器数、内存和单仓并发。同仓达到上限时允许其他仓库先拿槽位，避免队头阻塞。取消等待或启动中的任务时，池会回收租约与资源配额。`SyncSandboxPool` 通过后台事件循环为现有同步脚本复用同一套调度逻辑。
- `ZombieReaper` 在删除前二次校验托管标签，保护无标签容器。`TunnelHealthMonitor` 共享 `HEALTHY ↔ DEGRADED` 状态，隧道异常期间暂停启动新容器，节流可选的自愈钩子，探针恢复后唤醒队列。
- `GracefulStopController` 在首次信号后停止派发，允许当前任务收尾并落盘，再清理本进程租约。第二次信号走紧急清理。生成批跑直接使用同步池，Best-of-K 将调度参数透传到生成批次，官方评分接入停派和清理。生成侧运行时调度参数不改变 `--resume` 指纹，支持白天分段执行与零孤儿停机。

Stage 3 在远端 `win-docker`（Docker **29.9.3**）完成三项集成实测。

| 验证项 | 实测结果 |
| --- | --- |
| 并发配额与仓库错峰 | 6 个任务，并发峰值 **3**、单仓峰值 **1**，`peak_memory_mb=6144`、`release_errors=0` |
| 托管标签 GC | 精准删除 **2** 个受管容器，无标签对照容器保留 |
| 首次 `SIGINT` | 停派 **3–4** 题，完成 **1–2** 题，终态受管容器 **0** 残留 |

## 二、Day 4–6 · 零构建交互式看板

- `DashboardStore` 兼容 4 种历史目录布局，自动配对运行、评分与择优产物。Stage 4–6 验收扫描 **105** 个真实 Run 用时 **167 ms**，本次复测同为 **105** 个 Run、**232.8 ms**。用字节偏移索引模型补丁，按需加载单题 Diff 与轨迹。跳过 Gold 对照预测文件，F2P/P2P 仅输出计数。
- 本地服务用 `ThreadingHTTPServer`，默认监听 `127.0.0.1`，仅支持 GET 和 HEAD。HTML 响应带 CSP，路由和产物路径均做校验，拦截路径穿越。
- 静态导出使用临时目录构建并原子发布，内嵌 JSON 进行脚本闭合转义。前端用原生 DOM 与 SVG 实现消融总览、逐题 Diff 与 ReAct/Explorer 回放，**0 处 `innerHTML`、0 个外网 CDN**。Headless Chrome 验证动态 HTTP、静态 HTTP 与 `file://`。直接打开文件可查看总览和对比矩阵，加载独立的逐题 Diff 与轨迹 JSON 需通过本地 HTTP。

## 三、Day 7 · 真实轨迹抽检与静态导出

仅记录步数、Explorer 子运行数、Selection 元数据、解析告警数和模型补丁字符数。

| 样本 | 主轨迹步数 | Explorer 子运行 | Selection | 解析告警 | 模型补丁字符 |
| --- | ---: | ---: | --- | ---: | ---: |
| V0.3 全前缀通过题 `astropy__astropy-12907` | 25 | 0 | — | 0 | 504 |
| V0.4 Preflight `django__django-13794` | 20 | 1 | — | 0 | 904 |
| 异构 Best-of-3 `fixed` · `sphinx-doc__sphinx-8056` | — | — | 候选 1、2、3 均为 Tier 1。Reviewer 选 2，未早停、未 fallback | — | 2,332 |
| V0.4 Preflight 失败题 `matplotlib__matplotlib-26466` | 32 | 1 | — | 0 | 1,171 |

`fixed` 保存择优记录和所选补丁，该样本没有单独的时间线文件。五组真实数据的 `diffs` 导出覆盖 50 道题，其中 **24** 道题跨组判定有差异，生成 **120 份逐 Run 单题明细、72 条轨迹、124 个文件**。核对清单、逐题文件、比较矩阵与 HTML 内嵌数据一致。导出器要求目的地位于输入目录外，因此用临时目录验收并清理。Week 8 再保存高清截图。

## 四、全量回归与 Week 6 衔接

全仓测试从 Week 4 收官的 **142 passed**（`FIX-054` 后 **153 passed**）增至 **253 passed, 36 subtests passed**，Ruff 全绿，零新增必选依赖。原生 `asyncio` `SandboxPool` 将直接作为 Week 6 GitHub Webhook CI 自愈的异步队列底座。
