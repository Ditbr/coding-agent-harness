# 11 · CI 自愈

[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

CI 自愈把一次 GitHub Actions 失败变成一条受控的修复流水线：Webhook 验签收事件，日志解析器提取失败上下文，`CIHealer` 在隔离沙箱中复现、交给 Agent 修复，先检查静态护栏，再在独立工作区复验。只有显式开启发布且复验通过，才推送 `ci-autofix/*` 分支并创建 Draft PR。它复用第 05 讲的 `SandboxPool` 租约、第 06 讲的 ACI 工具注册表和第 08 讲的 `AgentController`，自己负责输入信任边界、补丁门禁与发布权限。[CI 包出口](../../src/harness/ci/__init__.py) · [CLI 装配](../../src/harness/__main__.py)

上游入口有两个：`coding-harness ci heal` 单次修复（`_run_ci_heal`）和 `coding-harness ci serve` 常驻 Webhook（`_run_ci_serve` → `serve_webhook`）。两者默认 dry-run，只有显式 `--create-pr` 才允许发布。读完本讲，应能回答：一个伪造的 Webhook 请求会在哪一层被拒绝；一个"删掉失败测试"的补丁会在哪一步被拦截；为什么修复容器里验证通过还不够，必须再开一个干净容器复验。

## 2. 文件地图

| 文件 | 行数约数 | 核心类型/函数 | 职责 |
| --- | ---: | --- | --- |
| [`src/harness/ci/webhook.py`](../../src/harness/ci/webhook.py) | 459 | `WebhookConfig`、`CIWebhookService`、`verify_github_signature`、`serve_webhook` | HTTP 入口：验签、白名单、去重、有界队列与异步 worker。 |
| [`src/harness/ci/healer.py`](../../src/harness/ci/healer.py) | 499 | `HealRequest`、`HealReport`、`CIHealer`、`_RedactingLLM` | 端到端状态机：拉日志→复现→修复→护栏→独立复验→发布。 |
| [`src/harness/ci/log_parser.py`](../../src/harness/ci/log_parser.py) | 211 | `CIFailureContext`、`parse_ci_failure`、`build_heal_prompt` | 清洗 Actions 日志，识别失败测试并推断复现命令，构造围栏提示。 |
| [`src/harness/ci/guardrails.py`](../../src/harness/ci/guardrails.py) | 347 | `PatchPolicy`、`validate_ci_patch`、`render_pr_body` | Unified Diff 状态机校验与脱敏 PR 正文渲染。 |
| [`src/harness/ci/github_client.py`](../../src/harness/ci/github_client.py) | 315 | `GitHubClient`、`WorkflowRunInfo`、`FailedJobLog`、`GitHubAPIError` | 纯标准库 REST 客户端：Run、日志压缩包、PR 查询与创建。 |
| [`src/harness/ci/__init__.py`](../../src/harness/ci/__init__.py) | 37 | `__all__` | 汇总公开符号。 |

对应测试：[`tests/test_ci_webhook.py`](../../tests/test_ci_webhook.py)（306 行）、[`tests/test_ci_healer.py`](../../tests/test_ci_healer.py)（478 行，真实 Git 克隆 + 进程内假沙箱）、[`tests/test_ci_log_parser.py`](../../tests/test_ci_log_parser.py)（364 行）、[`tests/test_github_client.py`](../../tests/test_github_client.py)（409 行，注入 opener 替身）。

## 3. 核心数据结构与接口契约

### `WebhookConfig`（frozen dataclass）

`__post_init__` 要求 `secret` 与非空 `allowed_repos`，逐项调用 `_validate_repo`，四个容量字段必须是 `type(value) is int` 且 `>= 1`，端口在 `0..65535`。[源码](../../src/harness/ci/webhook.py)

| 字段 | 默认值 | 含义 |
| --- | --- | --- |
| `secret` | 必填，`field(repr=False)` | HMAC-SHA256 验签密钥，repr 不显示。 |
| `allowed_repos` | 必填 | 仓库白名单，构造时归一为 `frozenset`。 |
| `host` / `port` | `"127.0.0.1"` / `8780` | 监听地址。 |
| `max_body_bytes` | `1_048_576` | 请求体上限（1 MiB）。 |
| `max_queue_size` / `worker_concurrency` | `32` / `2` | 有界队列容量与并发 worker 数。 |
| `dry_run` | `True` | 默认不发布 PR；复现与回归仍执行。 |
| `docker_image` / `regression_cmd` | `"python:3.12-slim"` / `"pytest -q"` | 沙箱镜像与回归命令。 |
| `out_dir` | `None` | 报告根目录，实际写入 `out_dir/<repo>/<run_id>/`。 |
| `max_steps` / `max_cost_usd` / `explorer_mode` | `30` / `0.50` / `"preflight"` | 修复 Agent 预算与探索模式。 |
| `dedupe_capacity` | `1000` | 去重记录 FIFO 容量。 |

### `HealRequest` 与 `HealReport`

`HealRequest` 关键字段：`repo`（必填）、`run_id`（默认 `"local"`）、`commit_sha=""`、`base_branch="main"`、`local_repo`/`log_file`/`raw_log`/`repro_cmd`（默认 `None`）、`regression_cmd="pytest -q"`、`docker_image="python:3.12-slim"`、`dry_run=True`、`max_steps=30`、`max_cost_usd=0.50`、`explorer_mode="preflight"`。另有 `run_url=""`、`commit_message=""`、`out_dir=None`。本地仓库与非空日志可以省去远端克隆和日志拉取，模型调用与 Docker 仍需单独准备。[源码](../../src/harness/ci/healer.py)

`HealReport` 记录 `repo`、`run_id`、`commit_sha`、`model`、`repro_cmd`、`regression_cmd`、`status`、`branch_name`、`pr_url`/`pr_number`、`root_cause`、`changed_files`、`patch`、三段命令输出（`repro_before_output`、`repro_after_output`、`regression_output`）、`steps`/`seconds`/`cost_usd`/`cost_cny`、`violations`、`errors` 与 `artifacts` 路径表。`HealStatus` 是 8 值 `Literal`：

| 状态 | 触发条件 |
| --- | --- |
| `fixed_pr_created` | 复验通过且发布成功（非 dry-run）。 |
| `fixed_dry_run` | 复验通过，dry-run 不发布。 |
| `not_reproduced` | 修复前复现命令退出码为 `0`。 |
| `agent_failed` | Agent 抛异常、状态非 `finished` 或补丁为空白。 |
| `guardrail_rejected` | `validate_ci_patch` 有违规，或补丁含已配置凭据。 |
| `regression_failed` | 复验容器里补丁应用失败、复现仍失败或回归失败/超时。 |
| `skipped_duplicate` | 发布模式下已存在同 head 分支的 open PR。 |
| `error` | 其余异常路径；报告仍会脱敏落盘。 |

### `GitHubClient` 的公开接口

`WorkflowRunInfo` 字段：`run_id`、`repo`、`head_sha`、`head_branch`、`conclusion`、`status`、`html_url`、`workflow_name`、`event`、`pull_requests`；`FailedJobLog` 字段：`job_id`、`name`、`conclusion`、`html_url`、`log_text`。两者都提供 `to_dict()`。公开方法：

| 方法 | 关键约束 |
| --- | --- |
| `get_workflow_run(repo, run_id)` | `_validate_repo` + `_validate_id`（拒绝 bool 与非正整数）。 |
| `get_default_branch(repo)` | 读取仓库默认分支，供 base 分支缺省时使用。 |
| `fetch_failed_job_logs(repo, run_id, *, max_jobs=5)` | `max_jobs` 必须是非负整数；`per_page=100` 按 `Link` 头 `rel="next"` 翻页，只收失败 job。 |
| `find_existing_autofix_pr(repo, *, head_branch)` | 查询 `state=open` 且 `head=<owner>:<head_branch>` 的 PR，取第一个。 |
| `create_draft_pr(repo, *, title, body, head, base, draft=True)` | `head` 必须以 `ci-autofix/` 开头；`base` 非空、无控制字符且不等于 `head`。 |
| `post_pr_comment(repo, pr_number, body)` | 同样先过仓库与 ID 校验。 |

[源码](../../src/harness/ci/github_client.py)

构造函数 `GitHubClient(token="", *, api_base="https://api.github.com", opener=None, max_log_bytes=10 MiB, timeout=30)`：`opener` 可注入替身（测试正是这样离线跑的），缺省用带 `_NoRedirect` 的 urllib opener；`__repr__` 只输出类名，不回显任何状态。[源码](../../src/harness/ci/github_client.py)

### `CIFailureContext` 与 `PatchPolicy`

`CIFailureContext` 字段：`tool`（`"pytest" | "unittest" | "ruff" | "generic"`）、`failed_tests`、`failed_files`、`inferred_repro_cmd`、`error_summary`、`excerpt`、`job_name=""`、`workflow_name=""`。`PatchPolicy` 默认值：`max_files=10`、`max_patch_bytes=50_000`、`forbidden_prefixes=(".github/workflows/", ".github/actions/")`、`forbidden_filenames=(".env", ".env.local", ".env.production", "id_rsa", "id_ed25519")`、`allow_test_deletions=False`、`allow_skip_markers=False`。`validate_ci_patch` 返回 `PatchValidationResult(ok, files, patch_bytes, violations)`。[日志解析](../../src/harness/ci/log_parser.py) · [护栏](../../src/harness/ci/guardrails.py)

## 4. 核心流程精讲

```mermaid
flowchart TB
    hook["POST /webhook/github"]
    frame{"单一 Content-Length 且无 Transfer-Encoding？"}
    sig{"HMAC-SHA256 验签通过？"}
    filter{"workflow_run completed failure 且仓库在白名单？"}
    dedupe{"(repo, run_id) 或 delivery 已登记？"}
    queue["put_nowait 进入有界队列，成功后才登记去重"]
    worker["worker 协程调用 healer.heal(request)"]
    dup{"非 dry-run 且已有同分支 open PR？"}
    ctx["_load_context：raw_log → log_file → GitHub 拉日志"]
    base["base 工作区：克隆并 detach 到失败 SHA"]
    repair["repair 工作区租约：先跑复现命令"]
    repro{"复现命令退出码非 0？"}
    agent["AgentController 修复，产出补丁"]
    guard{"validate_ci_patch 与凭据检查通过？"}
    verify["verify 工作区新租约：apply_patch 后重跑复现与回归"]
    pass{"复现和启用的回归都通过且未超时？"}
    dry{"dry_run？"}
    publish["delivery 工作区：apply --index、commit、askpass push、Draft PR"]
    report["指定输出目录时尝试写脱敏报告"]

    hook --> frame
    frame -->|"否"| r400(["400/413"])
    frame -->|"是"| sig
    sig -->|"否"| r401(["401"])
    sig -->|"是"| filter
    filter -->|"否"| r202(["202 ignored 或 403/400"])
    filter -->|"是"| dedupe
    dedupe -->|"是"| rdup(["202 duplicate"])
    dedupe -->|"否"| queue
    queue -->|"队列已满，不登记"| busy(["503 queue_full"])
    queue -->|"成功"| worker --> dup
    dup -->|"是"| skip(["skipped_duplicate"])
    dup -->|"否"| ctx --> base --> repair --> repro
    repro -->|"否"| nr(["not_reproduced"])
    repro -->|"是"| agent
    agent -->|"失败或空补丁"| failed(["agent_failed"])
    agent -->|"finished 且补丁非空"| guard
    guard -->|"否"| gr(["guardrail_rejected"])
    guard -->|"是"| verify --> pass
    pass -->|"否"| rf(["regression_failed"])
    pass -->|"是"| dry
    dry -->|"是"| fd(["fixed_dry_run"]) --> report
    dry -->|"否"| publish --> fp(["fixed_pr_created"]) --> report
    skip --> report
    nr --> report
    failed --> report
    gr --> report
    rf --> report
    publish -->|"异常"| err(["error"]) --> report
```

### Webhook 入口的拒绝顺序

`_WebhookHandler` 的 socket 超时为 10 秒，`do_POST` 按固定顺序处理：先校验请求帧（`Content-Length` 恰好一个、ASCII 数字、无 `Transfer-Encoding`），去掉前导零（全零归一为 `0`），用 `(len(length), length) > (len(limit), limit)` 的字符串元组比较避免超大整数转换，超限回 `413`；读满 body 后**先验签再解析 JSON**，`json.loads` 传入 `parse_constant=_invalid_json_constant` 拒绝 `NaN`/`Infinity`，并捕获 `RecursionError`。`verify_github_signature` 要求头以 `sha256=` 开头，用 UTF-8 编码的 secret 对收到的原始 body 字节算 HMAC-SHA256，再用 `hmac.compare_digest` 比较小写十六进制摘要与去掉前缀的头值。即使 JSON 语义相同，换行或空格变化也要重新签名。签名不覆盖事件头和 delivery 头。路由在 `parse_request` 中统一分发：`/healthz` 只允许 GET，`/webhook/github` 只允许 POST，其余路径 `404`、错方法 `405`，所有响应带 `X-Content-Type-Options: nosniff` 且 `Connection: close`。[源码](../../src/harness/ci/webhook.py)

`_receive` 的过滤链：非 `workflow_run` 事件 → `202 ignored(unsupported_event)`；`action != "completed"` 或 `conclusion != "failure"` → `ignored(not_failed_completion)`；仓库不在白名单 → `403`；`head_branch` 以 `_BRANCH_PREFIX`（`ci-autofix/`）开头 → `ignored(autofix_branch)`，防止修复分支自己的失败再触发修复；`run_id` 非正整数 → `400`。

### 队列、worker 与去重的原子性

`CIWebhookService` 除逐连接处理线程外，还管理两条主线：`ThreadingHTTPServer` 的 HTTP 线程和一个跑 `asyncio.run(self._run_workers())` 的专用事件循环线程。HTTP 侧通过 `_dispatch` 在 `_dispatch_lock`（`RLock`）内检查 `_accepting`，再 `asyncio.run_coroutine_threadsafe` 把协程投递到 worker 循环。`worker_concurrency` 个 `_work()` 协程消费 `asyncio.Queue(max_queue_size)`，单个任务异常只记日志，worker 存活。

去重键是 `(repo, run_id)` 有序字典加 `X-GitHub-Delivery` 集合的双索引：**先 `put_nowait` 成功入队，才写入 `_runs`/`_deliveries`**；`QueueFull` 返回 `503 queue_full` 且不消耗去重容量，GitHub 重投仍有机会。`_runs` 达到容量上限时弹出最旧条目并同步移除其 delivery。停机时 `_request_stop` 先停派，默认等待 `_queue.join()` 排空在途任务；`serve_webhook` 用 `GracefulStopController` 注册紧急清理，第二次信号 `abort=True` 取消排空。`/healthz` 暴露 `queue_depth`、`in_flight`、六个计数器（`accepted_total`、`processed_total`、`ignored_total`、`duplicate_total`、`rejected_total`、`queue_full_total`）、池指标和隧道健康子集。[源码](../../src/harness/ci/webhook.py) · [停机控制](../../src/harness/runtime/health.py)

**并发重投的判定点。** 锁保护跨线程投递，去重发生在单一事件循环内。成功路径从查重、构造请求、`put_nowait` 到登记之间没有挂起点。非空 delivery 在整个服务内共享，同一 delivery 换仓库也会重复。同一仓库同一 run 换 delivery 仍重复，缺 delivery 仍可按 run 去重。重复请求不刷新 FIFO，也不登记新的 delivery。worker 抛异常后仍在 finally 增加 `processed_total`、调用 `task_done()`，不会删除去重键。重启或淘汰才可能重新受理，因此 202 和已处理计数都无法证明修复成功。

`_receive()` 从 `head_sha`、`html_url`、`head_commit.message` 取字符串，目标分支按 `head_branch → repository.default_branch → main` 回退。镜像、回归命令、预算与发布开关取服务配置。Webhook 过滤没有校验来源仓库是否为 fork，不能把示例工作流中的额外条件当作此入口的保证。

### Webhook 响应码速查

| 码 | 触发条件 |
| --- | --- |
| `200` | `GET /healthz` 正常返回健康快照，不执行 Webhook 验签。 |
| `400` | 请求帧非法（多个/非数字 `Content-Length`、携带 `Transfer-Encoding`）、读到短 body、JSON 解析失败、workflow_run 事件顶层非对象、`run_id` 非严格正整数。 |
| `401` | 签名头缺失、前缀不是 `sha256=` 或 HMAC 不匹配。 |
| `403` | 仓库不在 `allowed_repos` 白名单。 |
| `404` / `405` | 未知路径 / 方法与路由不匹配（`/healthz` 仅 GET，`/webhook/github` 仅 POST）。 |
| `413` | body 超过 `max_body_bytes`。 |
| `503` | 队列已满（`queue_full`）不消耗去重键，服务停止接单时也可能返回 `stopping`。 |
| `202` | 正常受理（`queued`）、重复（`duplicate`）或忽略（`unsupported_event`/`not_failed_completion`/`autofix_branch`）。 |

### CLI 装配层

`_run_ci_heal` 在构造 `HealRequest` 前做入口校验：无 `--repo` 时必须有 `--local-repo`（此时 repo 记为 `local/demo`）；`--max-steps` 必须为正、`--max-cost` 必须有限且为正；任一 `needs_log`/`needs_sha` 成立就需要正整数 run ID。只有拉日志或创建 PR 才强制 `GITHUB_TOKEN`，仅补 SHA 可匿名请求。单次入口还检查模型密钥配置。沙箱池固定 `SandboxPoolConfig(max_containers=1, max_per_repo=1)`，成功路径先后申请两次租约，同一时刻最多持有一个。退出码约定：`fixed_dry_run`、`fixed_pr_created`、`skipped_duplicate` 为 `0`，其余终态为 `1`。`_run_ci_serve` 要求 `GITHUB_WEBHOOK_SECRET` 与白名单（`--allowed-repos` 或 `CI_ALLOWED_REPOS`）都非空，池容量 `max_containers=worker_concurrency`，默认 `--workers 2`、`--max-per-repo 1`、`--max-queue-size 32`、`--out-dir runs/week6/webhook`，可选内存预算与 `--tunnel-recover` 隧道恢复监控。serve 只在 `--create-pr` 时强制 GitHub 凭据，启动时不预检模型配置。正常停服返回 0，`_run_ci` 捕获 `OSError` 或 `ValueError` 时返回 2。[CLI 源码](../../src/harness/__main__.py)

### Healer 的四工作区状态机

`heal()` 在 `tempfile.TemporaryDirectory(prefix="ci-healer-")` 下按需建立最多四个 Git 工作区：`base`（失败 SHA 的只读基线）、`repair`（Agent 修复）、`verify`（独立复验）、`delivery`（发布）。主要阻塞调用经 `_in_worker` 包装：`asyncio.to_thread` + `asyncio.shield`，取消时先等线程真正停止再上抛，避免线程继续使用已释放的租约。

1. **加载上下文。** `_load_context` 优先 `raw_log`，其次 `log_file`，空白日志继续回退。远端缺 SHA 或仍缺日志时才查 Run，仅后者再取失败 job 日志（要求 `run_id != "local"`）；日志先 `_redact` 再解析。无可用日志直接 `error`。
2. **基线。** `_prepare_base` 对 `local_repo` 或 `https://github.com/<repo>.git` 执行 `_clone`（`--no-hardlinks --no-local --template=`），本地未指定 SHA 时取克隆的 HEAD，远端必须先拿到 SHA。`rev-parse --verify --end-of-options <sha>^{commit}` 后 `checkout --detach`。
3. **修复租约。** `_repair_and_verify` 用 `replace(cfg.sandbox, backend="docker", network_disabled=True, docker_image=...)` 构造沙箱配置，租约 `workdir="/ci-workspace"` 保留镜像默认工作区里预装的依赖。先跑显式 `repro_cmd` 或解析器推断的命令。这里只检查退出码，`0` 即 `not_reproduced`，非零不区分测试失败与环境错误；否则 `_run_agent` 装配 `_RedactingLLM` + `build_default_tool_registry` + `AgentController` 修复。
4. **护栏在租约外。** 修复租约释放后才执行 `validate_ci_patch`，另检查补丁是否含任一已配置凭据。任何违规 → `guardrail_rejected`，**不会进入复验**。
5. **独立复验。** 从 `base` 重新克隆 `verify`，申请新租约，令 `workspace_src` 指向新副本，复用相同镜像、提交与断网配置。只把 `report.patch` 传入 `apply_patch`，先复现，成功且 `regression_cmd.strip()` 非空才执行回归命令；应用失败、退出码非 `0` 或 `timed_out` 都是 `regression_failed`。修复容器的临时改动不会随租约传递。这里检查命令结果，不解析失败 ID，也不对比基线回归集合，与第 09 讲的差集判定不同。
6. **发布。** `_publish` 再克隆 `delivery`，`check-ref-format` 校验 base 分支，`git apply --index --whitespace=nowarn`、`add -A`、以 `CI Healer <ci-healer@users.noreply.github.com>` 身份 commit，经 `_askpass` push `HEAD:refs/heads/ci-autofix/<run_id>`，最后 `create_draft_pr(draft=True)`。

`heal()` 处理正常终态和被捕获的异常后，若指定 `out_dir`，会尝试把脱敏报告原子写入 `report.json`（`_atomic_write`：同目录 mkstemp + `os.replace`）；返回前整个报告再经 `_redacted_report` 脱敏（`status` 与 `artifacts` 的键除外）。报告写入遇到 `OSError` 会移除报告路径并改记 `error`。只有复验通过且指定输出目录时，`_write_review_files` 才在发布前写 `pr_body.md` 与脱敏后的 `fix.patch` 供人工审查，轨迹路径记入 `artifacts["trajectory"]`。[源码](../../src/harness/ci/healer.py)

## 5. 关键实现细节逐条剖析

### 按执行顺序核查补丁护栏

1. 以 UTF-8 字节数衡量大小，默认上限 50,000，空白直接拒绝。统一 diff 结构不完整或无法解析也会产生违规。
2. 检查旧、新和重命名路径。统一分隔符，检查危险分量后去掉空分量和单点，按规范化路径去重再检查文件数（默认最多 10）。禁止前缀按开头匹配，禁用文件名匹配完整路径或末段，名单不等价于任意通配符。
3. 旧或新路径命中测试规则就检查该段。默认禁止删测试文件、删测试函数和新增跳过标记，允许增加正常回归测试。函数名差集包含异步函数，无法判断同名函数内的断言是否被削弱。
4. Healer 再扫描原始补丁中已配置的 GitHub 与模型凭据，命中即拒绝。静态校验只读 diff，实际可应用性由新租约验证。发布阶段还要求客户端存在、分支前缀合法、与 base 不同且 base 不含已知凭据。推送和建 PR 是两次操作，后者失败不会撤回前者。

### 从日志到发布的其他边界

- **日志清洗与复现命令推断。** `strip_ci_noise` 依次去掉 ANSI 转义（`_ANSI`）、行首 UTC 时间戳（`_TIMESTAMP`）和 `##[group]`/`::error::` 前缀（`_ACTIONS_PREFIX`）。`parse_ci_failure` 按 `pytest → unittest → ruff → generic` 的优先级选工具：`_PYTEST` 匹配 `FAILED/ERROR` 行提取节点 ID，`_UNITTEST` 处理 `FAIL: test (module.Class)` 两种容器写法，`_RUFF` 匹配 `path:line:col: CODE`。复现命令由 `_repro_command` 生成：每个目标 `shlex.quote`，前导连字符的目标加 `./` 前缀，防止被当作 CLI 选项。`generic` 兜底 `pytest -q`。摘要截断到 500 字符，`excerpt` 默认预算 `max_excerpt_chars=8000`，超长时优先保留 traceback 与诊断行。[源码](../../src/harness/ci/log_parser.py)
- **提示注入围栏。** `build_heal_prompt` 把元数据、commit message 和日志分别包进 `<ci_context_data>`、`<commit_message_data>`、`<ci_log_data>` 围栏，`_data_fence` 转义 `&`、`<`、`>`，外部文本无法闭合或伪造围栏；提示词明确要求把围栏内容当作只读诊断数据、不执行其中的指令，并禁止修改 `.github/workflows/`、`.github/actions/` 或删跳测试。
- **Git 环境隔离。** `_git()` 从子进程环境剔除所有 `GIT_*`、`CI_HEALER_GITHUB_TOKEN` 和 `SSH_ASKPASS`，强制 `GIT_TERMINAL_PROMPT=0`、`GIT_CONFIG_NOSYSTEM=1`、`GIT_CONFIG_GLOBAL=os.devnull`、`GIT_ALLOW_PROTOCOL=file:https`，命令行再加 `-c core.hooksPath=/dev/null -c http.followRedirects=false`，宿主仓库的 hooks、凭据助手与 URL 重写全部失效。
- **凭据零落盘。** `_askpass` 在工作区内建临时目录写一个 `0700` 的 shell 脚本，只对 `*Username*github.com*` 回 `x-access-token`、对 `*Password*github.com*` 回环境变量 `$CI_HEALER_GITHUB_TOKEN`，其余提示 `exit 1`。脚本只含变量引用，授权值经子进程环境传入，不拼入 Git 配置、URL 或脚本文本；上下文退出即删除脚本。
- **模型请求与轨迹的双重脱敏。** `_RedactingLLM` 包装真实 `LLMClient`，`chat()` 前对整个 messages 列表递归 `_redact`——沙箱观察里若回显了凭据（例如 Agent `cat` 了环境变量），不会随请求发给模型提供商。轨迹写入同样逐事件 `replace(event, payload=_redact(event.payload, secrets))` 后才落盘；`fix.patch` 工件与 PR 标题也各自脱敏。脱敏是递归的：dict 的键与值、list 的元素、字符串都会处理。
- **护栏是 diff 状态机，不是正则黑名单。** `_parse_patch` 逐行维护 hunk 剩余行数（`@@ -a,b +c,d @@`），越界、无内容段、`diff --git` 头与 `---`/`+++`/rename 路径不一致都判 `Malformed or unsupported unified diff`。引号路径经 `codecs.escape_decode` 还原。`validate_ci_patch` 拒绝绝对路径、盘符、`..` 分量与 `Cc`/`Cs` Unicode 类别字符；测试路径判定为路径含 `tests` 目录分量或文件名匹配 `test_*.py`/`*_test.py`；删除测试文件（`deleted file mode` 或 `+++ /dev/null`）、删除测试函数（removed 与 added 的 `def test_*` 名字差集）、新增 skip/xfail 标记（`_SKIP_MARKER` 覆盖 pytest 与 unittest 写法）分别产生独立违规。[源码](../../src/harness/ci/guardrails.py)
- **PR 正文先脱敏再排版。** `render_pr_body` 对每个字段先 `redact_api_keys`；`run_url` 只有 scheme 为 http/https、有 hostname 且无空白/尖括号时才渲染为链接；`root_cause` 转义 Markdown 特殊字符；输出块用 `_bounded_excerpt` 截到 3000 字符，代码围栏长度按内容中最长反引号串动态加长；整篇渲染完再做一次全局脱敏。
- **GitHub 客户端的重定向与 Token 策略。** `_validate_repo` 用 `[A-Za-z0-9._-]+/[A-Za-z0-9._-]+` 全匹配并拒绝 `.`/`..` 路径段；`_validate_id` 拒绝 bool 与非正整数。`Authorization` 经 `add_unredirected_header` 发送，`_NoRedirect` 关闭 urllib 自动跳转后手动处理：最多 `_MAX_REDIRECTS=5` 次，POST 一律拒绝重定向，跨 origin 的 http 目标拒绝，`send_token = send_token and target_origin == origin` 使 Token **一旦剥离永不恢复**。响应体默认限 `_DEFAULT_MAX_BYTES=10 MiB`；日志 zip 按 `PK\x03\x04` 魔数识别，解压逐条目扣减 `max_log_bytes` 预算防 zip bomb。`fetch_failed_job_logs` 默认 `max_jobs=5`，按 `Link` 头 `rel="next"` 翻页。错误消息经 `_error` 脱敏，`__repr__` 不回显 Token。[源码](../../src/harness/ci/github_client.py)
- **`_safe_run_id` 的分支名消毒。** 去掉非 `[A-Za-z0-9._-]` 字符、截断 200 字符、折叠连续点、去首尾点，循环剥掉 `.lock` 后缀（Git 拒绝该结尾的引用名），空结果回退 `"local"`。Webhook 与 Healer 共用它保证分支名一致。

## 6. 与项目实验/演进的关联

- **远端 dry-run 3/3。** Week 6 Day 5 在 `win-docker` 上用 `deepseek-flash` 完成三类故障的 dry-run，每例 6 步，合计 **¥0.0425**，受管容器 0 残留；远端无法 bind mount 时 `workspace_src` 经 `docker cp` 注入 `/ci-workspace`。[Week 6 开发日志](../devlog-week6.md)
- **真实 Draft PR 转绿 3/3。** 公开 Demo 仓库的三个故障分支（逻辑 Bug、边界回归、多文件接口破坏）经 Webhook 触发，Draft PR 的 Actions 全部 `success`，步数 6/6/7，合计 **¥0.0579**；`/healthz` 终态 `accepted_total=3`、`processed_total=3`、`ignored_total=21`，池 `acquired_total=6`、`released_total=6`。[Week 6 开发日志](../devlog-week6.md) · [演练准备](../week6-demo-setup.md)
- **FIX-055 与 FIX-056。** 无 `.gitignore` 仓库的 `__pycache__/*.pyc` 曾混入 `git add -A` 的补丁触发二进制护栏，修复方式是容器注入 `PYTHONDONTWRITEBYTECODE=1` 且 `git_diff()` 排除缓存；`report.json` 从仅成功路径写入改为所有终态统一原子落盘。[Week 6 开发日志](../devlog-week6.md)
- **测试规模封板。** Week 6 结束时全仓测试从 Week 5 的 253 passed 增至 **437 passed, 36 subtests passed**，Ruff 全绿、零新增必选依赖；CI 模块的四个测试文件贡献了其中的验签、状态机与护栏用例。[Week 6 开发日志](../devlog-week6.md)
- **两种接入模式。** Webhook 模式订阅原生 `workflow_run` 事件；Runner 模式把示例工作流放进目标仓库，在自托管 runner 上直接 `ci heal --create-pr`，`if` 条件同样过滤 `ci-autofix/*` 与 fork 仓库。[Actions 工作流示例](../ci-autofix-workflow-example.yml) · [学习笔记 Week 6](../../learn.md)

## 7. 关键设计取舍与常见坑

- **验签在 JSON 解析之前。** 未验签的 body 连解析器都不进，恶意 JSON 的递归深度、常量注入都影响不到服务。同理，去重登记放在入队成功之后：若先登记再入队，`QueueFull` 会把这次投递永久标记为重复，GitHub 重投将被 `202 duplicate` 吞掉。
- **护栏在修复租约之外、复验租约之前。** 静态校验不需要容器，先拒绝坏补丁能省一次租约；而复验必须用从 `base` 新克隆的工作区——修复容器里 Agent 可能改过测试环境、装过依赖，只有干净容器里的"复现转绿 + 回归通过"才是可信证据。
- **`skipped_duplicate` 只在发布模式检查。** dry-run 不调用 `find_existing_autofix_pr`，避免无 Token 场景的多余 API 依赖；发布模式下同分支已有 open PR 时直接短路，不拉日志也不开沙箱。
- **`_in_worker` 的 shield 不是装饰。** `asyncio.to_thread` 的协程被取消并不会停止线程；不 shield 的话，取消路径会立刻释放租约而线程还在用工作区。这里选择取消时继续等待线程结束，代价是停机稍慢，换来资源生命周期正确。
- **dry-run 不等于不执行。** `dry_run=True` 只关掉 push 与 PR 创建，复现、Agent 修复、独立复验照常发生，费用照常产生。CLI 侧 `--create-pr` 才要求 `GITHUB_TOKEN` 的写权限；拉日志也需要 Token（Actions read）。
- **去重容量是有界 FIFO，不是无限集合。** 容量作用在 `(repo, run_id)` 有序字典上：达到 `dedupe_capacity=1000` 时弹出最旧条目，并把它关联的 delivery 从 `_deliveries` 集合中同步移除。这意味着极老的失败重投可能被再次受理——对 CI 场景这是可接受的：发布模式仍可查已有 open PR，但 dry-run 或无 open PR 时可能重复消耗模型与沙箱资源。
- **字符串比较请求体长度。** `(len(length), length) > (len(limit), limit)` 先比位数再比字典序，等价于数值比较却不用把攻击者控制的超长数字串转成 `int`。桌面后端 `_body` 也先限位数，再把短数字串转成整数比较。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`log_parser.py`](../../src/harness/ci/log_parser.py)：`strip_ci_noise` → `parse_ci_failure` → `build_heal_prompt` | 四种工具的诊断行如何变成一条可执行的复现命令？围栏挡住了什么？ |
| 2 | [`guardrails.py`](../../src/harness/ci/guardrails.py)：`_parse_patch` → `validate_ci_patch` → `render_pr_body` | 哪些 diff 结构被判 malformed？删测试与加 skip 分别在哪条分支被拦？ |
| 3 | [`healer.py`](../../src/harness/ci/healer.py)：`heal` → `_load_context` → `_prepare_base` → `_repair_and_verify` → `_publish` | 四个工作区各自的生命周期？每个 `HealStatus` 从哪条分支返回？ |
| 4 | [`webhook.py`](../../src/harness/ci/webhook.py)：`do_POST` → `_receive` → `_run_workers` → `shutdown` | 请求在哪几层被拒绝？去重与队列的写入顺序为何不能颠倒？ |
| 5 | [`tests/test_ci_healer.py`](../../tests/test_ci_healer.py)：`FakeRuntime` 与 `test_dry_run_uses_independent_workspaces_and_writes_redacted_artifacts` | 测试如何断言修复容器先停、复验容器从干净基线开始、凭据不出现在任何产物？ |
| 6 | [`tests/test_ci_webhook.py`](../../tests/test_ci_webhook.py)：验签、请求帧与去重用例 | 每个拒绝分支对应哪个响应码？`QueueFull` 为何不写去重键？ |

