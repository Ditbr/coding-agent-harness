# Week 7（第七阶段）执行计划 · 运行时安全、大仓库性能与代码质量封板

> 本阶段目标 · 加固本地与 Docker 工作区的文件访问和超时清理，在 `win-docker` 上验证运行时隔离，建立万文件仓库性能基线，并将静态检查和覆盖率门禁接入 CI。
>
> 关联文档：[总执行计划](../plan.md) · [Week 6 计划](week6-plan.md) · [Week 6 开发日志](devlog-week6.md)
>
> 2026-12-06 · 🚧 进行中

---

## 一、设计背景与执行顺序

1. **运行时边界**。Docker 文件入口校验解析后的目标和父目录，本地超时回收同一进程组。在本机执行 Docker 使用的 Python 脚本，校验 Python 3.9 语法，并用临时工作区覆盖正常访问与越界拒绝。
2. **真实环境证据**。本地 CLI 和 opt-in pytest 共用 Docker 审计器。审计逐项启动独立容器，记录镜像、限制参数、容器内观察结果及清理状态，生成 JSON 与 Markdown。
3. **性能和工程质量**。用合成仓库记录冷、热路径基线，依据瓶颈数据确定改动范围。通过类型、覆盖率和端到端回归门禁后归档。

## 二、本阶段验收标准

| 阶段 | 验收条件 | 产物 |
| --- | --- | --- |
| Stage 1 · 红队安全压测与运行时加固 | 默认离线测试覆盖路径、软链接、隔离参数、超时进程组和报告生命周期。Ruff、全量 pytest 与 diff 检查通过 | 运行时修复、离线测试、Docker 审计入口 |
| Stage 2 · `win-docker` 实机压测与安全审计 | 六项检查均通过配置核对和有界容器内拦截验证。确认超时后容器仍可导出 Diff，受管容器残留为 0 | `security_audit_report.json`、`security_audit_report.md` |
| Stage 3 · 10K+ 文件大仓库性能 | 可重复生成至少 10,000 个文件。相同输入和并发配置下各执行至少五次，记录冷、热耗时中位数、峰值内存及输出一致性；优化后复测并解释差异 | 基线、性能剖析与优化对比 |
| Stage 4 · 严格类型与覆盖率门禁 | `mypy --strict` 通过，`pytest-cov` 对 `src/harness` 的覆盖率 ≥ 85%，CI 对不达标任务返回失败 | 类型检查结果、覆盖率报告、CI 记录 |
| Stage 5 · 端到端回归与归档 | 全仓测试及 CI 通过，完成本地、Docker 与 CI 自愈端到端回归，归档版本、环境、复现命令和未验证边界 | Week 7 开发日志与交付记录 |

## 三、模块设计

| 模块 | 职责 |
| --- | --- |
| `src/harness/runtime/docker.py` | 在容器内校验工作区文件路径，统一越界错误，保留排序后的 POSIX 相对路径 |
| `src/harness/runtime/local.py` | 本地命令使用独立进程组，超时发送 SIGKILL，保留既有退出码与输出截断 |
| `src/harness/runtime/search.py` | 复用本地和 Docker 的搜索逻辑，遍历时过滤外部和损坏的软链接，普通文件无需逐项解析绝对路径 |
| `tests/test_security_stress.py` | 默认运行离线回归。显式启用 Docker 标记用例后调用共享审计入口 |
| `scripts/run_security_stress.py` | 逐个运行六类边界检查，按本次运行标签核对容器清理并写入双格式报告 |

## 四、执行拆解

### Stage 1 · Day 1 · 红队安全压测与运行时加固 · 已完成

- Docker 读取、写入和列举使用容器内工作区边界校验。覆盖绝对路径、父目录穿越、外部软链接、损坏软链接和正常内部文件。列举过滤 `.git` 和越界链接。
- 本地以独立会话启动命令，超时终止进程组。用限时后台子进程验证超时状态、子进程终止、诊断输出及截断。
- 用合成 Git 仓库校验六项审计的串行调度。注入失败验证后续检查仍会运行，容器清理和结果会写入两种报告。完成记录：`.venv/bin/ruff check src tests scripts` 通过，`.venv/bin/pytest -q` 结果为 `457 passed / 1 skipped / 36 subtests passed`。

### Stage 2 · Day 2 · `win-docker` 实机压测与安全审计 · 已完成

