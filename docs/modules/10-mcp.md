# 10 · MCP 双向协议

[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

MCP（Model Context Protocol）模块让 Harness 同时扮演两个角色：**Server** 把本地仓库工具通过 stdio 导出给 Claude Desktop、Cursor、Codex 等外部客户端；**Client** 把外部 MCP 服务的工具桥接进 `solve` 的 `ToolRegistry`，与内建 ACI 工具并列供 Agent 调用。双方共用 JSON-RPC 信封。`mcp serve` 只监听标准输入，出站 Client 才能选择 stdio 或 HTTP。`MCPServerConfig` 描述要连接的服务，导出工具集由 Server 构造参数决定。上游是 [05 执行运行时](05-runtime-and-pool.md)（`LocalWorkspaceRuntime`、`truncate_head_tail`）与 [06 ACI 工具](06-tools-and-verification.md)（`ToolRegistry`、`build_default_tool_registry`），下游是 01 讲的 `solve`/`mcp` 命令装配和 12 讲桌面工作台的工具接入。[mcp 包](../../src/harness/mcp/__init__.py) · [MCP 配置指南](../mcp-guide.md)

读完本讲，应能回答：

- 一帧 MCP 消息长什么样，4 MiB 上限、重复键与非有限数字在哪一层被拒绝？
- 初始化握手交换什么，Server 如何保证一个会话只初始化一次？
- 默认五个只读工具是哪些，`--allow-write` 多暴露什么、仍然不暴露什么？
- Client 怎样管理子进程生命周期，超时或握手失败时如何保证进程组被回收？
- 外部工具如何命名、过滤、脱敏、截断后变成一条 `Observation`？

## 2. 文件地图

| 文件 | 行数约数 | 核心类型/函数 | 职责 |
| --- | ---: | --- | --- |
| [`mcp/protocol.py`](../../src/harness/mcp/protocol.py) | 163 | `parse_json()`、`validate_message()`、`decode_packet()`、`encode_message()`、`extract_tool_result()`、`MCPProtocolError`、`MCPTransportError` | JSON-RPC 信封、帧编解码与共享协议规则。 |
| [`mcp/config.py`](../../src/harness/mcp/config.py) | 175 | `MCPServerConfig`、`parse_mcp_config()`、`load_mcp_config()`、`render_client_config()`、`render_codex_toml_config()` | `mcpServers` 配置校验、环境变量展开、密钥收集与客户端配置生成。 |
| [`mcp/client.py`](../../src/harness/mcp/client.py) | 501 | `_MCPClient`、`StdioMCPClient`、`HttpMCPClient`、`MCPToolDefinition`、`MCPCallResult` | 同步 Client：握手、分页发现、工具调用、子进程与 HTTP 会话生命周期。 |
| [`mcp/adapter.py`](../../src/harness/mcp/adapter.py) | 139 | `MCPToolManager`、`namespace_tool_name()` | 把外部工具按命名空间挂载进 `ToolRegistry`，统一脱敏与截断。 |
| [`mcp/server.py`](../../src/harness/mcp/server.py) | 262 | `HarnessMCPServer` | 只读（可选写）仓库工具 Server，newline-delimited stdio 服务循环。 |
| [`mcp/__init__.py`](../../src/harness/mcp/__init__.py) | 35 | `__all__` 导出 | 包级公共接口。 |
| [`tests/test_mcp.py`](../../tests/test_mcp.py) | 871 | 81 项用例（含参数化） | 协议往返、配置校验、真实 stdio 子进程、回环 HTTP、挂载器行为。 |
| [`.mcp.json.example`](../../.mcp.json.example) | 15 | — | 客户端配置模板：本地 stdio 服务 + 默认禁用的 HTTP 示例。 |

## 3. 核心数据结构与接口契约

### 协议常量

| 常量 | 值 | 含义 |
| --- | --- | --- |
| `JSONRPC_VERSION` | `"2.0"` | 信封版本。 |
| `SUPPORTED_PROTOCOL_VERSIONS` | `("2025-03-26", "2024-11-05")` | 支持的 MCP 协议版本，首项为协商默认。 |
| `DEFAULT_MAX_MESSAGE_BYTES` | `4 * 1024 * 1024` | 单帧字节上限（4 MiB）。 |
| `PARSE_ERROR` / `INVALID_REQUEST` / `METHOD_NOT_FOUND` / `INVALID_PARAMS` / `INTERNAL_ERROR` | `-32700` / `-32600` / `-32601` / `-32602` / `-32603` | JSON-RPC 标准错误码。 |

两类异常分工明确：`MCPProtocolError(message, code=INVALID_REQUEST)` 表示对端违反协议（可映射为错误响应），`MCPTransportError` 表示传输层无法收发完整消息（超时、断管、超限）。[protocol.py](../../src/harness/mcp/protocol.py)

### `MCPServerConfig`

`@dataclass(frozen=True, slots=True)`，`__post_init__` 完成全部校验与归一化。`env`、`url`、`headers` 标记 `repr=False`，调试输出不回显凭据。[config.py](../../src/harness/mcp/config.py)

| 字段 | 默认值 | 校验规则 |
| --- | --- | --- |
| `name` | 必填 | 匹配 `[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}`。 |
| `transport` | `None` | 省略时按 `url` 有无推断为 `http`/`stdio`；只接受这两个值。 |
| `command` | `None` | stdio 必填非空字符串，http 禁止。 |
| `args` | `()` | 字符串数组，禁 NUL。 |
| `env` | `{}` | 名称禁 `\0` 与 `=`，值为字符串；启用时展开 `${VAR}`。 |
| `cwd` | `None` | 非空字符串。 |
| `url` | `None` | http 必填；仅 http/https、有主机、端口不可为 0、无凭据、无 fragment、无空白与控制字符。 |
| `headers` | `{}` | 头名匹配 token 字符集，值拒绝码点低于 32（Tab 除外）、等于 127 或大于 255 的字符。 |
| `timeout_seconds` | `30` | 有限正数，`bool` 被拒绝。 |
| `enabled` | `True` | 严格 `bool`。 |
| `allowed_tools` | `None` | 可选白名单，`None` 表示不过滤。 |
| `denied_tools` | `()` | 黑名单，优先于白名单。 |

`parse_mcp_config()` 要求顶层含 `mcpServers` 对象，逐服务拒绝未知键，顶层其他键不会参与解析；`load_mcp_config()` 最多读 `DEFAULT_MAX_MESSAGE_BYTES + 1` 字节再走 `parse_json()`。`${VAR}` 展开**只发生在启用服务的 `env` 与 `headers`**，`command`/`args`/`cwd` 中的引用按字面保留；缺失变量抛 `ValueError`。展开值、全部 env 值与 header 值进入 `secret_values()`，`Authorization` 类头还会拆出 scheme 后的 token 部分，供挂载器脱敏。

### 工具定义与调用结果

`MCPToolDefinition(name, description, input_schema, annotations={})` 与 `MCPCallResult(text, is_error, raw_content)` 均为 frozen dataclass。`extract_tool_result()` 把 `content` 列表中的 `text` 项以换行拼接，非文本项替换为 `[Non-text MCP content: <type>]` 占位；空内容且 `isError=True` 时给出兜底文本。[client.py](../../src/harness/mcp/client.py) · [protocol.py](../../src/harness/mcp/protocol.py)

四个消息构造器是双方共用的信封工厂：

| 构造器 | 产出 |
| --- | --- |
| `make_request(method, request_id, params=None)` | 带 `id` 的请求，`params` 省略时不写该键。 |
| `make_notification(method, params=None)` | 无 `id` 的通知。 |
| `make_result(request_id, result)` | 成功响应。 |
| `make_error(request_id, code, message)` | 错误响应，`request_id` 可为 `None`。 |

## 4. 核心流程精讲

一次 stdio 会话的完整生命周期（Client 视角）：

```mermaid
sequenceDiagram
    participant C as StdioMCPClient
    participant S as "子进程 HarnessMCPServer"
    C->>S: "Popen 启动，stdin/stdout 管道，stderr 丢弃"
    C->>S: "initialize 请求（protocolVersion=2025-03-26）"
    S-->>C: "result：协商版本 + capabilities.tools + serverInfo"
    C->>S: "notifications/initialized 通知"
    C->>S: "tools/list（可选 cursor 分页）"
    S-->>C: "五个只读工具定义（含 annotations）"
    C->>S: "tools/call name=view_file arguments={path}"
    S-->>C: "content[text] + isError，正文截断 8000 字符"
    C->>S: "close：SIGTERM 进程组，0.25s 宽限后 SIGKILL"
```

`_MCPClient.start()` 在锁内执行 `_open()` → `initialize` → 版本校验 → `notifications/initialized`，任何 `BaseException` 都触发 `close()` 后再上抛，因此握手失败不会留下孤儿子进程。`_request()` 为每个请求递增 `_next_id`，`_reply()` 跳过 `notifications/*` 通知，遇到不匹配的消息直接抛协议错误而不是静默丢弃。

挂载方向的数据流：`MCPToolManager.start()` 按服务名排序遍历启用的配置 → 建立 Client 并握手 → `_discover()` 按原始工具名排序、过滤、命名空间化 → **全部服务发现完成后**才统一 `registry.register()`。任一服务失败时，非 strict 模式记录 `errors[name]` 并跳过该服务，strict 模式抛 `MCPTransportError` 且注册表保持原样（`finally` 中 `_started=False` 触发 `close()`）。[adapter.py](../../src/harness/mcp/adapter.py)

## 5. 关键实现细节逐条剖析

### 帧格式与解析防线

stdio 传输是 newline-delimited JSON：`encode_message()` 用 `separators=(",", ":")` 紧凑编码，保证帧内无换行；`iterencode` 逐块累计字节，超过 `max_bytes` 抛 `MCPTransportError`。解析侧 `parse_json()` 有三道防线：`object_pairs_hook=_unique_object` 拒绝重复键，`parse_float`/`parse_constant` 拒绝 NaN/Infinity，`RecursionError` 归一为 `PARSE_ERROR`。`validate_message()` 再做信封校验：`id` 用 `type(...) in (int, str)` 严格判断（`true`、`1.0` 均拒绝），请求不得携带 `result/error`，`params` 必须是对象，响应必须恰有 `result`/`error` 之一，错误码必须是严格 `int`。`decode_packet()` 支持 JSON-RPC 批量帧，空批量拒绝。[protocol.py](../../src/harness/mcp/protocol.py) · `test_reject_bad_frames` 逐条覆盖这些分支。

### Server 会话状态机与五个工具

`HarnessMCPServer.__init__()` 启动 `LocalWorkspaceRuntime`，从 `build_default_tool_registry()` 中 `select("view_file", "search_code")`，`allow_write is True`（严格判断）时追加 `edit_file`，再注册三个自定义工具：

| 工具 | 参数与默认值 | 实现要点 |
| --- | --- | --- |
| `view_file` / `search_code` | 来自 ACI | 复用 06 讲的工作区边界与输出格式。 |
| `list_files` | `path="."` | `runtime.list_files()`，空结果给占位文本。 |
| `get_repo_map` | `focus_files=None`、`query=""`、`max_tokens=1500` | `max_tokens` 最小为 1，上限钳制到 1500；排名路径抛任何异常回退 AST。 |
| `git_status_diff` | `include_diff=True` | 独立 subprocess 检查 Git 状态与暂存/未暂存 diff。 |
| `edit_file`（仅 `--allow-write`） | 来自 ACI | 唯一精确匹配 → 忽略行尾空白的行块匹配 → 相似位置提示；Python 变更落盘前过 AST。 |

`tools/list` 返回的每个工具带 `annotations={"readOnlyHint": ..., "destructiveHint": ...}`，`inputSchema` 追加 `additionalProperties: False`。**即使启用写入也不暴露 `run_command`**——Server 不提供任意命令执行。`_validate_arguments()` 用 `_JSON_TYPES` 做严格类型映射（`bool` 不算 `integer`），校验 `required`、未知键、`minimum` 与数组元素类型。`_call()` 把结果正文 `truncate_head_tail(max_chars=8000)` 后包成单条 text content，`isError = result.status != "ok"`。[server.py](../../src/harness/mcp/server.py)

握手状态机：`initialize` 需非空字符串版本，支持则原样返回，否则建议默认版本，Client 收到不支持的版本则终止握手。Server 接受请求后置 `_awaiting_initialized`，收到 `notifications/initialized` 才置 `_initialized`；重复 `initialize` 拒绝，未初始化调 `tools/*` 拒绝，`ping` 随时可用。`tools/list` 不支持分页，携带 `cursor` 即 `INVALID_PARAMS`。`serve_stdio()` 每次调用重置状态，`readline(max_message_bytes + 2)` 读帧；超限或不完整帧回 `id=null` 的 `INVALID_REQUEST` 并**丢弃字节直到下一个换行**再恢复服务。响应编码超限时降级为 `INTERNAL_ERROR` 错误帧，连错误帧都放不下才静默丢弃。

### 工作区边界与 `git_status_diff` 加固

文件工具的路径约束由 `LocalWorkspaceRuntime` 承担：越界路径与指向工作区外的符号链接都被拒绝，`get_repo_map` 的 `focus_files` 先拒绝 `.` 与含 `..` 分量的路径，再经 `runtime.list_files(path)` 做同一包含性检查（含符号链接目标）。`test_real_stdio_harness_readonly` 断言 `../../etc/passwd` 与外指符号链接 `external.txt` 全部 `isError`，且 `search_code` 不会命中区外内容。

`_git_status_diff()` 不走补丁导出路径（那会快照未跟踪文件并写 Git 对象），而是直接跑只读 Git 命令，并做四层加固：`--no-optional-locks` 与 `core.fsmonitor=false` 避免索引写入与后台监视；环境只继承 `PATH`/`SystemRoot`/`PATHEXT`，叠加 `GIT_CONFIG_NOSYSTEM=1`、`GIT_CONFIG_GLOBAL=os.devnull` 屏蔽全局配置；枚举仓库配置的 `filter.*.clean/process/required` 内容过滤器并逐一禁用，防止检查动作触发仓库自定义代码；diff 加 `--no-ext-diff --no-textconv`。每条命令 20 秒超时。测试断言调用前后 `.git/index` 字节不变。

### Stdio Client 子进程生命周期

`StdioMCPClient._open()` 用白名单 `_STDIO_ENV`（`PATH`、`HOME`、`TMPDIR` 等 17 项）继承环境再叠加 `config.env`——父进程的模型 API key **不会**自动传给子进程。`stderr=subprocess.DEVNULL` 防止服务日志污染 stdout 帧流；POSIX 下 `start_new_session=True` 让子进程自成一个进程组。读写各由一个 daemon 线程承担：读线程按帧上限 `readline`，校验换行结尾后投递到 `maxsize=32` 的有界入站队列；写线程从出站队列取帧写 stdin 并回执。`_exchange()` 以 `time.monotonic() + timeout_seconds` 为整次交换的 deadline，写回执与每个入站帧都受同一 deadline 约束，写入及等待读帧期间捕获的传输或协议异常会先 `close()` 再上抛。编码在这个 try 块之前，收到合法错误信封后由 `_request()` 抛错也在块外。

`close()` 的回收顺序：置停止事件 → 出站队列投 `None` 哨兵 → POSIX 下 `killpg(SIGTERM)`，0.25 秒内轮询进程组是否消失，仍在则 `killpg(SIGKILL)`，轮询发现组已消失则等待主进程并返回，强杀组失败且主进程仍在时才回退 `process.kill()`；Windows 用 `taskkill /PID <pid> /T /F` 杀进程树。最后 join 工作线程（各 0.2 秒）并清空 `_process`。`test_stdio_group_cleanup_reaches_descendants` 验证孙进程同组且一并退出；`test_stdio_write_timeout_kills_unresponsive_process` 验证忽略 SIGTERM 的子进程在写超时后被 SIGKILL 兜底。[client.py](../../src/harness/mcp/client.py)

### HTTP Client 的会话与防线

`HttpMCPClient` 每条 JSON-RPC 消息一次 POST，`Accept: application/json, text/event-stream` 同时接受两种响应：JSON 直接解码，SSE 经 `_events()` 逐字节解析（处理 BOM、CRLF、`data:` 前缀与空行分帧）。任一 POST 返回的 `Mcp-Session-Id` 均可选，若出现必须非空且各字符码为 33–126。后续请求沿用最近一次收到的会话 ID，版本协商后另带 `MCP-Protocol-Version`。仅持有会话 ID 时 `close()` 才尝试发 DELETE 结束会话（超时上限 1 秒）。防线包括：`_RejectRedirects` 拒绝一切重定向（302 变成传输错误，凭据不会被转发到其他 origin）、`ProxyHandler({})` 禁用环境代理、用户 headers 中的受管头（`content-type`/`accept`/`mcp-session-id`/`mcp-protocol-version`）被过滤、已读响应字节累计超限直接报错、`_run_http()` 用工作线程加 deadline 约束 DNS/响应头/慢速滴流的总等待。`test_http_rejects_redirect_without_forwarding_credentials` 断言重定向目标从未被请求。

### 从一次调用区分传输与工具错误

| 检查点 | stdio | HTTP |
| --- | --- | --- |
| 无 ID 的初始化通知 | 等待写线程确认，不等待应答帧 | 仍等待 POST 返回，按预算读完响应体，不解析 RPC 结果 |
| 有 ID 的请求 | 按行读，单帧受字节上限约束 | JSON 核对声明长度与实收长度。SSE 在同一次 POST 里累计字节，找到匹配的事件即返回，无独立 GET 订阅 |
| 超时与关闭 | 读写共享一次交换的截止时间，读写超时触发进程组回收 | deadline 限制调用方等待时间，不能证明远端工具已停止。DELETE 失败也清空本地会话与版本 |

`_request()` 在锁内发出单个请求。`_reply()` 跳过无 ID 的 `notifications/*`，返回首个匹配响应，遇到其他请求或错误 ID 则拒绝。批量解码不提供多请求并发分发。`list_tools()` 每页独立请求，遇到非字符串或重复的 `nextCursor` 报协议错误。工具必须有非空名、对象型 `inputSchema`，描述与 annotations 缺省为 `""` 和 `{}`。

以 `tools/call` 为例，工具名未知、参数不符会得到 `INVALID_PARAMS`。若执行到了注册表但工具返回失败，响应仍有 `result`，由 `isError` 标记失败。两条路径最后都可变成错误观察，排障时要回看原始错误层级。

### 挂载器：命名空间、过滤、脱敏与截断

`namespace_tool_name(server, tool)` 生成 `mcp__<server>__<tool>`，非 `[a-zA-Z0-9_-]` 字符替换为 `_`，总长上限 64。`_discover()` 的过滤对原始名与挂载名两个别名同时生效：白名单（若提供）不命中即跳过，黑名单命中即跳过，**黑名单优先**。归一化碰撞（如 `dot.x` 与 `dot_x`）或跨服务重名抛 `ValueError`，整个服务按发现失败处理。

`_handler()` 把每次调用包成 `Observation`：`call_tool()` 的协议/传输异常不上抛，转为 `status="error"` 的观察文本；正常结果先 `redact_api_keys(text, self._secrets)` 再 `truncate_head_tail(max_chars=self.max_output_chars)`（默认 8000，`solve` 传入 `sandbox.max_output_chars`）。密钥集合合并了调用方传入的 `secrets`（`solve` 传 `resolved_api_keys()`）与每个配置的 `secret_values()`。`redact_api_keys()` 对已知值按长度降序转义后做字面替换，避免短值先吃掉长值前缀。成功文本、`isError` 文本与捕获的异常文本都先替换再截断。发现错误先脱敏再进入 `errors` 和日志。工具参数、描述、schema 与 Client 原始 `raw_content` 不走这条输出链，也无法还原远端已经切断的密钥。`close()` 按 LIFO 弹出 Client 逐个关闭，清理失败只记脱敏后的警告。`test_manager_mount_order_filters_truncation_redaction_and_errors` 断言内建工具保持注册表前缀、外部工具按服务名/工具名排序追加——稳定顺序是 Prompt Caching 前缀复用的前提。[adapter.py](../../src/harness/mcp/adapter.py)

### 客户端配置生成

`render_client_config(repo, allow_write=False, executable="coding-harness")` 输出 `{"mcpServers": {"harness": {"command": ..., "args": ["mcp", "serve", "--repo", <绝对路径>, ...]}}}`；`render_codex_toml_config()` 复用同一条目生成 `[mcp_servers.coding_harness]` TOML 表，JSON 字符串/数组语法在 TOML 中合法，仅 DEL 字符需转义为 `\u007f`。CLI `mcp config-example` 在经 `coding-harness` 入口脚本调用时把 `executable` 替换为该脚本的绝对路径，`--format codex-toml` 切换输出。`mcp list --mcp-config ... --strict --json` 则走 Client 方向：真实启动配置中的服务，输出 `{"tools": [...], "errors": {...}}`，strict 失败退出码 2。[config.py](../../src/harness/mcp/config.py) · [CLI 入口](../../src/harness/__main__.py)

### CLI 装配与退出码

`_run_mcp()` 是三个子命令的唯一装配点，与 01 讲的命令树对应：

| 子命令 | 装配 | 退出码 |
| --- | --- | --- |
| `mcp serve --repo <path>` | `HarnessMCPServer(repo, allow_write=...).serve_stdio()`，阻塞服务到 EOF | 正常结束 `0`；`OSError/ValueError` 写 stderr 返回 `2`。 |
| `mcp list --mcp-config <path>` | `load_mcp_config()` → 空 `ToolRegistry` → `MCPToolManager(strict=...)`，退出上下文后打印工具名或 JSON | 配置读取/解析失败 `2`；strict 连接失败 `2`（`--json` 时 `errors` 仍随 JSON 输出）；其余 `0`。 |
| `mcp config-example --repo <path>` | `render_client_config()` 或 `render_codex_toml_config()`，纯渲染不启动进程 | `0`。 |

`solve --mcp-config` 复用同一 `MCPToolManager`，但注册表已含内建 ACI 工具，且额外传入 `strict=args.mcp_strict`、`max_output_chars=cfg.sandbox.max_output_chars` 与 `secrets=cfg.llm.resolved_api_keys()`；无配置时用 `nullcontext()` 走空上下文，控制器代码不区分两条路径。

## 6. 与项目实验/演进的关联

MCP 模块没有独立的基准分数，其工程结论记录在指南与测试证据中：

- **稳定 schema 顺序服务前缀缓存。** 内建工具保留注册顺序、外部工具按服务名与原始工具名排序后追加，配置与服务返回不变时工具声明顺序稳定。[MCP 配置指南](../mcp-guide.md) · `test_manager_mount_order_filters_truncation_redaction_and_errors` 断言内建工具仍是 `registry.schemas()` 的首项。
- **凭据边界是双向的。** 指南明确：挂载器对工具输出与连接错误中的已知凭据脱敏（配置 env 值、HTTP 头凭据、`solve` 的模型 key），但工具参数可能被传给服务，凭据应经配置注入而非写进参数。`test_config_load_and_render` 断言密钥不出现在 `repr()`，`test_config_errors_hide_credentials` 断言缺失变量的报错不回显其他 env 值。[MCP 配置指南](../mcp-guide.md)
- **默认跳过与 strict 中止是显式取舍。** 指南规定默认跳过连接失败的服务，`mcp list --strict` 与 `solve --mcp-strict` 才以退出码 2 中止；01 讲的测试还验证控制器异常时已启动的 MCP 子进程会退出。[MCP 配置指南](../mcp-guide.md) · [01 讲](01-cli-and-config.md)
- **受限模式拦截 MCP 发现。** 桌面工作台的安全分级把 MCP 发现与 Solve、终端执行并列为受限模式拦截项。[桌面服务实现](../../src/harness/desktop/service.py)
- **测试覆盖即验收口径。** `tests/test_mcp.py` 共 81 项，含真实 stdio 子进程往返、回环 HTTP 服务、进程组回收与畸形帧矩阵，全部在临时目录与回环地址内完成，无外部依赖。

## 7. 关键设计取舍与常见坑

- **协议错误与传输错误分层，挂载器再降一层。** `MCPProtocolError` 带错误码、可回复对端；`MCPTransportError` 意味着连接不可用。到了 `_handler()`，两者都变成 `status="error"` 的 `Observation`——Agent 循环看到一次失败的工具调用而不是崩溃，可以继续推理或换工具。
- **注册发生在全部发现之后。** 逐服务发现、最后统一注册，配合 `finally` 的失败清理，保证 strict 模式下注册表要么完整要么原样。若边发现边注册，strict 失败会留下半套外部工具。
- **有界队列 + 统一 deadline 防卡死。** 入站队列 `maxsize=32`、读写线程分离，避免子进程只写不读时管道互锁；`_exchange()` 的 deadline 覆盖写回执与全部入站帧，子进程装死只会消耗一次 `timeout_seconds`，随后进程组被强制回收。
- **环境白名单而不是全量继承。** `_STDIO_ENV` 只放行运行必需变量，模型密钥不会意外流入第三方服务；需要给服务的凭据必须显式写进 `config.env`，并自动纳入脱敏集合。
- **`--allow-write` 只加 `edit_file`，永远不加 `run_command`。** 写入面被限定为单文件编辑，Python 文件另做 AST 校验，任意命令执行不在 Server 能力内。把 `--repo` 指向可共享工作区仍是使用者责任——只读工具也会向客户端提供仓库内容。
- **禁用服务仍做结构校验，但不展开环境变量。** `enabled=False` 的条目照样校验字段合法性（便于发现配置错误），`${VAR}` 引用按字面保留，缺失变量不报错；启用同一配置才会因缺变量失败。`test_disabled_config_preserves_missing_env_reference` 覆盖这一对行为。
- **HTTP 拒绝重定向、禁用代理、过滤受管头。** 三者都是防凭据外泄：重定向可能把 `Authorization` 带到其他 origin，环境代理可能截获流量，用户误配的 `Mcp-Session-Id` 会破坏会话一致性。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`protocol.py`](../../src/harness/mcp/protocol.py) 的 `parse_json()` → `validate_message()` → `encode_message()` | 每道防线各拒绝哪类输入？错误码如何映射？ |
| 2 | [`server.py`](../../src/harness/mcp/server.py) 的 `__init__()` → `_dispatch()` → `serve_stdio()` | 状态机何时放行 `tools/*`？超限帧如何恢复？ |
| 3 | [`client.py`](../../src/harness/mcp/client.py) 的 `start()` → `StdioMCPClient._open()/_exchange()/close()` | deadline 覆盖哪些等待？进程组回收的兜底顺序？ |
| 4 | [`config.py`](../../src/harness/mcp/config.py) → [`adapter.py`](../../src/harness/mcp/adapter.py) | 密钥从哪里收集、在哪里脱敏？过滤与碰撞如何处理？ |
| 5 | [`tests/test_mcp.py`](../../tests/test_mcp.py) 的 `test_real_stdio_harness_readonly` → `test_manager_mount_order_filters_truncation_redaction_and_errors` | 端到端断言了哪些边界与顺序？ |

