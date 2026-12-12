# 01 · 总入口与配置系统
[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

CLI 是应用的总装配入口。`main()` 把命令行分发给各个处理函数，`_run_solve()` 把运行时、模型客户端、工具、事件流和 Agent 装配成一次运行。`HarnessConfig` 是统一的配置契约，应用可以把同一组类型交给各组件，同时保留各入口自己的参数和默认覆盖规则。[入口源码](../../src/harness/__main__.py) · [配置源码](../../src/harness/config.py)

读完本讲，应能追踪一个参数从 `argparse` 或进程环境到组件构造函数的路径，解释一次 `solve` 在哪里打开和关闭资源，并从 CLI 输出区分参数错误、运行状态与生成的补丁。掌握这条调用链后，再分别进入模型、工具和 Agent 模块看内部实现。

## 2. 文件地图

| 文件 | 入口 | 核对重点 |
| --- | --- | --- |
| [pyproject.toml](../../pyproject.toml) | `project.scripts`、`optional-dependencies` | 安装命令、运行与构建依赖 |
| [config.py](../../src/harness/config.py) | `LLMConfig.from_env()`、`HarnessConfig.from_env()` | 哪些默认值可以被环境变量覆盖 |
| [`__main__.py`](../../src/harness/__main__.py) | `build_parser()`、`main()`、`_run_solve()` | 参数校验、资源作用域与退出码 |
| [桌面服务](../../src/harness/desktop/service.py) / [CI 自愈](../../src/harness/ci/healer.py) | `_merge_settings()`、`CIHealer.heal()` | 配置来源与加载时机 |
| [test_cli.py](../../tests/test_cli.py) | `test_cli_solve_wires_all_harness_flags_for_docker_backend` 等 | 从构造参数、输出与返回值验证分发 |
| [桌面测试](../../tests/test_desktop_server.py) / [模型测试](../../tests/test_llm_client.py) | `test_settings_persist_merge_clear_and_reset`、`test_env_configuration_supports_cny_rates` | 对照保存设置与进程环境中的费率换算 |

### 包结构与零必选依赖

`coding-agent-harness` 要求 Python `>=3.11`，使用 `setuptools.build_meta` 构建，从 `src/` 查找包，并把 `harness.dashboard` 的 `assets/*.html` 纳入包数据。`[project.scripts]` 将 `coding-harness` 映射到 `harness.__main__:main`。直接运行 `python -m harness` 时，模块入口使用 `raise SystemExit(main())` 把返回值传给操作系统。[打包配置](../../pyproject.toml)

`dependencies = []` 让基础安装不引入第三方 Python 运行时包。标准库可以承担 CLI 解析、本地运行和轻量 AST 仓库图。Docker SDK、排名算法和评测工具按能力安装。`setuptools>=68.0` 属于构建依赖，Git、Docker 守护进程及模型服务属于相应工作流需要的外部系统。

| 可选依赖组 | 声明内容 | 用途 |
| --- | --- | --- |
| `docker` | `docker>=7.0.0` | Docker 执行后端。 |
| `repomap` | `tree-sitter>=0.23.0`、`tree-sitter-python>=0.23.0`、`networkx>=3.3`、`scipy>=1.11` | Python 语法解析与 PageRank 排名。 |
| `eval` | `swebench==5.0.2` | SWE-bench 评测。 |
| `dev` | `pytest>=8.0.0`、`ruff>=0.6.0`、`mypy>=1.11.0`、`pytest-cov>=5.0.0` | 测试、静态检查和覆盖率。 |
| `all` | 显式列出上面四组的全部包及相同版本约束 | 一次安装全部可选能力。 |

`[tool.mypy]` 设置 `strict = true`、`python_version = "3.11"` 和 `mypy_path = "src"`。因此 CI 中的 `mypy src/harness` 已采用 `mypy --strict` 的检查模式。对列明的第三方模块，覆盖配置允许缺失导入。覆盖率在 `[tool.coverage.run]` 中以 `harness` 为采集目标，并通过 `show_missing = true` 显示遗漏行。**85% 门禁由 CI 命令的 `--cov-fail-under=85` 设置**。Ruff 的配置为 `line-length = 100`、`target-version = "py311"`，pytest 默认从 `tests` 收集用例。[工具配置](../../pyproject.toml) · [CI 工作流](../../.github/workflows/ci.yml)

## 3. 配置体系逐层拆解

四个配置类型都使用 `@dataclass(slots=True)`。`slots=True` 限定实例的属性集合，字段仍可赋值。表里的默认值来自直接构造数据类，环境变量列只记录 `config.py` 中两条 `from_env()` 路径实际读取的变量。`from_env()` 读取进程环境，构造本身不加载工作区 dotenv 文件。[配置源码](../../src/harness/config.py)

### `LLMConfig`

| 字段 | 默认值 | 对应环境变量 | 工程含义 |
| --- | --- | --- | --- |
| `base_url` | `"https://api.openai.com/v1"` | `LLM_BASE_URL` | OpenAI 兼容网关基地址。 |
| `api_key` | `""` | `LLM_API_KEY` 为空白或缺失时可从 `LLM_API_KEYS` 取首个有效项 | 兼容单密钥的字段，`from_env()` 设为合并后密钥池首项。 |
| `model` | `"deepseek-chat"` | `LLM_MODEL` | 请求的模型标识。 |
| `temperature` | `0.0` | `LLM_TEMPERATURE` | 采样温度基线，`solve` 会为每次尝试重新设定。 |
| `max_tokens` | `8192` | `LLM_MAX_TOKENS` | 单次模型请求的生成 Token 上限。 |
| `timeout_seconds` | `120` | `LLM_TIMEOUT_SECONDS` | 模型请求超时秒数。 |
| `max_retries` | `3` | — | 客户端重试配置，环境加载沿用字段默认值。 |
| `input_cost_per_1m_usd` | `0.27` | `LLM_INPUT_COST_PER_1M_USD` / `LLM_INPUT_COST_PER_1M_CNY` | 每百万普通输入 Token 的美元费率。 |
| `cached_input_cost_per_1m_usd` | `0.07` | `LLM_CACHED_INPUT_COST_PER_1M_USD` / `LLM_CACHED_INPUT_COST_PER_1M_CNY` | 每百万缓存命中输入 Token 的美元费率。 |
| `output_cost_per_1m_usd` | `1.10` | `LLM_OUTPUT_COST_PER_1M_USD` / `LLM_OUTPUT_COST_PER_1M_CNY` | 每百万输出 Token 的美元费率。 |
| `thinking` | `""` | `LLM_THINKING` | 网关 thinking 配置，`solve --thinking` 可以显式覆盖。 |
| `api_keys` | `()` | `LLM_API_KEY`、`LLM_API_KEYS` | 有序去重的密钥池，包含单密钥入口。 |

### `SandboxConfig`

`HarnessConfig.from_env()` 内部构造 `SandboxConfig` 并为下表列明的字段加载环境变量。

| 字段 | 默认值 | 对应环境变量 | 工程含义 |
| --- | --- | --- | --- |
| `backend` | `"local"` | `SANDBOX_BACKEND` | 运行时类别 `local` 或 `docker`，`solve` 会用解析后的 `--backend` 覆盖。 |
| `docker_image` | `"python:3.11-slim"` | `SANDBOX_DOCKER_IMAGE` | 通用沙箱镜像配置，`solve` 的 Docker 分支单独要求 `--image`。 |
| `memory_limit` | `"2g"` | `SANDBOX_MEMORY_LIMIT` | Docker 内存上限。 |
| `cpu_cores` | `2.0` | `SANDBOX_CPU_CORES` | Docker CPU 配额。 |
| `pids_limit` | `256` | `SANDBOX_PIDS_LIMIT` | Docker 进程数上限。 |
| `network_disabled` | `True` | — | Docker 运行时默认关闭容器网络。 |
| `cmd_timeout_seconds` | `60` | `SANDBOX_CMD_TIMEOUT` | 运行时命令超时秒数。 |
| `max_output_chars` | `8000` | — | 命令输出截断的基准字符预算，也传给 `solve` 的 MCP 工具管理器。 |
| `pipefail` | `True` | — | 控制 shell 管道失败传播，在 `solve` 中可用 `--no-pipefail` 关闭。 |

### `ContextConfig`

| 字段 | 默认值 | 对应环境变量 | 工程含义 |
| --- | --- | --- | --- |
| `keep_recent_observations` | `0` | `HARNESS_KEEP_RECENT_OBSERVATIONS` | 正值启用旧观察遮蔽策略，并保留最近若干工具观察的全文。`0` 跳过遮蔽。 |
| `mask_threshold_chars` | `3000` | `HARNESS_MASK_THRESHOLD_CHARS` | 旧工具观察超过该字符数时才有资格被遮蔽。 |
| `compaction_trigger_tokens` | `65_000` | — | 自动压缩的估算请求规模阈值，`solve --compaction-tokens` 可覆盖。 |
| `repo_map_max_tokens` | `1500` | — | `solve` 中静态和按需仓库图的 Token 预算。 |
| `auto_compact` | `False` | — | 自动压缩开关，由 `solve --with-compaction` 启用。 |

### `HarnessConfig`

| 字段 | 默认值 | 对应环境变量 | 工程含义 |
| --- | --- | --- | --- |
| `llm` | `LLMConfig()`（`default_factory`） | 委托 `LLMConfig.from_env()` | 模型网关、密钥和计费配置。 |
| `sandbox` | `SandboxConfig()`（`default_factory`） | 见 `SandboxConfig` 字段表 | 工作区运行时资源配置。 |
| `context` | `ContextConfig()`（`default_factory`） | 见 `ContextConfig` 字段表 | 消息管理与仓库图预算。 |
| `max_steps` | `40` | `HARNESS_MAX_STEPS` | 单次 Agent 运行的步数预算。 |
| `max_cost_usd` | `0.50` | `HARNESS_MAX_COST_USD` | 单次 Agent 运行的美元费用预算。 |
| `max_consecutive_duplicates` | `3` | — | 连续重复工具调用的检测阈值。 |
| `recover_tool_loops` | `False` | — | 是否启用工具循环恢复，`solve` 由 `--with-loop-recovery` 控制。 |
| `trajectories_dir` | `Path("trajectories")`（`default_factory`） | `HARNESS_TRAJECTORIES_DIR` | `solve` 的 JSONL 轨迹输出目录。 |

### 密钥池、脱敏与双币种费率

- **保序归一化。** `parse_api_keys(raw)` 按逗号、分号或换行拆分，`_unique_api_keys()` 对每项 `strip()`，丢掉空项，用 `dict.fromkeys()` 保留首次出现顺序。`LLMConfig.from_env()` 把 `LLM_API_KEY` 放到列表前，再合并 `LLM_API_KEYS`。`resolved_api_keys()` 对 `(self.api_key, *self.api_keys)` 再做一次归一化，因此直接构造配置与环境加载都能使用同一套密钥池接口。
- **先匹配长密钥。** `redact_api_keys(message, keys)` 在密钥池为空时直接返回原文。否则对密钥按长度降序排序，用 `re.escape()` 转义每一项，再用 `|` 拼接并把命中内容替换为 `[redacted]`。正则分支在同一起点按顺序尝试。若短密钥是长密钥的前缀，短项放在前面会先消费前缀，留下长密钥尾部。排序让长项优先匹配，转义让密钥中的标点按字面匹配。这套逻辑用于调用方显式传入的字符串和密钥。
- **美元优先。** `usd_to_cny_rate()` 读取 `LLM_USD_TO_CNY`，默认 `7.2`。`LLMConfig.from_env()` 先解析汇率，内部 `_rate(usd_var, cny_var, default)` 依次尝试非空的 USD 环境变量、非空的 CNY 环境变量、字段默认值。CNY 数值除以汇率后才存入 `*_usd`。环境数字直接交给 `float()` 或 `int()`，格式错误会在加载时抛出异常。

**覆盖发生在解析之后。** `LLM_API_KEY` 整项参与去重，只有复数变量会拆分。普通字符串变量显式设为空串会遮住默认值，费率则跳过空串，字符串 `"0"` 仍有效。汇率即使只用美元也会先转浮点数，格式错抛 `ValueError`，零汇率在实际执行人民币换算时抛 `ZeroDivisionError`。例如环境中的步数无法转为整数时，显式给出合法 `--max-steps` 也来不及覆盖。`solve` 不捕获这两类加载错误，`_run_ci` 只捕获 `ValueError` 和 `OSError`。

另有 `LLM_RPM_LIMIT` 由 [OpenAICompatibleClient](../../src/harness/llm/client.py) 构造时独立读取，未传 `rpm_limit` 时才生效。它不经过桌面 `_merge_settings()`，也不属于 `LLMConfig` 字段。

### 为什么默认保留完整前缀

`ContextManager.build_messages()` 在 `keep_recent_observations <= 0` 时返回完整消息副本。持续追加消息能维持既有前缀，避免滑动遮蔽在后续轮次改写早先的工具输出，从而为支持前缀缓存的网关保留更多复用机会。`auto_compact=True` 时也跳过滑动遮蔽。`compaction_trigger_tokens=65_000` 是启用自动压缩后才参与判断的安全阀，估算范围包含历史消息和工具声明，并受保留轮次、旧历史大小和增长节流条件约束。第 04 讲将沿 `build_messages()` 和 `should_compact()` 展开。[上下文管理源码](../../src/harness/context/manager.py)

## 4. CLI 命令树

`build_parser()` 定义解析契约，`main(argv)` 完成解析后按命令分发。`argparse` 负责必填参数、类型和枚举选项，处理函数在启动服务或运行 Agent 前检查跨参数条件。下表中的默认值是对应子命令的解析默认值。[入口源码](../../src/harness/__main__.py)

| 顶层命令 | 子命令 | 处理函数与行为 |
| --- | --- | --- |
| `repomap` | — | `_run_repomap` 读取 `--repo`（默认 `.`），支持 `--query`（默认空字符串）、可重复的 `--focus`、`--max-tokens`（默认 `1500`）及 `--ast-only`。默认走排名路径，捕获 `RuntimeError` 时回退 AST。 |
| `solve` | — | `_run_solve` 运行本地或 Docker Agent，必填 `--task`，使用 `--best-of` 控制尝试次数，可用 `--output-patch` 导出补丁。 |
| `mcp` | `serve`、`list`、`config-example` | `_run_mcp` 通过 `serve --repo` 提供 Stdio 工具，`--allow-write` 可暴露 `edit_file`。`list --mcp-config` 挂载并列出工具，可加 `--strict`、`--json`。`config-example` 默认 `--repo .`，也支持 `--allow-write`，`--format` 选 `json`（默认）或 `codex-toml`。 |
| `pool` | `status`、`gc` | `_run_pool_status` 检查 Docker 连通性和托管容器，`_run_pool_gc` 根据 `--max-age`（默认 `1800` 秒）回收候选，支持 `--dry-run`。两者都支持 `--json`。 |
| `dashboard` | `serve`、`export` | `_run_dashboard` 默认从 `runs` 取数据。`serve` 默认 `127.0.0.1:8765`，可加 `--open` 和 `--allow-remote`。`export` 必须提供 `--out`，可用 `--runs` 筛选，`--include-trajectories` 默认为 `diffs`，`--max-trajectories` 默认为 `30`，支持 `--json`。 |
| `desktop` | `serve` | `_run_desktop` 启动回环上的桌面后端，默认 `--port 0`。可加 `--settings-file`、`--no-workspace-dotenv`、`--restricted` 和 `--print-ready-json`。 |
| `ci` | `heal`、`serve` | `_run_ci` 分发到 `_run_ci_heal` 单次修复或 `_run_ci_serve` 接收 Webhook。`heal` 支持 `--json`，两者用 `--create-pr` 显式启用 Draft PR 发布。 |

参数错误通常由 `parser.error()` 写入 `stderr`，并抛出 `SystemExit(2)`。已捕获的 MCP 配置、CI 或服务启动错误可由处理函数直接写 `stderr` 并返回 `2`。`pool` 的探测或清理错误、`ci heal` 的失败终态通常返回 `1`。机器输出由各子命令声明，`--json` 支持 `mcp list`、`pool status`、`pool gc`、`dashboard export` 和 `ci heal`，结构化报告写入 `stdout`。`mcp list` 的连接错误可在 JSON 的 `errors` 中返回，严格模式连接失败时退出码仍为 `2`。`desktop serve --print-ready-json` 是独立的就绪通知。`solve` 输出文本并在装配链正常结束时返回 `0`，即使选中的 `best_result.status` 并非 `finished`。未捕获的异常继续上抛，`main()` 没有统一的异常转换层。

## 5. `coding-harness solve` 总装配过程

```mermaid
flowchart TB
    start(["main 分发到 _run_solve"])
    validate{"后端参数、预算和 MCP 配置有效？"}
    env["HarnessConfig.from_env()"]
    hasKey{"合并后的密钥池有首项？"}
    override["应用 CLI 覆盖并计算 explorer_mode"]
    more{"还有尝试？"}
    temp["replace() 构造尝试配置：首轮 0.0，后续 max(cfg.llm.temperature, 0.4)"]
    runtime["进入 _make_runtime(args, attempt_cfg)"]
    localMany{"本地运行且 Best-of-K 大于 1？"}
    checkpoint["rt.checkpoint(label, as_patch_base=True)"]
    events["EventStream 订阅 JsonlTrajectoryLogger"]
    tools["build_default_tool_registry 装配 ACI 及可选工具"]
    client["OpenAICompatibleClient(attempt_cfg.llm)"]
    repomap["可选 RepoMapper：优先排名，RuntimeError 时使用 AST"]
    mcp["进入 MCPToolManager 或 nullcontext()"]
    controller["构造 AgentController 并调用 run"]
    clean["退出 MCP 上下文，source_candidate 清洗并记录结果"]
    unwind["finally：存在检查点则 rt.rollback，再退出运行时"]
    select["_select_best_attempt：finished、共识频次、补丁长度、尝试序号"]
    replay{"本地多轮且最佳补丁非空白？"}
    apply["重新进入本地运行时，rt.apply_patch(best_patch)"]
    output["如有 --output-patch 则创建父目录并按字节导出"]
    done(["打印状态、摘要及非空补丁，返回 0"])
    invalid(["stderr 和退出码 2"])
    failure["异常路径同样执行适用的上下文清理与回滚"]
    abort(["配置了 MCP 时的 MCPTransportError 写 stderr 并返回 2，其他未捕获异常上抛"])

    start --> validate
    validate -->|"是"| env --> hasKey
    validate -->|"否"| invalid
    hasKey -->|"否"| invalid
    hasKey -->|"是"| override --> more
    more -->|"有"| temp --> runtime --> localMany
    localMany -->|"是"| checkpoint --> events
    localMany -->|"否"| events
    events --> tools --> client --> repomap --> mcp --> controller --> clean --> unwind --> more
    mcp -.->|"异常"| failure
    controller -.->|"异常"| failure
    failure --> abort
    more -->|"无"| select --> replay
    replay -->|"是"| apply --> output
    replay -->|"否"| output
    output --> done
```

### 校验与配置覆盖

1. `argparse` 先要求 `--task`，并把 `--backend` 限定为 `local` 或 `docker`，默认 `local`。`_run_solve()` 检查本地有 `--repo`、Docker 有 `--image`、`--best-of >= 1`，以及显式给出的 `--max-steps >= 1`、`--max-cost > 0`。实现对 `--max-cost` 的拒绝条件是 `<= 0`，缺少 `ci heal` 那样的有限数检查。随后调用 `load_mcp_config()` 处理指定的 `--mcp-config`，配置读取或解析失败会在创建运行时之前结束。
2. `HarnessConfig.from_env()` 统一加载进程环境。由于 `LLMConfig.from_env()` 已把合并池首项写入 `cfg.llm.api_key`，只提供有效的 `LLM_API_KEYS` 也能通过凭据检查。解析后的 `--backend` 和 `--pipefail` 总会覆盖配置，`--pipefail` 默认 `True`，`--no-pipefail` 将其设为 `False`。只有显式给出 `--max-steps`、`--max-cost`、`--thinking` 或 `--compaction-tokens` 时，才分别覆盖 `max_steps`、`max_cost_usd`、`llm.thinking` 和 `context.compaction_trigger_tokens`。`--thinking` 的可选值是空字符串、`disabled`、`enabled`。
3. `--with-loop-recovery` 与 `--with-compaction` 分别设置 `recover_tool_loops` 和 `context.auto_compact`。单独给 `--compaction-tokens` 只改阈值。显式 `--explorer-mode preflight` 或 `--explorer-mode tool` 优先，只有 `--with-explorer` 时用 `tool`，两者都未给时传 `None`。[解析与装配源码](../../src/harness/__main__.py)

### 每次尝试的生命周期

1. `--best-of` 默认 `1`，`--instance-id` 默认 `local`。每轮用 `replace()` 创建 `attempt_llm_cfg` 与 `attempt_cfg`。首轮温度固定为 `0.0`，后续取 `max(cfg.llm.temperature, 0.4)`。多轮 `attempt_id` 为 `{instance_id}-attempt-{attempt}`，给每轮独立的轨迹文件。单轮直接沿用 `instance_id`。步数和费用预算随配置传给每个控制器，CLI 没有额外的 K 轮合计预算。
2. `_make_runtime()` 把本地 `--repo` 交给 `LocalWorkspaceRuntime`。Docker 分支把显式 `--image` 与 `--workdir`、`--platform`、`--base-commit` 交给 `DockerSandboxRuntime`，有 `--repo` 时也传入宿主挂载路径。`--workdir` 的默认字面量为 `/testbed`，是容器内目录。`--platform` 和 `--base-commit` 默认为 `None`。只有运行时是 `LocalWorkspaceRuntime` 且 `--best-of > 1` 时，才先建立 `cli-best-of-{attempt}` 检查点，`as_patch_base=True` 让补丁以本轮入口的工作树快照为基线。`finally` 恢复该检查点，下一轮从用户原有工作树与暂存区状态开始。Docker 分支每轮进入新的运行时上下文，无此本地检查点分支。
3. `EventStream()` 订阅 `JsonlTrajectoryLogger`，轨迹路径为 `trajectories_dir / f"{attempt_id}.jsonl"`。`build_default_tool_registry()` 使用当前运行时，`--with-verification` 启用验证工具，`--with-repomap-tool` 将任务交给按需仓库图工具作为查询。随后创建 `OpenAICompatibleClient`。`--with-repomap` 另行生成静态仓库图，优先调用 `build_ranked_map()`，遇到 `RuntimeError` 则调用 `build_map()`。两个 RepoMap 开关分别作用于工具注册和初始提示。
4. 有 MCP 配置时，`MCPToolManager` 接入同一个工具注册表，接收 `--mcp-strict`、`max_output_chars` 和 `resolved_api_keys()`。无配置时使用 `nullcontext()`。`AgentController` 在上下文内部创建，`run(task_prompt=args.task, instance_id=attempt_id, repo_map=repo_map)` 返回 `AgentRunResult`。上下文退出后调用 `source_candidate(result.patch)`，当补丁同时包含源码与非源码变更时保留源码内容。只有单类变更或解析失败时函数保留原补丁。CLI 使用清洗后的补丁，丢弃返回的被移除路径列表，再记录 `(attempt, result, cleaned_patch)`。[入口源码](../../src/harness/__main__.py) · [本地运行时](../../src/harness/runtime/local.py) · [补丁清洗](../../src/harness/eval/selector.py)

### 选取、回放与导出

`_select_best_attempt()` 先过滤 `patch.strip()` 为空的候选。如果过滤后为空，返回第一轮元组。否则对**清洗后的完整补丁字符串**计数，再求下列元组的字典序最小值。

```python
(
    item[1].status != "finished",
    -counts[item[2]],
    len(item[2]),
    item[0],
)
```

`finished` 候选优先，其次是相同补丁字符串出现的频次，接着是更短的补丁字符串，仍相同则选更早的一轮。`len()` 衡量的是字符数。此排序使用完成状态和补丁共识，测试正确性取决于控制器与验证工具实际执行的检查。

本地多轮且 `best_patch.strip()` 非空时，再进入一次本地运行时并 `rt.apply_patch(best_patch)`，把赢家的清洗补丁叠加到已经恢复的原工作树。单轮本地运行直接留下该轮工作树的修改，导出的仍是清洗补丁。指定 `--output-patch` 时先创建父目录，再用 `write_bytes(best_patch.encode("utf-8", "surrogateescape"))` 写入，即使补丁为空也会写文件。最后打印选中轮次的状态、步数、费用、补丁字符数和摘要，非空时追加补丁内容。[选择与输出源码](../../src/harness/__main__.py)

### 其他装配入口

| 入口 | 装配与参数边界 |
| --- | --- |
| `_run_ci_heal` | 校验仓库标识、运行编号和预算。需要抓取 CI 日志或创建 Draft PR 时要求 `GITHUB_TOKEN`。默认 `--max-steps 30`、`--max-cost 0.50`、`--explorer-mode preflight`。构造 `HealRequest(dry_run=not args.create_pr, ...)`，以 `max_containers=1`、`max_per_repo=1` 创建 `SandboxPool`。`asyncio.run()` 内部等待 `healer.heal(request)`，并在 `finally` 中 `await pool.close_all()`。成功或去重状态为 `fixed_dry_run`、`fixed_pr_created`、`skipped_duplicate`，其余报告状态返回 `1`。 |
| `_run_ci_serve` | 要求 `GITHUB_WEBHOOK_SECRET` 与非空白名单，优先 `--allowed-repos`，省略时读取 `CI_ALLOWED_REPOS`。默认监听 `127.0.0.1:8780`，`--workers 2`、`--max-per-repo 1`、`--max-queue-size 32`。`WebhookConfig` 默认 dry-run，`--create-pr` 切换发布模式并要求 `GITHUB_TOKEN`。两个 CI 子命令的 `--image` 和 `--regression-cmd` 分别默认 `python:3.12-slim`、`pytest -q`。服务用 worker 数设定池容器上限，并传递可选内存配额和 `--tunnel-recover` 启用的监视器。`serve_webhook()` 负责关停，工作协程最终异步关闭池。dry-run 控制 PR 发布，复现和回归仍可执行。 |
| `_run_desktop` | `--host` 只接受 `127.0.0.1`、`localhost`、`::1`，默认 `127.0.0.1`。`--port` 默认 `0`，由操作系统分配端口。`--token-env` 默认 `HARNESS_DESKTOP_TOKEN`，CLI 从所指定的环境变量读取认证值传给服务端。`--no-workspace-dotenv` 传入 `load_workspace_dotenv=False`。`--restricted` 独立设置 `restricted=True`，服务层限制工作区代码执行和写入，并在此模式下跳过工作区 dotenv 加载。 |
| `_run_pool_status` | 用 `TunnelHealthMonitor(failure_threshold=1, recover_cmd=[])` 做单次探测，避免触发隧道恢复。可达时通过 `ZombieReaper.list_managed_containers()` 获取容器，再筛选 `coding-harness.managed=true` 标签并汇总。不可达或查询报错时返回 `1`。 |
| `_run_pool_gc` | `main()` 先校验 `--max-age` 为非负数，再将 `max_age_seconds=args.max_age`、`dry_run=args.dry_run` 交给 `ZombieReaper.reap()`。`--dry-run` 预览匹配对象，默认执行清理。退出码由报告是否含 `errors` 决定。 |

[CLI 入口](../../src/harness/__main__.py) · [Webhook 生命周期](../../src/harness/ci/webhook.py) · [桌面服务](../../src/harness/desktop/service.py)

### 桌面端与 CI 的配置优先级

**桌面服务**默认 `--repo .`、`--runs-dir runs`、`--settings-file` 未指定。构造时以 `ChainMap(os.environ)` 保留进程环境引用，允许时把工作区 dotenv 的解析结果追加为第二张表。同名变量先取进程值，空串也会遮住第二张表。`--restricted` 和 `--no-workspace-dotenv` 都能跳过第二张表。认证值由 CLI 单独读取，`--token-env` 的变量名不能为空或含 `=`、NUL。

| 层次 | `_merge_settings()` 与任务入口的实际行为 |
| --- | --- |
| 默认与环境 | 每次从 `HarnessConfig()` 开始。`_env_fields()` 仅转换 `_SETTING_FIELDS` 中存在于数据类的字段。`context` 和 `harness` 共用 `HARNESS_`，超时特例为 `SANDBOX_CMD_TIMEOUT`。桌面额外识别 `HARNESS_AUTO_COMPACT`、`HARNESS_COMPACTION_TRIGGER_TOKENS`、`HARNESS_REPO_MAP_MAX_TOKENS`、`HARNESS_MAX_CONSECUTIVE_DUPLICATES`、`HARNESS_RECOVER_TOOL_LOOPS`、`SANDBOX_PIPEFAIL`、`SANDBOX_MAX_OUTPUT_CHARS`。布尔值转小写后限 `true/false/1/0`。 |
| 已保存设置 | 先转换环境，再按字段覆盖，畸形环境数字可能先抛错。`api_key` 与 `api_keys` 独立覆盖，最终用 `resolved_api_keys()` 合并。`HARNESS_TRAJECTORIES_DIR` 单独赋值，`docker_context` 优先取保存值，再取 `DOCKER_CONTEXT`，独立于 `SandboxConfig` 返回。 |
| 三项费率 | 各自依次选保存的人民币价 ÷ 有效汇率、环境美元价、环境人民币价 ÷ 环境汇率、默认美元价。两种汇率均须有限且为正。只保存汇率时，环境人民币价仍按环境汇率换算。币种优先级跨环境层生效，例如工作区美元价可优先于进程人民币价。 |
| `start_solve()` | 重新合并后可覆盖模型、thinking、预算、压缩与循环恢复开关，强制本地后端。步数为 `1…100` 的整数，费用有限且为正。未注入模型工厂时检查合并后的密钥池。 |

- **`ci heal`** 在创建池前加载并检查模型配置，再把配置注入 `CIHealer`。运行 Agent 时 `replace()` 用请求预算覆盖环境预算，即使未传参数也采用 `30` 步和 `0.50` 美元。费用必须有限且为正，`--explorer-mode none` 转为 `None`。默认 `--out-dir` 为 `None`，`--base-branch` 为 `main`。提供本地仓库时可以省略 `--repo`，此时用 `local/demo`。
- **`ci serve`** 启动时不做同样的模型密钥预检，未注入配置的 `CIHealer` 在处理请求时调用 `HarnessConfig.from_env()`。默认输出目录为 `runs/week6/webhook`。白名单按逗号拆分、去空白、去重，显式空串会直接导致空集合错误。指定内存预算时，`parse_memory_mb()` 的结果必须大于零。

**CI 共用的下游覆盖。** `WebhookConfig` 按 `owner/name` 逐项检查白名单，拒绝单独的 `.`、`..` 路径段，还检查端口 `0…65535`、队列容量与并发 worker 数为正。Webhook 构造的 `HealRequest` 默认同样是 30 步、0.50 美元、`preflight`。两种入口租用沙箱时都复制 `cfg.sandbox`，强制 `backend="docker"`、`network_disabled=True` 和请求指定的镜像。`--local-repo` 提供源码，执行仍走 Docker。`CIHealer.heal()` 内部捕获的 `Exception` 会进入 `error` 报告。由此，同样是环境数字格式错误，`ci heal` 在入口预加载时可返回 `2`，`ci serve` 则可能启动成功，直到处理请求时才报告错误。

`ci heal` 只要缺日志文件，或同时缺本地仓库与提交 SHA，就需要远端运行信息。此时 `--run-id` 必须能由纯 ASCII 十进制数字转为正整数，默认 `local` 不可用。只需补 SHA 时也会构造 GitHub 客户端，但 CLI 仅在抓日志或发布 PR 时强制检查 GitHub 凭据。无需查询时允许自定义本地编号。[CI 参数测试](../../tests/test_cli.py) · [修复流程](../../src/harness/ci/healer.py)

### 退出码的边界

`dashboard serve` 与 `desktop serve` 接受端口 `0…65535`，`dashboard export` 接受 `--max-trajectories 0`，拒绝负数，轨迹模式可选 `none/diffs/top/all`。这些范围错误走 `parser.error()`。两类服务捕获的 `OSError`、`ValueError` 返回 `2`。`mcp list` 和 `solve` 加载 MCP 配置时另捕获 `TypeError`、`MCPProtocolError`、`MCPTransportError`。挂载阶段 `list` 捕获传输异常后清空工具列表并返回 `2`，非严格模式若只记录 `manager.errors` 则仍可返回 `0`。`mcp serve` 对 `OSError` 和 `ValueError` 也返回 `2`。`solve` 仅在已提供配置时把尝试体内的传输异常转为 `2`。本地检查点创建在 `try` 之前，回滚仅覆盖成功创建检查点后进入的尝试体。

**同为退出码 `2`，在 Python 调用方观察到的控制流不同。** `main(argv=None)` 的顶层命令和各级子命令均为必选，解析失败或 `parser.error()` 直接抛 `SystemExit(2)`。`solve` 缺少密钥时向 `stderr` 打印只提到单密钥变量的提示并返回整数 `2`。帮助路径抛 `SystemExit(0)`。`main()` 末尾的 `return 1` 是未匹配分发的兜底，正常缺命令走解析错误。

## 6. 与项目实验/演进的关联

[CLI 装配测试](../../tests/test_cli.py) 把装配与执行分开验证。`test_cli_solve_wires_all_harness_flags_for_docker_backend` 检查传给构造器的参数，`test_cli_ci_heal_status_exit_code` 检查报告状态到退出码的映射，`test_cli_desktop_serve_workspace_dotenv` 只验证开关传递。要确认服务是否真正跳过工作区配置，还要看[服务测试](../../tests/test_desktop_server.py) 的 `test_workspace_dotenv_can_be_disabled`。

## 7. 关键设计取舍与常见坑

- **只复制每轮需要改写的配置。** 两次 `replace()` 让每轮持有新的 `LLMConfig` 和外层 `HarnessConfig`，避免调温改写基准配置。它们是浅复制，`sandbox` 和 `context` 仍共享引用。各轮隔离依赖于装配代码遵守这一边界，以及每轮单独创建运行时、事件流、工具注册表和模型客户端。
- **用检查点定义补丁的基线。** 本地多轮对工作树快照求差异，可以把用户已有改动留在基线里。清洗补丁后再回放赢家，避免最后一轮的工作树状态代替真正的选择结果。已有暂存、未暂存及未跟踪内容的保留行为可从本地 Best-of-K 测试的前后断言核对。
- **用 `surrogateescape` 保留原始字节。** Git 补丁可能含有以 `surrogateescape` 解码保留的非 UTF-8 字节。导出时对称编码可恢复这些字节，避免严格 UTF-8 编码抛出 `UnicodeEncodeError`。`LocalWorkspaceRuntime.apply_patch()` 也使用同样的编码策略。
- **用 `nullcontext()` 统一可选 MCP 生命周期。** 有配置时进入管理器，无配置时进入空上下文，同一段控制器代码覆盖两条路径。测试还验证控制器抛异常和严格连接失败时，已启动的 MCP 子进程会退出。
- **让 CLI 管装配，让控制器管 ReAct。** `_run_solve()` 管参数、资源作用域、外层多轮策略和交付文件。模型调用、工具循环和步数停止条件由 `AgentController.run()` 执行。阅读时可以从测试中替换构造器的方式看出，调用方可在接口边界注入测试替身。
- **逐个入口核对配置优先级。** 例如 `SANDBOX_BACKEND=docker` 只改变环境加载结果，`solve` 仍会用 `--backend` 的解析结果覆盖，省略时为 `local`。`SANDBOX_DOCKER_IMAGE` 同样无法满足 Docker `solve` 对 `--image` 的显式要求。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`config.py`](../../src/harness/config.py) 中的 `_unique_api_keys()`、`parse_api_keys()`、`redact_api_keys()`、`LLMConfig.from_env()` → `HarnessConfig.from_env()` | 哪些字段来自进程环境，哪些用类型默认值，密钥和费率如何归一化？ |
| 2 | [`__main__.py`](../../src/harness/__main__.py) 中的 `build_parser()` → `main()` → `_run_solve()` → `_make_runtime()` → `_select_best_attempt()` | 哪些错误发生在资源创建前，哪一层负责回滚，什么时候回放最终补丁？ |
| 3 | [`tests/test_cli.py`](../../tests/test_cli.py) 中的 `test_cli_solve_requires_repo_or_image_per_backend` → `test_cli_solve_wires_all_harness_flags_for_docker_backend` → `test_cli_solve_best_of_k_rolls_back_between_attempts_and_picks_consensus` → `test_local_best_of_preserves_user_changes_and_exports_new_source` → `test_cli_solve_mounts_and_closes_external_mcp_tools` | 参数、候选择优、工作树保留和异常清理分别有哪些可观察断言？ |