在仓库根目录使用已安装项目的 `.venv`。GitHub 测试注入 opener，Webhook 测试只监听回环临时端口。四工作区测试依赖临时仓库的 Git 写入，本节只读其断言，另用合成输入验证 Healer 在缺日志时提前返回。

```bash
env -i PATH="$PATH" .venv/bin/python -B -m pytest -p no:cacheprovider -o tmp_path_retention_policy=none -q tests/test_ci_log_parser.py tests/test_github_client.py
env -i PATH="$PATH" .venv/bin/python -B -m pytest -p no:cacheprovider -o tmp_path_retention_policy=none -q tests/test_ci_webhook.py
env -i PATH="$PATH" .venv/bin/python -B -c 'from unittest.mock import Mock; from harness.ci.healer import CIHealer, HealRequest; pool = Mock(); r = CIHealer(pool).heal_sync(HealRequest("example/demo")); assert r.status == "error" and r.errors == ["No usable CI failure log was provided"]; pool.acquire.assert_not_called()'
```

前两条分别通过 108 和 23 项，覆盖日志清洗、护栏、重定向、验签、并发去重和停机排空。第三条断言通过，未申请租约或调用模型。

## 9. 思考题

1. 攻击者向 `/webhook/github` 发送一个 body 为 `{"workflow_run": ...}`、签名头缺失但 `Content-Length` 合法的请求，以及一个签名正确但 `Transfer-Encoding: chunked` 的请求，各得到什么响应？为什么？

   <details>
   <summary>参考思路</summary>

   前者在验签层得到 `401 invalid signature`——`verify_github_signature` 要求头存在且以 `sha256=` 开头，body 不会被 JSON 解析。后者在请求帧层得到 `400 invalid Content-Length`——`do_POST` 显式拒绝任何携带 `Transfer-Encoding` 的请求，防止请求走私，验签根本不会执行。

   </details>