- 使用 `win-docker` 上已缓存的 `ci-autofix-demo:stage6`，记录镜像、Docker 版本和审计参数。六项检查使用独立容器和合成夹具。
- 内存核对 Docker 和 cgroup 的内存及 swap 上限，再由子进程每次分配并写入最多 16 MiB，确认内核 OOM 计数增加、子进程被终止、容器仍可执行命令。分配总量默认封顶在内存限制的 1.5 倍，可用 `--oom-alloc-mb` 指定 MiB 上限。
- PID 核对 Docker 和 cgroup 的 PID 上限，再尝试创建最多 `pids_limit + 16` 个 `/bin/sleep 5` 子进程，要求内核返回 `EAGAIN` 且 cgroup 限制事件计数增加。探针终止并回收子进程后，验证容器仍可执行命令。
- 网络核对 `none` 和仅有 `lo`，再验证到 RFC 5737 地址 `192.0.2.1:80` 的 TCP 连接被拒绝或不可达（连接超时上限 2 秒）以及 `example.invalid` 解析失败。权限核对 `CapDrop=ALL`、零有效能力和 `NoNewPrivs=1`，再验证临时目录上的 tmpfs 挂载被拒绝并清理目录。
- 工作区环节用容器内自行创建的外部临时文件检查读取、写入、存在性、列举及搜索。超时环节用有上限的后台进程验证状态 124、进程清理和 Diff 导出。
- 报告逐项记录配置核对结果、容器内拦截证据和清理状态。清理失败或无法核对残留数量时，审计返回失败。完成记录：`win-docker` 实机审计 `6/6 PASS`。

### Stage 3 · Day 3 ~ Day 4 · 大仓库性能基准与瓶颈优化

- 固定种子生成 10K+ 文件，包含不同深度、文件大小、忽略目录和软链接。为工作区列举、文本搜索和 RepoMap 构建分别记录冷、热运行数据。
- 对热点分别检查遍历、系统调用、解析和容器往返成本。相同夹具、资源配额和查询执行前后对照，并比较文件列表、搜索命中和 RepoMap 输出。

### Stage 4 · Day 5 ~ Day 6 · 严格类型、覆盖率与 CI

- 在 CI 测试环境启用 `mypy --strict` 和 `pytest-cov`。优先补齐运行时接口、错误分支和跨模块数据结构，为覆盖率薄弱分支补必要测试。
- 保持运行时零新增必选依赖。CI 运行 Ruff、严格类型检查和覆盖率门禁，Docker 审计由独立入口按需触发。

### Stage 5 · Day 7 · 端到端全回归与收官归档

- 验证本地与 Docker 的基本命令、文件操作、补丁导出和容器回收。复用独立 CI Demo 验证失败复现、修复和回归链路。
- 归档安全审计、性能对照、类型与覆盖率结果及 CI 记录。同步周计划状态，列清每项已验证结论的环境与产物。

## 五、命令速查

Stage 1 离线验收。Docker 标记用例默认跳过。

```bash
.venv/bin/ruff check src tests scripts
.venv/bin/pytest tests/test_security_stress.py -v
.venv/bin/pytest -q
git diff --check
git status --short
```

Stage 2 使用当前 `win-docker` Docker 上下文。CLI 使用 2 GiB 配额生成正式报告，opt-in pytest 使用 256 MiB 配额运行同一套审计逻辑。

```bash
.venv/bin/python scripts/run_security_stress.py --image ci-autofix-demo:stage6 \
  --memory-limit 2g --pids-limit 256 --out-dir runs/week7/security-audit
HARNESS_RUN_DOCKER_STRESS=1 HARNESS_STRESS_IMAGE=ci-autofix-demo:stage6 HARNESS_STRESS_MEMORY=256m \
  .venv/bin/pytest tests/test_security_stress.py -m docker_stress -v
.venv/bin/coding-harness pool status --json
```

Stage 3 使用待接入的基准入口记录耗时和剖析数据。Stage 4 的命令在安装测试依赖并完成类型配置后接入 CI。

```bash
.venv/bin/python -m cProfile -o runs/week7/performance.prof "$HARNESS_BENCHMARK_ENTRYPOINT"
.venv/bin/mypy --strict src/harness
.venv/bin/pytest --cov=harness --cov-report=term-missing --cov-fail-under=85 -q
```

## 六、数据与交付边界

- 审计和基准使用合成仓库及合成数据。不得读取或使用 SWE-bench 官方评分测试清单与参考补丁，也不得将其内容写入任何产物。
- 代码、夹具和报告不得写入密钥、令牌或真实服务器 IP。报告记录可复核的检查摘要。
