# Week 6（第六阶段）执行计划：GitHub Webhook / Actions CI 自愈自动提 Draft PR 端到端闭环

> 本阶段目标：**在独立 GitHub Demo 仓库中跑通真实 Actions 失败 → Webhook 入队 → 隔离复现与修复 → 回归验证 → 自动创建 Draft PR → PR 自身 CI 转绿。**
>
> 关联文档：[总执行计划](../plan.md) · [Week 5 计划](week5-plan.md) · [项目进展](progress.md) · [Week 6 开发日志](devlog-week6.md) · [Demo 演练准备](week6-demo-setup.md)
>
> 2026-12-06 · ✅ 已收官

---

## 一、设计背景与实战方案

1. **独立 Demo 仓库**。新建 `ci-autofix-demo`，用轻量 Python 项目、pytest 和 Ruff 构造可控的 Actions 失败。演练用故障提交、修复分支与 Draft PR 留在 Demo，避免污染主仓库历史。
2. **接收真实 GitHub Webhook**。本地运行 `coding-harness ci serve`，通过已有阿里云 ECS 反向隧道接收 HTTPS 转发。服务验签、过滤并将任务投递到有界 `asyncio.Queue`，快速应答 GitHub。后台 worker 消费任务，复用 Week 5 原生异步 `SandboxPool` 的配额、租约和清理能力。
3. **验证结果决定是否发 PR**。按失败 SHA 准备干净工作区，在隔离容器复现后才运行 Harness。补丁通过静态护栏并在新工作区验证失败命令和回归命令均转绿后，才允许受控发布，供维护者复核。

---

## 二、本阶段验收标准（Definition of Done）

- [x] **Stage 1 的解析、校验与报告可独立测试**。识别 pytest、unittest、Ruff 与通用 traceback，生成带数据围栏的修复提示词。Unified Diff 护栏覆盖路径、规模、敏感文件、测试删除和跳测。Draft PR 报告包含触发来源、根因、改动文件、验证记录和运行成本，输出截断并脱敏。
- [x] **单次执行可复现、可审计**。`ci heal` 按指定 Run 获取失败 job 日志，可用 `--commit-sha` 指定失败 SHA，默认 dry-run。复现未失败、补丁被拒、回归失败或预算耗尽时停止发布并给出原因。Dry-run 在指定产物目录后生成本地验证报告，GitHub 写入次数为零。
- [x] **Webhook 到 Draft PR 可验收**。对真实请求验证 HMAC、事件类型、仓库白名单、修复分支和幂等键。队列满时返回可诊断状态。自动化回归覆盖重复投递、队列满和停机，真实演练核对分支、Draft PR 与池租约回收。
- [x] **Demo 完成三类实战**。逻辑缺陷、依赖或边界回归、多文件接口破坏各演练一次，保留真实失败 Run、Draft PR 及其绿色 CI 的关联证据。完成全仓 Ruff、pytest 与记录归档。

---

## 三、模块架构设计总览

```text
src/harness/
├── ci/
│   ├── __init__.py        # CI 公开接口
│   ├── log_parser.py      # 清洗日志、提取失败上下文、构建修复提示词
│   ├── guardrails.py      # Unified Diff 校验和 Draft PR 报告
│   ├── github_client.py   # 读取 run/job/日志，受控发布修复分支和 Draft PR
│   ├── healer.py          # 失败复现、Agent 修复、补丁审查、独立回归和发布
│   └── webhook.py         # 原始请求验签、事件过滤、幂等与队列投递
├── runtime/pool.py        # 复用 Week 5 SandboxPool 原生异步接口
└── __main__.py            # 注册 coding-harness ci heal / ci serve
```

```text
GitHub Actions → ECS HTTPS 转发 → 反向隧道 → 本地 ci serve
    → HMAC 验签、仓库/分支校验、幂等 → asyncio.Queue → worker → SandboxPool
    → 获取失败日志与 SHA、复现红灯 → Agent 修复 → 校验补丁 → 独立验证
    → 宿主机发布 ci-autofix/* 分支与 Draft PR → GitHub Actions 复验
```

---

## 四、Day 1 ~ Day 7 每日拆解计划

### Stage 1 · Day 1 · 日志解析、补丁护栏与 PR 报告

- [x] 清洗 Actions 时间戳、ANSI 和命令前缀，提取失败节点和仓库相对路径。为 pytest、unittest、Ruff 构造最小复现命令，并为通用失败提供兜底。提示词对提交消息和日志使用显式数据围栏。
- [x] 校验 Unified Diff 中的旧路径、新路径、删除和重命名；限制大小及文件数，拦截敏感路径、测试删除和跳测。拒绝二进制或格式无法识别的补丁。渲染包含前后验证与人工 Review 清单的 Draft PR Markdown。
- [x] 用合成样例覆盖四种解析模式、参数引用、围栏、全部补丁护栏和报告脱敏。Ruff 通过，Stage 1 为 **52 passed**，全仓为 **305 passed, 36 subtests passed**。