从仓库根目录使用已安装本项目的 `.venv`。以下命令清空继承环境，禁用字节码，只解析帮助或在内存中验证配置与错误码。

```bash
env -i .venv/bin/python -IB -m harness solve --help
env -i .venv/bin/python -IB -c '
from collections import ChainMap
from contextlib import redirect_stderr
from harness.desktop.service import _merge_settings
from io import StringIO
from unittest.mock import patch
from harness.__main__ import main, build_parser
from harness.config import HarnessConfig
with patch.dict("os.environ", SANDBOX_BACKEND="docker", LLM_INPUT_COST_PER_1M_CNY="14.4"):
    cfg = HarnessConfig.from_env()
    assert cfg.sandbox.backend == "docker" and cfg.llm.input_cost_per_1m_usd == 2
    assert build_parser().parse_args(["solve", "--task", "demo"]).backend == "local"
env = ChainMap({"HARNESS_AUTO_COMPACT": "1", "LLM_USD_TO_CNY": "8"},
               {"HARNESS_AUTO_COMPACT": "0", "LLM_INPUT_COST_PER_1M_CNY": "16"})
cfg, rate, _ = _merge_settings(env, {"llm": {"usd_to_cny": 10}})
assert cfg.context.auto_compact and rate == 10 and cfg.llm.input_cost_per_1m_usd == 2
with redirect_stderr(StringIO()):
    assert main(["solve", "--repo", ".", "--task", "demo"]) == 2
    assert main(["ci", "serve"]) == 2
for backend in ("local", "docker"):
    with redirect_stderr(StringIO()):
        try:
            main(["solve", "--backend", backend, "--task", "demo"])
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError(backend)
'
```