从仓库根目录使用已安装项目的 `.venv`。下列命令清空继承环境，仅保留命令搜索路径，使用临时目录、合成配置、本机子进程与回环 HTTP。排除依赖 `repo` 夹具的四项测试，避免在临时仓库初始化 Git、暂存或提交。CLI 只检查帮助入口，不输出工作区路径或执行配置中的命令。

```bash
env -i PATH="$PATH" .venv/bin/python -B -m pytest -p no:cacheprovider -o tmp_path_retention_policy=none -q tests/test_mcp.py -k 'not server_memory_stdio and not real_stdio_harness and not server_bounds_output'
env -i PATH="$PATH" .venv/bin/python -B -m harness mcp list --help
```

本次 77 项通过、4 项未选中，帮助命令返回 0。可重点对照分页、超限恢复、HTTP 重定向拒绝与挂载器脱敏断言。真实仓库工具的端到端测试仅作源码导读。

## 9. 思考题

1. 为什么 `id` 为 `true` 或 `1.0` 的请求会被拒绝，而解析失败时 Server 回复的 `id` 是 `null`？这两条规则各保护什么？

   <details>
   <summary>参考思路</summary>

   `validate_message()` 用 `type(request_id) in (int, str)` 严格判断：Python 中 `bool` 是 `int` 子类、`1.0` 是浮点，该实现把非空 id 限定为字符串或整数，宽松判断会让 `true` 与 `1` 混淆应答。解析失败（`PARSE_ERROR`）时帧内容不可信，无法提取可靠 id，规范规定回 `id=null` 的错误信封；`serve_stdio()` 对超限/不完整帧同样回 `id=null` 并丢弃到下一个换行，保证后续帧不受污染。

   </details>

