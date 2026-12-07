# Coding Agent Harness 开发日志（Week 8 Day 1–7）

> 2026-12-07 · [Week 8 计划](week8-plan.md) · [项目进展](progress.md) · [总执行计划](../plan.md) · [Week 7 开发日志](devlog-week7.md)

## 一、Stage 1 · 技术白皮书

提交 `a27ca05` 交付七章技术白皮书，覆盖控制面与执行面架构、五个失败反转案例、50 题五代消融、跨模型对照，以及安全、性能和 CI 的复现指引。V0.4 Preflight 单路通过 **44/50**，三模型 Oracle 并集 **47/50**。实机审计 **6/6 通过、0 容器残留**，万文件基准六条路径的输出 SHA-256 一致，两项均引用 Week 7 实测。 [技术白皮书](architecture-and-benchmark-report.md)

## 二、Stage 2 · 8+2 面试实证库

提交 `aada70f` 完成八道必问题与两道加分题，后两题聚焦 Benchmark 数据隔离和单因子消融。每题给出简答、实测对照、源码定位和追问边界。交付时核对 **106** 处相对链接、**69** 段源码行范围和 **101** 个关键符号或注释标记。 [面试实证库](interview-prep-evidence.md)

## 三、Stage 3 · 真实 Dashboard 与旗舰 README

从六组真实归档导出 **210** 份逐题详情及轨迹，提交 `4297869` 交付两张 **1440×1080** 截图与旗舰 README。总览图展示六组指标和通过率／成本 Pareto 曲线，对比图展示 V0.3 与 V0.4 Preflight 的判定矩阵及双侧模型 Diff。README 汇总架构、消融、跨模型结果、回放入口和三组公开 CI 自愈记录。 [总览截图](assets/dashboard-overview.png) · [对比截图](assets/dashboard-compare.png) · [旗舰 README](../README.md)

## 四、Stage 4 · 最终回归与 `v1.0.0` 本地封板

以 `4297869` 为候选，在 macOS、Python 3.12.16 上运行质量门禁。

| 命令 | 实测结果 |
| --- | --- |
| `.venv/bin/ruff check src tests scripts` | 全部通过 |
| `.venv/bin/mypy src/harness` | 按项目配置启用严格模式，**44 个源文件、0 个错误** |
| `.venv/bin/pytest --cov=harness --cov-report=term-missing --cov-fail-under=85 -q` | **493 项通过、1 项跳过、36 个子测试通过**，耗时 **22.66s**，语句覆盖率 **92.71%**，通过 **85%** 门禁 |

跳过项为默认关闭的 Docker 实机审计，实机结果见 Week 7 记录。测试生成的 `.coverage` 已清理。七份文档的相对链接、锚点与敏感信息复核通过，`git diff --check` 通过。收官提交同步五份文档，本地 annotated tag `v1.0.0` 指向该提交。 [Week 7 开发日志](devlog-week7.md) · [Week 8 计划](week8-plan.md)