第二条用两张内存字典验证桌面端的同名变量和汇率优先级，再区分缺少模型密钥或 Webhook 密钥时的返回值 `2` 与缺少后端参数时的 `SystemExit(2)`。所有分支都在创建运行时或启动服务前停止。

### 思考题

1. 若进程只设置了 `LLM_API_KEYS`，列表首项两端有空白且后面重复一次，`solve` 能否通过密钥检查？同时存在有效的两种币种费率时，最终怎样选？

   <details>
   <summary>参考思路</summary>

   `parse_api_keys()` 去空白、去重并保序。`LLMConfig.from_env()` 把合并池的首项写到 `api_key`，池非空即可通过检查。`_rate()` 对同一费率优先读取 USD，只有 USD 项为空或缺失时才尝试 CNY，并用 `LLM_USD_TO_CNY` 换算。

   </details>

2. 本地 `--best-of 3` 中，前两轮都返回 `max_steps` 和相同的非空清洗补丁，第三轮返回 `finished` 和不同的非空补丁。哪轮胜出，用户先前暂存的改动怎样保留？

   <details>
   <summary>参考思路</summary>

   第三轮胜出。排序先比较 `status != "finished"`，再比较补丁频次。每一轮以用户原有工作树作为补丁基线，并在 `finally` 恢复工作树及暂存区快照。只有选中的补丁在所有尝试结束后回放到工作树。

   </details>

3. 为什么默认的 `keep_recent_observations=0` 可以帮助前缀缓存？只设置 `--compaction-tokens 18000` 会在达到该阈值时重写历史吗？

   <details>
   <summary>参考思路</summary>

   `0` 关闭旧观察遮蔽，持续追加消息可以保留较长的共同前缀。阈值只更新 `compaction_trigger_tokens`。还须通过 `--with-compaction` 打开 `auto_compact`，并满足 `should_compact()` 中的保留轮次、可压缩历史大小及增长节流条件，才会尝试压缩。

   </details>

---

下一讲：[02 · 事件流与可观测性](02-events.md)