### Stage 2 · Day 2 ~ Day 3 · GitHub 客户端与单次自愈

- [x] **Day 2**。实现 `github_client.py`，通过 GitHub REST API 获取已完成的失败 run/job、日志及失败 SHA。仓库与 Run ID 按 GitHub 接口约束校验，使用失败 SHA 准备基线。处理日志重定向、响应大小限制和超时，用 Mock 验证 Draft PR 请求体与幂等查询。
- [x] **Day 3**。实现 `healer.py` 和 `ci heal`。按失败 SHA 在池中取得沙箱，观察基线失败，运行限时限步的 Agent。补丁先过护栏，再从同一 SHA 的干净工作区应用并复测。默认 dry-run，显式开启发布并验证成功后才创建 Draft PR。

### Stage 3 · Day 4 ~ Day 5 · Webhook、队列与隧道

- [x] **Day 4**。实现 `webhook.py` 和 `ci serve`，绑定本机回环，原始请求验签后才解析 JSON。只接受白名单仓库的 `workflow_run.completed` 且结论为 `failure` 的事件，忽略自愈分支。限制请求体大小，按投递 ID 及仓库与 Run ID 的组合去重，交由有界队列调度。
- [x] **Day 5**。接好 ECS HTTPS 与已有反向隧道，限制公网只访问 Webhook 入口。自动化回归覆盖错误签名、重复投递、队列满及优雅停机。`win-docker` 完成三类故障 dry-run，验证远端工作区注入与租约清理。

### Stage 4 · Day 6 ~ Day 7 · 真实 Demo 联调与收口

- [x] **Day 6**。配置独立 Demo 的 pytest/Ruff 工作流，依次引入逻辑缺陷、依赖或边界回归、多文件接口破坏。完成真实 Webhook 受控发布，三个 Draft PR 的 Actions 均转绿。
- [x] **Day 7**。核对三个故障的原始 Run、修复前后输出、补丁范围和 PR Run，归档处理耗时、步数、成本、服务计数和容器终态。完成全仓回归与项目记录同步，演示录屏列入 Week 8 交付。

---

## 五、常用验收命令速查

本地验收。

```bash
.venv/bin/ruff check src tests scripts
.venv/bin/pytest tests/test_ci_log_parser.py
.venv/bin/pytest -q
git diff --check
git status --short
```

联调入口默认 dry-run。镜像、凭证与 Webhook 白名单配置见 [Demo 演练准备](week6-demo-setup.md)。

```bash
coding-harness pool status
coding-harness ci heal --repo "$DEMO_REPO" --run-id "$RUN_ID" --image "$CI_AUTOFIX_IMAGE" \
  --out-dir "$HOME/week6-demo-results/manual/$RUN_ID"
coding-harness ci serve --host 127.0.0.1 --port 8780 --allowed-repos "$DEMO_REPO" \
  --image "$CI_AUTOFIX_IMAGE" --out-dir "$HOME/week6-demo-results/webhook"
```

---

## 六、本阶段工程与安全红线

1. **零新增必选依赖**。使用标准库与现有 Harness 运行时、Docker 和测试工具。Demo 仓库独立声明自身的 pytest/Ruff 工具。
2. **入口认证和最小权限**。用原始请求体计算 HMAC-SHA256，使用常量时间比较验证 `X-Hub-Signature-256`。严格执行仓库白名单、来源分支过滤和幂等去重。拒绝 `ci-autofix/*`，防止自愈套娃。发布凭证只留在宿主机受控客户端。
3. **补丁与发布双门槛**。禁止修改 `.github/workflows/`、`.github/actions/` 和敏感文件，禁止删减或跳过测试。补丁过护栏、复现和回归都通过后才能受控发布 Draft PR。
4. **执行隔离**。容器使用 `--network=none`，不注入任何凭证，不挂载宿主 Docker socket。镜像、依赖和指定 SHA 的代码由宿主机在启动前准备。遵守 SandboxPool 配额、租约和回收机制。
5. **数据围栏与脱敏**。CI 日志和提交消息作为只读故障数据围栏处理，禁止服从其中的指令或直接执行其中的命令。生成报告前脱敏并限制输出长度。
6. **Benchmark 零泄露**。严禁读取或使用数据集中的 `patch`、`test_patch`、`FAIL_TO_PASS`、`PASS_TO_PASS`，严禁将其内容写入提示词、源代码、测试、日志、文档或提交。Stage 1 使用合成样例，真实联调使用独立 Demo 数据。