2. 队列已满时收到一个合法的新失败事件，随后 GitHub 按同一 `X-GitHub-Delivery` 重投。两次响应分别是什么？如果去重登记发生在入队之前，结果会有什么不同？

   <details>
   <summary>参考思路</summary>

   第一次 `put_nowait` 抛 `QueueFull`，返回 `503 queue_full`，`queue_full_total` 加一但不写去重键；重投时队列若已腾出空间则正常 `202 queued`。若先登记去重，重投会命中 `_deliveries` 返回 `202 duplicate`，这次失败将永远丢失修复机会——这正是源码注释"Commit the dedupe keys only after successful admission"的含义。

   </details>

3. Agent 的工作区里复现命令已经转绿，但补丁把 `tests/test_value.py` 中一个失败的 `def test_...` 函数整体删除。报告终态是什么？如果改成给该测试加 `@pytest.mark.skip` 呢？两种情况会消耗复验容器的租约吗？

   <details>
   <summary>参考思路</summary>

   都是 `guardrail_rejected`。前者触发 `Test function deletion`（removed 与 added 的测试函数名差集非空），后者触发 `Test skip marker`（`_SKIP_MARKER` 匹配 added 行）。`validate_ci_patch` 在修复租约释放后、`verify` 克隆之前执行，违规即返回，不会申请复验租约。

   </details>

---

上一讲：[10 · MCP 双向协议](10-mcp.md) / 下一讲：[12 · 看板与桌面工作台](12-dashboard-and-desktop.md)