2. 同一服务返回 `dot.x` 与 `dot_x` 两个工具，挂载时会发生什么？为什么 strict 模式下整个注册表保持为空，而不是只少这两个工具？

   <details>
   <summary>参考思路</summary>

   两者归一化后都是 `mcp__<server>__dot_x`，`_discover()` 检测到重名抛 `ValueError`，按发现失败处理：非 strict 时整个服务被跳过并记入 `errors`，strict 时抛 `MCPTransportError`。注册发生在全部服务发现完成之后，且 `start()` 的 `finally` 在 `_started=False` 时关闭所有 Client，因此 strict 失败时注册表一个工具都不会新增——要么完整挂载，要么原样退出。

   </details>

3. 外部 stdio 服务忽略 SIGTERM，还派生了一个长睡的孙进程。`close()` 如何保证两者都退出？为什么启动时要 `start_new_session=True`？

   <details>
   <summary>参考思路</summary>

   `start_new_session=True` 让子进程成为新进程组组长，孙进程默认继承该组。`close()` 先 `killpg(SIGTERM)` 给整组优雅退出的机会，0.25 秒内轮询 `killpg(pid, 0)`；组仍存活则 `killpg(SIGKILL)` 强制回收整组，轮询发现组已消失则等待主进程并返回，强杀组失败且主进程仍在时才回退 `process.kill()`。只杀 leader 会留下持有管道的孙进程。`test_stdio_group_cleanup_reaches_descendants` 与 `test_stdio_write_timeout_kills_unresponsive_process` 分别验证孙进程同组退出与 SIGTERM 免疫进程的 SIGKILL 兜底。

   </details>

---

上一讲：[09 · 评测与择优](09-eval-and-selector.md) / 下一讲：[11 · CI 自愈](11-ci-healer.md)
