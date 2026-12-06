# Coding Agent Harness 开发日志（Week 6 Day 1–7）

> 2026-12-06 · [Week 6 计划](week6-plan.md) · [项目进展](progress.md) · [总执行计划](../plan.md) · [问题台账](../fix.md) · [Week 5 开发日志](devlog-week5.md)

---

## 一、Day 1–4 · CI 自愈核心模块与安全纵深防御

- `log_parser.py` 清洗 Actions 时间戳、ANSI 和命令前缀，从 pytest、unittest、Ruff 和通用日志提取失败信息。复现目标以 `./` 处理前导连字符，并用 `shlex.quote` 引用 shell 参数，防止选项和命令注入。日志以 `<ci_log_data>` 围栏包裹，转义其中的 HTML 特殊字符，将不受信任的内容作为数据传给模型，降低 Prompt Injection 风险。
- `guardrails.py` 用严格的 Unified Diff 状态机校验补丁，拦截对 `.github/workflows/`、`.github/actions/` 与敏感文件的修改，禁止删除测试文件或测试函数，也禁止新增 skip/xfail。Draft PR 报告截断并脱敏后输出。
- `github_client.py` 仅用 Python 标准库。GET 遇到 302 跨 origin 跳转时永久剥离 `Authorization`，后续跳回原 origin 也不恢复，POST 一律拒绝重定向。日志压缩包限制下载体积和解压体积，防止 zip bomb。
- `healer.py` 隔离基线、修复、复验、发布四个工作区，通过 `GIT_ASKPASS` 从进程环境读取凭证，凭证零落盘。`_RedactingLLM`、运行轨迹、补丁和报告各自脱敏。修复与独立复验容器均使用 `--network=none`，补丁须通过静态护栏，再在干净容器中通过复现命令和回归命令两道门禁。
- `webhook.py` 用 `ThreadingHTTPServer` 接收事件，后台 Worker 在独立事件循环中消费有界 `asyncio.Queue`，直接使用 `SandboxPool`。入口只接受单个有效 `Content-Length` 并拒绝 `Transfer-Encoding`，防止请求走私。原始请求先通过 HMAC-SHA256 验签，再解析 JSON。按仓库白名单筛选，忽略 `ci-autofix/*`，成功入队后才写入有界去重记录。`coding-harness ci heal` 和 `coding-harness ci serve` 默认以 dry-run 执行，显式传入 `--create-pr` 才允许发布。

## 二、Day 5 · 跨远端 Docker 实测与实战踩坑根治

macOS 控制面接入 `win-docker` 时，远端 Docker 无法 bind mount 本地目录。`workspace_src` 通过 `docker cp` 将代码注入独立的 `/ci-workspace`，保留镜像 `/testbed` 中的依赖。归档属主按容器用户 UID/GID 自动归一化，容器继续使用 `--cap-drop=ALL`。

三类故障均在 `win-docker` 上用 `deepseek-flash` 完成 dry-run，**3/3** 通过，每例 6 步，合计 **¥0.0425**，受管容器 **0** 残留。演练入口与步骤已归档。 [Actions 工作流示例](ci-autofix-workflow-example.yml) · [Demo 演练准备](week6-demo-setup.md)

## 三、Day 6 · 真实 GitHub Demo 仓库端到端 Draft PR 转绿闭环

在公开仓库 `Ditbr/ci-autofix-demo` 中，Push 触发 GitHub Actions 红灯。公网 Webhook 经阿里云 ECS（`<ECS_PUBLIC_IP>`）反向隧道送达本机 `ci serve`，在远端 `win-docker` 复现故障，使用 `deepseek-flash` 修复，再在独立干净容器中验证。只有验证通过才用省去 `Workflows: Write` 的最小权限 PAT 推送 `ci-autofix/*` 分支并创建 Draft PR。三个 Draft PR 的 GitHub Actions 均转绿。 [公开 Demo 仓库](https://github.com/Ditbr/ci-autofix-demo)

- <a id="fix-055"></a>**FIX-055 · Python 缓存混入补丁**。没有 `.gitignore` 的仓库跑 pytest 后留下 `__pycache__/*.pyc`，`git add -A` 将其带入补丁，触发二进制护栏拒绝。Docker 容器默认注入 `PYTHONDONTWRITEBYTECODE=1`，`git_diff()` 排除各层级的 Python 字节码、pytest、Ruff 与 mypy 缓存。
- <a id="fix-056"></a>**FIX-056 · 失败报告缺失**。`CIHealer.heal` 之前只在成功路径写入 `report.json`。现在指定 `out_dir` 时，各返回状态统一原子写入脱敏的 `report.json`，便于排查复现失败、护栏拒绝及发布错误。

| 故障分支 | 失败 CI | Draft PR（修复分支） | PR CI | 修改文件 | 步数 | 耗时 | 成本 |
| --- | --- | --- | --- | --- | ---: | ---: | ---: |
| `demo/case1-logic-bug` | [#47612164732](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612164732) | [#1](https://github.com/Ditbr/ci-autofix-demo/pull/1) · `ci-autofix/47612164732` | [#47612260288](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612260288) · `success` | `pricing.py` | 6 | 45.4s | ¥0.0200 |
| `demo/case2-edge-regression` | [#47612285177](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612285177) | [#2](https://github.com/Ditbr/ci-autofix-demo/pull/2) · `ci-autofix/47612285177` | [#47612395223](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612395223) · `success` | `pricing.py` | 6 | 62.0s | ¥0.0167 |
| `demo/case3-multifile-interface` | [#47612422428](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612422428) | [#3](https://github.com/Ditbr/ci-autofix-demo/pull/3) · `ci-autofix/47612422428` | [#47612638584](https://github.com/Ditbr/ci-autofix-demo/actions/runs/47612638584) · `success` | `pricing.py`、`receipt.py` | 7 | 136.6s | ¥0.0212 |

实战合计 **¥0.0579**。`/healthz` 终态为 `accepted_total=3`、`processed_total=3`、`ignored_total=21`、`duplicate_total=0`、`in_flight=0`、`queue_depth=0`。`SandboxPool` 为 `acquired_total=6`、`released_total=6`、`release_errors=0`。`win-docker` 终态受管容器 **0** 残留。

## 四、Day 7 · 全仓验收与 Week 7 衔接

全仓测试从 Week 5 的 **253 passed** 增至 **437 passed, 36 subtests passed**，Ruff 全绿，零新增必选依赖。Week 7 承接红队安全压测、10K+ 文件大仓库性能压测，以及严格类型检查与覆盖率封板。
