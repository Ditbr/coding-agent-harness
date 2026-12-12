# 05 · 执行运行时与沙箱池
[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

`SandboxRuntime` 把工作区操作交给本地目录或 Docker 容器。ACI 在其上执行命令、访问文件和导出改动，RepoMap 从中读取 Python 源码。`SandboxPool` 管理容器从获准启动到释放的资源配额，批跑和 CI 自愈用它限制并发。[运行时抽象](../../src/harness/runtime/base.py) · [沙箱池](../../src/harness/runtime/pool.py)

前置建议为第 01 讲，尤其是 `SandboxConfig`、`_make_runtime()` 与本地 Best-of-K 的装配。读完本讲，应能回答以下问题。[第 01 讲](01-cli-and-config.md)

- 命令超时为何返回 `124`，何时仍可导出工作区改动？
- 如何让本地 Best-of-K 以用户当前工作树为补丁基线，并在每轮结束时恢复原暂存状态？
- 容器数、内存、CPU 和单仓并发怎样共同约束一次租约？启动途中取消时，槽位何时归还？
- 隧道健康恢复与删除遗留容器分别由谁决定，需要哪些证据？

## 2. 文件地图

| 文件 | 行数约数 | 核心类型或函数 | 职责 |
| --- | ---: | --- | --- |
| [base.py](../../src/harness/runtime/base.py) | 109 | `SandboxRuntime`、`CommandResult`、`SearchResult` | 定义执行、文件、搜索与 Git 操作契约。 |
| [local.py](../../src/harness/runtime/local.py) | 209 | `LocalWorkspaceRuntime`、`_open_without_symlinks()` | 本地子进程、工作区路径检查、双树快照与回滚。 |
| [docker.py](../../src/harness/runtime/docker.py) | 562 | `DockerSandboxRuntime`、`WORKSPACE_PATH_SCRIPT` | 容器生命周期、容器内操作与补丁导出。 |
| [docker_exec.py](../../src/harness/runtime/docker_exec.py) | 114 | `DockerExecClient`、`open_exec_client()`、`exec_output()` | 复用 Engine API 连接，解析复用输出流。 |
| [docker_env.py](../../src/harness/runtime/docker_env.py) | 13 | `docker_environment()` | 构造 Docker 客户端用环境并保护回环地址。 |
| [search.py](../../src/harness/runtime/search.py) | 131 | `workspace_files()`、`search_files()` | 遍历、匹配、计数，也可在容器中作为脚本运行。 |
| [health.py](../../src/harness/runtime/health.py) | 371 | `TunnelHealthMonitor`、`ZombieReaper`、`GracefulStopController` | 探测 Docker 连通性、回收托管容器、协调停机。 |
| [pool.py](../../src/harness/runtime/pool.py) | 442 | `SandboxPool`、`SandboxLease`、`SyncSandboxPool` | 分配配额和租约，管理异步清理与同步桥接。 |

## 3. 核心数据结构与接口契约

### `SandboxRuntime` 和 `CommandResult`

`SandboxRuntime` 是 ABC。同步上下文进入时调用 `start()` 并返回自身，退出时调用 `stop()`。每条 shell 命令从工作区目录启动，文件系统保存跨命令状态，shell 变量和工作目录变更的作用域是当前命令。[抽象接口](../../src/harness/runtime/base.py)

| 方法 | 参数与默认值 | 契约 |
| --- | --- | --- |
| `start()` / `stop()` | 无 | 准备与释放工作区资源。本地 `stop()` 直接返回。 |
| `run_command(command, timeout=None)` | `timeout` 以秒计 | 返回 `CommandResult`。两实现都以 `timeout or config.cmd_timeout_seconds` 取有效值。 |
| `read_file(rel_path)` / `write_file(rel_path, content)` / `file_exists(rel_path)` | 工作区相对路径 | 读写 UTF-8 文本，判断普通文件是否存在。 |
| `list_files(rel_dir=".")` | 默认工作区根 | 返回工作区相对路径列表。 |
| `python_sources()` | 无 | 产出 `(path, source)`。基类筛选 `.py` 并跳过读取或解码错误，Docker 覆盖此方法做批读。 |
| `search(query, path, file_glob, max_matches)` | 四个必填参数 | 返回 `(total, counts, excerpts)`，即总命中行数、分文件计数和带行号的摘录。Docker 的 JSON 摘录项以列表传回。 |
| `git_diff()` | 无 | 导出基线到当前工作树的变更。 |
| `checkpoint(label)` / `rollback(label)` | 检查点名称 | 前者返回差异文本，本地实现另有关键字参数 `as_patch_base=False`。回滚未知名称时抛出 `KeyError`。 |

| `CommandResult` 字段 | 默认值 | 语义 |
| --- | --- | --- |
| `stdout` / `stderr` | 必填 `str` | 分流输出。`combined_output` 合并非空通道，有标准错误时加 `[stderr]` 标记，最后 `strip()`。 |
| `exit_code` | 必填 `int` | 进程状态，识别到的超时统一为 `124`。 |
| `duration_ms` | 必填 `int` | 单调时钟计算的整数毫秒。 |
| `timed_out` | `False` | 运行时是否识别到超时。 |
| `truncated` | `False` | 任一输出通道是否做过截断。 |

`truncate_head_tail(text, max_chars=8000, head_ratio=0.30)` 仅在预算为正且超预算时保留开头和结尾并插入省略标记。正常命令调用对 stdout 传 `max_output_chars`，对 stderr 传 `max(1000, max_output_chars // 2)`。以默认配置计算，分别保留 8000 和 4000 字符的原文，另计截断标记。[输出处理](../../src/harness/runtime/base.py) · [默认配置](../../src/harness/config.py)

### Docker 运行配置和执行协议

| 配置或参数 | 默认值 | 在 Docker 实现中的落点 |
| --- | --- | --- |
| `image`、`workdir` | `None`、`"/testbed"` | 镜像未给时取 `config.docker_image`，即默认 `"python:3.11-slim"`。 |
| `memory_limit` | `"2g"` | `--memory` 和 `--memory-swap` 使用同一值，限制内存且不给额外 swap 额度。 |
| `cpu_cores`、`pids_limit` | `2.0`、`256` | `--cpus` 设置 CPU 配额，`--pids-limit` 限制容器任务数。 |
| `network_disabled` | `True` | 添加 `--network none`，容器保有自身回环接口。 |
| `cmd_timeout_seconds`、`max_output_chars`、`pipefail` | `60`、`8000`、`True` | 提供普通命令的默认超时、输出预算和管道失败传播。 |
| `host_mount`、`workspace_src`、`platform`、`base_commit` | 均为 `None` | 宿主绑定挂载与复制工作区互斥，另可指定镜像平台及预期基提交。 |
| `startup_retries`、`startup_backoff_seconds`、`probe_before_start` | `3`、`5.0`、`False` | 首次尝试之外的重试上限、指数退避底数、是否先探测。前两项用 `max` 设零下限，重试次数须传整数。 |
| `pool_id`、`instance_id`、`repo`、`extra_labels` | 均为 `None` | 可选租约元数据和附加标签，托管标签与创建时间由运行时控制。 |

`DockerSandboxRuntime` 未传 `config` 时构造 `SandboxConfig(backend="docker")`，从 `workspace_src` 起均为仅关键字参数。`extra_labels` 中的 `coding-harness.managed` 若不是字符串 `"true"` 会触发 `ValueError`，每次构造启动参数都刷新 `coding-harness.created_at`。`labels` 返回副本。`build_run_args()` 还固定使用 `--cap-drop=ALL` 和 `--security-opt no-new-privileges`，保留镜像指定的用户。`--init` 给容器加入 init 进程，`--rm` 请求退出时自动删除，以 `/bin/sleep infinity` 维持工作区生命周期。[Docker 构造与启动](../../src/harness/runtime/docker.py)

| `DockerExecClient` 方法 | 参数 | 返回或职责 |
| --- | --- | --- |
| `exec_create(container, cmd, *, workdir)` | 容器、参数列表、工作目录 | 返回含 `Id` 的字典。 |
| `exec_start(exec_id, *, socket)` | exec ID、是否取 socket | 返回可关闭的流。 |
| `exec_inspect(exec_id)` | exec ID | 返回含 `ExitCode` 的字典，代码允许底层字段为 `None`。 |
| `close()` | 无 | 关闭客户端连接资源。 |

### 池配置、租约与健康记录

| `SandboxPoolConfig` 字段 | 默认值 | 含义 |
| --- | --- | --- |
| `max_containers` | `4` | 已预留槽位的上限，从启动到清理均计入。 |
| `memory_budget_mb` | `None` | 总内存配额，单位 MiB。`None` 省略总量检查。 |
| `cpu_budget` | `None` | 总 CPU 配额。`None` 省略总量检查。 |
| `max_per_repo` | `2` | 有仓库键时的默认并发上限。 |
| `repo_limits` | `{}`，每实例新建 | 按仓库键覆盖并发上限，构造池时复制字典。 |
| `pool_id` | `uuid.uuid4().hex[:8]` | 传入 Docker 标签供运维定位。 |

| 类型 | 字段及默认值 |
| --- | --- |
| `SandboxLease` | 冻结数据类，`lease_id`、`container_name`、`instance_id`、`repo`、`memory_mb`、`cpu_cores`、`acquired_at` 均必填。池分别生成 UUID 的十六进制串和 `time.time()` 采集的获得时间。 |
| `PoolMetrics` | `active`、`queued`、`acquired_total`、`released_total`、`release_errors`、`avg_wait_ms`、`peak_active`、`peak_memory_mb`、`active_memory_mb`、`active_cpus`、`active_by_repo` 均必填，由 `metrics()` 填充。无获准请求时平均等待为 `0.0`。 |
| `ManagedContainer` | 冻结数据类，`id`、`name`、`state`、`status`、`labels`、`created_at` 均必填。创建时刻可为 `None`。 |
| `ReapReport` | `scanned=0`、`dry_run=False`，`matched`、`removed`、`skipped_active`、`errors` 各自初始化为空列表，`to_dict()` 调用 `asdict()`。 |

| `TunnelHealthMonitor` 参数 | 默认值 | 语义 |
| --- | --- | --- |
| `probe_interval` | `30.0` | 正常探测间隔，单位秒。 |
| `failure_threshold` | `2` | 低于 1 时构造失败。连续失败达到阈值后进入 `DEGRADED`。 |
| `backoff_schedule` | `(5.0, 10.0, 20.0)` | 降级阶段按连续失败数减阈值取下标，最后一档封顶。空序列沿用正常间隔。 |
| `recover_cmd` | `None` | 读取 `HARNESS_TUNNEL_RECOVER_CMD`。字符串用 `shlex.split()`，空列表禁用恢复命令。 |
| `recover_cooldown` | `60.0` | 两次恢复尝试的最小间隔。 |
| `runner`、`clock` | `None`、`time.monotonic` | 默认执行器为 `subprocess.run`，测试可注入执行器与时钟。 |

[配置、租约及指标](../../src/harness/runtime/pool.py) · [健康与清理记录](../../src/harness/runtime/health.py)

## 4. 核心流程精讲

### 从资源请求到归还租约

`SandboxPool.acquire()` 的租约参数均为仅关键字参数。它是异步上下文管理器，进入后交出已启动的 `DockerSandboxRuntime`。`active_leases()` 给出调度元数据。池在单个事件循环内管理配额，`SyncSandboxPool` 用自己的后台事件循环为同步工作线程提供同一套规则。[调度实现](../../src/harness/runtime/pool.py)

```mermaid
flowchart TB
    request["acquire 校验资源请求并排队"] --> closed{"池已关闭？"}
    closed -->|"是"| reject["移除等待者并抛 RuntimeError"]
    closed -->|"否"| fit{"当前请求是队列中第一个可满足者？"}
    fit -->|"否"| waiting["等待配额变化或关闭通知"]
    waiting --> closed
    fit -->|"是"| health{"隧道处于 DEGRADED？"}
    health -->|"是"| gated["释放条件锁，等待探针恢复或池关闭"]
    gated --> closed
    health -->|"否"| admit["登记租约和资源占用，派发启动线程"]
    admit --> ready{"启动成功且清理尚未开始？"}
    ready -->|"是"| use["yield 已启动的运行时"]
    ready -->|"失败、取消或池已关闭"| release["复用同一清理任务"]
    use -->|"正常退出或异常"| release
    release --> stop["等待启动线程完成，再调用 stop()"]
    stop --> notify["归还配额，唤醒队列"]
    closing["close_all() 关闭准入并唤醒等待者"] -.-> release
```

### 隧道状态机

监视器初始为 `HEALTHY`。`probe_once()` 用 `docker info --format {{.ServerVersion}}` 探测，超时为 15 秒。退出码为零即记录成功、清零连续失败并唤醒等待者。启动时的 `_ensure_docker_ready()` 另要求版本输出非空。两处探测服务于不同的生命周期。[监视器](../../src/harness/runtime/health.py) · [启动探测](../../src/harness/runtime/docker.py)

```mermaid
flowchart LR
    healthy["HEALTHY"] -->|"连续失败达到 failure_threshold"| degraded["DEGRADED"]
    healthy -->|"成功清零，未达阈值的失败累加"| healthy
    degraded -->|"继续失败，退避至最后一档"| degraded
    degraded -->|"有恢复命令且冷却已到"| recover["运行恢复命令并记录结果"]
    recover -->|"等待后续探针确认"| degraded
    degraded -->|"探针成功，清零并唤醒等待者"| healthy
```

`_probe_lock` 串行化探测，`threading.Condition` 保护状态和同步等待。异步等待者保存各自事件与循环，成功时用 `loop.call_soon_threadsafe(event.set)` 通知。恢复命令退出以后仍须探测成功才重新准入，已有租约可以在降级期间退出。后台线程启动后立即探测。默认连续失败第 1 次仍等待 30 秒，第 2、3、4 次起分别等待 5、10、20 秒，此后保持 20 秒。恢复冷却从发起尝试时算起，失败也占用冷却期。等待超时返回 False，停止后台线程本身不会通知健康等待者。

## 5. 关键实现细节

### 本地检查点保留两棵树

1. **区分暂存区与工作树。** `checkpoint()` 用真实 index 的 `git write-tree` 取得 `staged`。`_snapshot_worktree()` 用临时 `GIT_INDEX_FILE` 先 `read-tree` 载入这棵树，再 `git add -A -- .` 和 `write-tree` 得到 `worktree`。从真实 index 的树起步，让已跟踪但后来被 ignore 的文件仍能入快照。`_checkpoints[label]` 保存 `(staged, worktree)`。
2. **确定导出基线。** `_diff_snapshot()` 优先用 `_patch_base`，其次是 `HEAD`，无 `HEAD` 时用 `git mktree` 得到空树。导出使用 `--binary --no-ext-diff --no-textconv`。`git_diff()` 对非 Git 工作区返回空字符串。Git 命令以 `surrogateescape` 解码，`apply_patch()` 用同样策略编码输入。
3. **隔离 Best-of-K 尝试。** `checkpoint(label, as_patch_base=True)` 把保存的工作树树 ID 设为 `_patch_base` 并返回空字符串。`rollback()` 先在临时 index 中快照当前工作树，使本轮新增、已进入快照的文件能被 `git restore --worktree` 移除，再按需用 `git restore --staged` 恢复真实 index。CLI 在 `finally` 调用回滚，每轮使用新运行时，选优后再应用该候选改动。[本地快照实现](../../src/harness/runtime/local.py) · [CLI 装配](../../src/harness/__main__.py)

临时 index 只隔离暂存状态。即使只调用本地 `git_diff()`，快照也可能向 Git 对象库写入内容。因此只读演示应使用模拟运行时或独立的非 Git 目录。

### 从容器启动到命令派发

- **重试针对启动故障。** `start()` 最多尝试 `startup_retries + 1` 次，`docker run` 的宿主等待是 `cmd_timeout_seconds + 10` 秒。启动超时清理同名容器，命中 `TRANSIENT_DOCKER_ERRORS` 且还有重试时也先清理，再按 `startup_backoff_seconds * (2 ** attempt)` 退避并探测。每次 `_ensure_docker_ready()` 都有独立的重试循环，默认最多探测 4 次，耗尽即中断外层启动。非瞬态运行失败直接报错，容器 ID 获取后的初始化异常走 `stop()`。
- **复制工作区早于 Git 检查。** 设置 `workspace_src` 时，`_copy_workspace()` 要求容器工作目录是绝对、非根且无 `..`。若复制后的文件 UID 与容器用户不符，则按容器 UID/GID 重新打包并复查。初始化随后按需加入 Git `safe.directory`。`host_mount` 则由 `docker run -v` 直接挂载到容器工作目录。
- **管道失败传播。** 本地调用 `bash -o pipefail -lc`，Docker 在 GNU `timeout` 内调用 `bash -o pipefail -c`，且先把测试环境的 Conda 路径放到 `PATH` 前面。开启 `pipefail` 时，末段命令成功仍会保留管道中最右侧非零退出码。设为 `False` 后使用 Bash 默认规则。
- **传输选择。** 带 stdin（包括空字符串）直接走 `docker exec -i`。其余调用由下表决定是否复用 SDK 连接。
- **识别超时并保留诊断。** 本地用 `start_new_session=True`，超时向进程组发 `SIGKILL` 并等待退出。Docker 用 `timeout --verbose --signal=KILL`，只有退出码 `137` 且 stderr 带 `timeout: sending signal KILL to command` 才认作容器内超时。宿主 CLI 或 SDK 等待逾期也归为超时，保留能取得的输出并保留容器。两后端均将识别到的超时转为 `timed_out=True` 和 `exit_code=124`。[本地执行](../../src/harness/runtime/local.py) · [Docker 执行](../../src/harness/runtime/docker.py) · [SDK 协议](../../src/harness/runtime/docker_exec.py)

### DockerExecClient 的降级边界

| 阶段 | 判断与结果 |
| --- | --- |
| `open_exec_client()` | `SANDBOX_DOCKER_EXEC=cli` 或 `DOCKER_TLS`、`DOCKER_TLS_VERIFY`、`DOCKER_CERT_PATH` 任一值非空时返回 `None`。未指定上下文时优先用 `DOCKER_HOST`，否则或主机为空时用 5 秒的 context inspect。上下文含非空 `TLSMaterial`、端点不以 `tcp://` 或 `unix://` 开头也返回 `None`。 |
| 建连 | 构造 `docker.APIClient(version="1.44", timeout=10, ...)`。捕获范围为 `ImportError`、`OSError`、`subprocess.SubprocessError`、`KeyError`、`ValueError`，没有兜底捕获所有 SDK 异常。 |
| `_prepare_sdk_exec()` | 没有客户端，或 `exec_create` 抛 `DockerException`、`RequestException`、`OSError` 时返回 `None`。此时命令尚未启动，CLI 可接手本次执行，客户端仍可供下次使用。 |
| `_read_sdk_exec()` | 拿到有效 ID 后进入可能已经执行的阶段。Requests 的 `Timeout` 和读帧超时转为 `TimeoutExpired`，其余上述三类异常包装为 `RuntimeError`。都不切 CLI 重放。 |

判断分界是 `if exec_id`。返回空 ID 走 CLI，返回字典缺 `Id` 则 `KeyError` 外抛。创建阶段的 Requests 超时属于 `RequestException`，可回退。进入 `exec_start(socket=True)` 后即使尚未收到首帧，也不能排除命令已产生副作用。此时协议错误直接上抛，超时走命令超时回执。`ExitStack` 在读流结束或异常时关闭响应和流，复用的客户端由 `stop()` 关闭。

`_execute()` 在创建 exec 前按单调时钟设定 `timeout + 10` 秒期限。这是 CLI 等待与 SDK 读帧共用的期限，`exec_create`、`exec_start` 和 `exec_inspect` 没有逐次传入剩余秒数。CLI 只用剩余时间，SDK 读帧前反复更新 socket 超时，每次最多读 64 KiB。优先用 HTTP 响应缓冲的 `read1`，否则用 `recv`，避免漏掉预读首帧。8 字节头按 `>BxxxI` 解出通道和长度，完整帧分别追加到 stdout（1）、stderr（2）。残缺头、短负载、未知通道或 `exec_inspect` 的退出码为 `None` 均报错。读帧超时只能带回已累积的完整帧。下节的导出超时重试由调用方单独开启。[读帧回归](../../tests/test_fix_regressions.py)

### Docker 补丁基线与临时 index

`_patch_base` 初始为 `"HEAD"`。若配置 `base_commit`，`start()` 检查 `git log -1 --format='%H%n%P%n%s'` 取得实际提交、父提交串和标题。接受实际提交与 `base_commit` 相同，或父提交串恰好等于 `base_commit` 且标题为 `"SWE-bench"` 的镜像。后一分支处理评测镜像在基提交之上已有的测试文件移除。通过检查后用实际 HEAD 的提交哈希作为补丁基线，避免把镜像自带的改动重复导出。

`git_diff()` 在容器内用 `mktemp -d` 建目录，设置 `GIT_INDEX_FILE`，以 `git read-tree` 装入基线。接着 `git add -A -- :/` 将整个工作树采入临时 index，排除 `__pycache__`、`*.pyc`、`*.pyo`、`.pytest_cache`、`.ruff_cache`、`.mypy_cache` 所对应的路径模式，再用 `git diff --cached --binary --no-ext-diff` 对基线导出。`trap … EXIT` 处理 shell 正常退出时的清理。`_checked_command()` 以 30 秒执行并保留完整输出，只有显式 `retry_timeout=True` 且第一次超时才重试一次，补丁导出启用这一重试。[基线检查与导出](../../src/harness/runtime/docker.py)

### 工作区搜索和代理边界

- **一次容器命令完成搜索。** `DockerSandboxRuntime.search()` 读取共用的 `search.py`，用 `shlex.join()` 封装脚本及参数，再通过一次 30 秒的 `_execute(..., full_output=True)` 取得 JSON。`search_files()` 用完整相对路径或文件名匹配 glob。正则编译失败时退为字面量，字面量回退和不含反斜杠、`^`、`$`、括号、`*`、`+`、`?`、`{` 的合法表达式先在整文件上预筛，最后按行匹配。`max_matches` 只截取全局摘录，计数继续累加，每条摘录取去除两端空白后的前 160 字符。
- **本地路径。** `_resolve_safe()` 拒绝绝对路径，对解析后的目标做根目录包含检查。搜索仅在未覆写 `list_files` 和 `read_file` 且支持 `dir_fd` 时走普通文件快路径，禁止跟随链接打开后再用 `fstat` 确认类型。打开抛 `OSError` 则回到普通读取的路径检查。遍历遇到子目录 `.git`、`__pycache__`、`.venv`、`venv`、`node_modules`、`.pytest_cache` 时跳过，这不能限制显式指定起点的访问。
- **Docker 路径。** 文件脚本拒绝绝对路径，除最终目标外还逐段检查链接展开路线。只有列表模式一律拒绝含 `..` 的输入，且额外过滤 `.git`。读写和列表将两种明确的越界诊断转成 `PermissionError`，存在性检查只看退出码。读取和写入使用 30 秒完整输出，存在性探测为 10 秒。非越界的非零退出在读取时转成 `FileNotFoundError`，写入时转成 `RuntimeError`。Docker 读字节后按 UTF-8 替换非法序列，本地文本读取则可能抛 `UnicodeDecodeError`。搜索单独校验解析后的起点和文件，复用本地遍历规则。批读 Python 源码则另按 Git 索引筛选，详见[第 07 讲](07-repomap.md)。
- **宿主回环代理豁免。** `docker_environment()` 复制映射，将 `127.0.0.1`、`localhost`、`::1` 放在最前面，合并 `NO_PROXY` 和 `no_proxy` 的原有条目，去空白、保序去重，再写回两种大小写。覆盖的是 Docker 客户端环境，Docker SDK 还设 `trust_env=False`。系统代理可以继续服务其他宿主请求，回环 Docker 隧道则直连。[共享搜索](../../src/harness/runtime/search.py) · [本地文件与搜索](../../src/harness/runtime/local.py) · [容器文件与搜索](../../src/harness/runtime/docker.py) · [代理处理](../../src/harness/runtime/docker_env.py) · [SDK 连接](../../src/harness/runtime/docker_exec.py)

### 配额、回收与停机

`SandboxPool(config, runtime_factory=None, health_monitor=None)` 要求容器数至少为 1，总内存和 CPU 预算非负，CPU 预算还须有限。总预算为零会拒绝所有正请求。等待时间从入队累计到准入，包含健康等待，不含启动耗时。启动失败仍计入 `acquired_total`。

1. `acquire()` 要求 `image`，`instance_id`、`repo` 默认空字符串，`workdir` 默认为 `"/testbed"`，`config`、`platform`、`base_commit`、`host_mount`、`workspace_src` 默认为 `None`。仅当没传 `config`，才从 `SANDBOX_MEMORY_LIMIT` 和 `SANDBOX_CPU_CORES` 覆盖默认资源值。
2. `parse_memory_mb()` 接受非负整数、数字字符串及大小写不限的 `m` / `g` 后缀，`None` 转为 `0`，`g` 乘 `1024`。租约要求内存和 CPU 为正，CPU 还必须有限。池将无后缀的 Docker 内存值补成 `m`，并用 `Decimal(str(cpus))` 记账。单项请求大于总预算时直接失败。
3. `_fits()` 同时检查容器数、仓库并发、累加内存、累加 CPU。仓库键为空或对应上限 `<= 0` 时略过单仓限制。`_next_waiter()` 取队列中最早能满足配额的请求，同仓堵住时其他可满足的请求能前进。`_admit()` 在启动前记入占用，`_release()` 先等启动任务完成再停止容器，最后唤醒候选。`asyncio.shield()` 让借用者取消时仍保留启动和清理任务。
4. `close_all()` 封闭准入，同时唤醒等槽位和等健康恢复的请求。`_schedule_release()` 保证正常退出与池关闭共享同一个清理任务。释放指标中，`released_total` 包含清理抛错的归还，`release_errors` 记录抛出的异常。`close_all()` 返回该批未抛异常的停止操作数。
5. `ZombieReaper.reap(*, max_age_seconds=1800, dry_run=False, active_names=None, now=None)` 先用 Docker 标签过滤查询，再逐项核验 `coding-harness.managed=true`。先跳过 `active_names`，然后选终态 `exited`、`dead`、`created` 或达到年龄门槛的对象。年龄先读有限的 `coding-harness.created_at`，再尝试有时区的 Docker `CreatedAt`。`dry_run` 只记录候选。删除使用经基本校验的容器 ID，单项错误写进报告并继续。
6. `GracefulStopController` 第一次收到 `SIGINT` 或 `SIGTERM` 时设置 `stopping` 并执行首信号回调，由调用方停派和收尾。第二次执行注册的全部紧急清理回调，随后抛出 `KeyboardInterrupt`。批跑的首信号路径还会解除等待隧道恢复的队列阻塞。[租约和清理](../../src/harness/runtime/pool.py) · [回收与信号](../../src/harness/runtime/health.py) · [批跑集成](../../tests/test_batch_pool_integration.py)

**排队与记账的分界。** `_Waiter(eq=False)` 按对象身份出队。降级时用 `FIRST_COMPLETED` 等待健康任务或共享关闭信号，退出等待时取消并收拢未完成的健康任务，再检查关闭、队列和当前状态。工厂在条件锁内同步构造运行时，若构造失败或容器名已在 `_active` 中，请求只在 `finally` 出队并通知其他等待者。成功登记后才算一次获得，即便随后 `start()` 失败也要经过释放流程。

**释放计数的证据边界。** `close_all()` 对首次关闭时的活动集合共享同一个 `gather`，后续调用复用其结果。Docker 的 `_remove()` 忽略非零返回码和 10 秒超时，故 `release_errors == 0` 只能说明池未捕获停止异常。确认无残留还要查容器列表。第二次信号触发紧急清理时，即使某个回调抛错也会继续执行其余回调，首个错误作为 `KeyboardInterrupt` 的异常原因，强停期间的重复信号直接返回。

### SyncSandboxPool 如何跨线程交接租约

1. **进入。** 同步池与异步池构造参数相同。后台守护线程 `sandbox-pool` 独占新事件循环。工作线程在锁内检查 `_closing`，用 `asyncio.run_coroutine_threadsafe` 提交异步管理器的 `__aenter__()`，释放锁后才等 `Future.result()`。借用代码在工作线程运行，启动和停止则由异步池通过 `asyncio.to_thread` 派发。
2. **中断。** 等待进入时遇到 `BaseException` 先尝试取消 Future。取消成功仅表示桥接 Future 接受取消，已派发的启动线程仍可能运行，异步池要等它结束并停止运行时才归还容量。若取消失败且 `done()`、未取消、`exception() is None`，调用者可能尚未接过租约。这时只要池尚未关闭，就补交 `__aexit__(None, None, None)`，抑制清理等待中的普通异常并重抛原异常。[交接中断测试](../../tests/test_sandbox_pool.py)专门模拟这个时间窗口。
3. **退出与关闭。** 正常退出或借用体抛错都在 `finally` 提交 `__aexit__(None, None, None)` 并在锁外等待，借用体异常由同步上下文传播。`close()` 可在借用体返回之前停止活动容器，线程 `join()` 等的是事件循环线程。若关闭已开始，改由池接管。并发 `close()` 共享一个 `_shutdown()` Future，等待 `close_all()` 后安排停循环，线程取消并收拢剩余任务、关闭异步生成器和默认执行器，最后关闭循环。调用者等待线程结束，`close()` 本身不返回停止计数。
4. **快照。** `metrics()` 与 `active_leases()` 经 `_snapshot()` 用 `call_soon_threadsafe` 在循环线程读取并回传结果。若已标记 `_stopping_loop`，则先等待线程退出再直接读取。同步接口会阻塞调用者，不能在该循环线程上等待自身。

## 6. 与项目实验和演进的关联

### Week 5 · 从单容器生命周期到批量资源调度

| 集成项 | 远端 `win-docker` 的 Stage 3 记录 | 对应代码 |
| --- | --- | --- |
| 并发配额与仓库错峰 | 6 个任务，并发峰值 3，单仓峰值 1，`peak_memory_mb=6144`，`release_errors=0`。 | `_fits()`、`_next_waiter()`、`metrics()` |
| 标签回收 | 删除 2 个托管容器，无标签对照保留。 | `list_managed_containers()`、`reap()` |
| 首次 `SIGINT` | 停派 3–4 题、完成 1–2 题，终态受管容器 0 残留。 | `GracefulStopController`、`SyncSandboxPool.close()` |

生成批跑通过同步池接入资源调度。Week 5 记录的运行时调度参数不改变 `--resume` 指纹，因而可以调整并发安排后继续既有批次。[Week 5 开发日志](../devlog-week5.md)

### Week 7 · 校验护栏在实机上的行为

`FIX-057` 加固了 Docker 文件接口的路径和软链接检查，`FIX-058` 加入本地进程组超时清理和搜索边界过滤。远端 `win-docker` 正式审计使用 `2g` 内存与 256 PID，Stage 5 用 `256m` 与 256 PID 复跑，两次均为 **6/6 通过、0 容器残留**。[Week 7 开发日志](../devlog-week7.md)

| 审计项 | 日志记录的可观测结果 |
| --- | --- |
| 内存与 swap | 达上限时 OOM 计数增加，容器仍可执行命令。 |
| PID 上限 | 达上限后新增进程被拒，回收后命令可运行。 |
| 工作区边界 | 读写、存在性检查、列表与搜索保持在工作区边界内。 |
| 网络隔离 | 仅有回环接口，TCP 与 DNS 探测受阻。 |
| 超时进程组 | 返回 124，后台进程清理后仍可导出 Diff。 |
| 权限降级 | 有效能力为零，`NoNewPrivs=1`，特权挂载被拒。 |

该实测覆盖表中的六项，CPU 配额由 `build_run_args()` 的 `--cpus` 参数配置。下节实验以离线断言核对构造与调度，实机审计结论以开发日志为准。[审计记录](../devlog-week7.md) · [参数断言](../../tests/test_security_stress.py)

## 7. 关键设计取舍与常见坑

- **本地文件接口的边界只覆盖接口操作。** `run_command()` 直接在宿主启动 Bash，`cwd` 设为工作区，进程仍以调用者权限运行。Docker 的 `host_mount` 也直接关联宿主工作区，要求独立副本时对应的构造参数是 `workspace_src`。
- **检查点的恢复粒度随实现而变。** 本地的两棵树保留暂存与未暂存区别，普通 ignore 规则仍影响未跟踪文件是否入树，回滚也不会移动 `HEAD`。Docker 在带 `base_commit` 时保存 `git_diff()`，恢复时重置到接受的基线再应用差异。未配置时检查点用 `git diff --binary`，回滚按当前 index 恢复跟踪文件并清理未跟踪项，再应用差异。
- **区分退出码与超时标志。** 普通命令可以自己退出 `124`，判断运行时是否执行超时处理应读 `timed_out`。Docker 宿主等待超时保留容器以便继续收集信息，进程的最终状态仍取决于容器内执行与 daemon。
- **内存预算是预留配额。** `active_memory_mb` 加总每个活动租约声明的内存上限。它不采集进程实时 RSS，启动阶段即纳入统计。
- **租约结束后由新容器接手下一次请求。** `acquire()` 每次调用工厂创建运行时。老容器的停止失败可能留下资源，`ZombieReaper` 按托管标签和年龄规则补充回收。
- **活动租约保护来自调用方名单。** `active_names` 先于年龄与状态判断。遗漏活跃容器名称时，达到年龄门槛的托管容器可成为候选，即使 Docker 显示其仍在运行。
- **列表和搜索的文件集合可能不同。** 优化的本地搜索用 `regular_only=True`，Docker 搜索走 `workspace_files()`，而 Docker 列表使用自己的容器脚本。`max_matches` 限制返回的摘录量，搜索仍然遍历以得到总数。[本地实现](../../src/harness/runtime/local.py) · [Docker 实现](../../src/harness/runtime/docker.py) · [搜索实现](../../src/harness/runtime/search.py) · [池和回收](../../src/harness/runtime/pool.py) · [标签回收](../../src/harness/runtime/health.py)

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [base.py](../../src/harness/runtime/base.py) → [local.py](../../src/harness/runtime/local.py) 的 `run_command()`、`checkpoint()`、`rollback()` | 哪些状态封装成返回值，基线和暂存区如何分别恢复？ |
| 2 | [docker.py](../../src/harness/runtime/docker.py) → [docker_exec.py](../../src/harness/runtime/docker_exec.py) → [docker_env.py](../../src/harness/runtime/docker_env.py) → [search.py](../../src/harness/runtime/search.py) | 哪个阶段可安全切换传输方式，哪些数据留在单次容器命令里处理？ |
| 3 | [pool.py](../../src/harness/runtime/pool.py) → [health.py](../../src/harness/runtime/health.py) | 何时记账，什么事件唤醒下一位请求，清理如何避免重复？ |
| 4 | [池测试](../../tests/test_sandbox_pool.py) → [隧道测试](../../tests/test_tunnel_health.py) → [启动测试](../../tests/test_docker_startup.py) → [批跑集成测试](../../tests/test_batch_pool_integration.py) → [安全测试](../../tests/test_security_stress.py) | 对照取消启动、恢复唤醒、复制失败清理、首信号停派和加固参数断言。实机安全用例只读结论。 |

从仓库根目录执行。用例使用替身、参数构造或临时夹具，无需模型凭据，且不启动 Docker 或网络服务。筛选跳过实机审计和会写 Git 的临时仓库用例，Python 字节码和 pytest 缓存均关闭。

```bash
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_sandbox_pool.py tests/test_tunnel_health.py -q
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_docker_startup.py tests/test_security_stress.py -q -k 'test_docker_start or test_docker_run or test_workspace_copy or test_workspace_src_and_host_mount or test_workspace_blocks or test_workspace_lists or test_workspace_allows or test_docker_workspace_rejects'
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_batch_pool_integration.py -q -k test_batch_first_signal_unblocks_pool_waiting_for_tunnel_recovery
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_fix_regressions.py -q -k 'sdk_exec_reads_prefetched_frames or docker_host_exec_timeout'
```

第一条对照同仓队头阻塞、启动取消和探针唤醒，40 项通过。第二条核对参数、启动重试、工作区复制及两端的越界和内部链接行为，23 项通过。第三条在模拟的降级状态发首个停止信号，断言健康等待取消且运行时工厂未被调用，1 项通过。第四条验证 SDK 预读帧与宿主超时后的补丁导出，3 项通过。

## 9. 思考题

1. 本地某文件在本轮启动前既有已暂存变更，也有额外未暂存变更。本轮用 `as_patch_base=True` 建检查点后再改它，补丁和回滚分别针对什么？

   <details><summary>参考思路</summary>

   以两类原有变更都已叠加的工作树快照为补丁基线，所以导出的是本轮新增差异。回滚把工作树恢复到 `saved_worktree`，再把真实 index 恢复到 `saved_index`，用户原有的两类改动继续保持原来的暂存关系。

   </details>

2. 池剩余一个槽位，仓库 A 达到单仓上限，队首来自 A，后面是仍能满足内存和 CPU 预算的仓库 B。B 何时可启动？若隧道降级呢？

   <details><summary>参考思路</summary>

   `_next_waiter()` 跳过当前不满足配额的 A，选择 B。监视器处于 `DEGRADED` 时，B 释放条件锁等待健康或关闭事件，恢复后重新竞争准入。有租约的 A 可以继续结束并释放资源。

   </details>

3. Docker 命令返回 `137` 时，可以判定它耗尽了命令时间吗？如果响应在宿主侧超时又怎样？

   <details><summary>参考思路</summary>

   `137` 还须伴随 GNU `timeout` 发送 KILL 的诊断才满足容器内超时分支。宿主等待抛出 `TimeoutExpired` 时直接标记超时并保留已捕获输出和容器。两种识别到的超时均映射为 `124`，调用方可以继续尝试导出工作区。

   </details>

上一讲：[04 · 上下文工程](04-context.md) / 下一讲：[06 · ACI 工具与验证门禁](06-tools-and-verification.md)
