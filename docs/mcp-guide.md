# MCP 配置指南

Harness 可通过 stdio 向桌面客户端提供仓库工具，也可在 `solve` 中通过 stdio 或 Streamable HTTP 挂载外部工具。MCP 支持使用 Python 标准库。

## 作为 MCP Server

安装本项目后，在仓库根目录生成客户端配置。`--repo` 指向要开放的工作区，生成的配置会将它转换为绝对路径。

```bash
.venv/bin/coding-harness mcp config-example --repo .
.venv/bin/coding-harness mcp config-example --repo . --format codex-toml
```

| 客户端 | 粘贴位置 |
| --- | --- |
| Claude Desktop | 将 JSON 合并到 `claude_desktop_config.json` 的 `mcpServers`，完全退出并重新打开客户端。 [配置说明](https://py.sdk.modelcontextprotocol.io/get-started/real-host/) |
| Cursor | 将 JSON 合并到项目 `.cursor/mcp.json` 的 `mcpServers`。 [配置说明](https://cursor.com/guides/coding-agent-mcp) |
| Antigravity IDE | 在 MCP Servers → Manage MCP Servers → View raw config 中，将 JSON 合并到 `mcp_config.json` 的 `mcpServers`。 [配置说明](https://antigravity.google/docs/mcp) |
| Codex CLI | 将生成的 `[mcp_servers.coding_harness]` TOML 表合并到 `~/.codex/config.toml`，再用 `codex mcp list` 检查配置。 [配置说明](https://developers.openai.com/codex/mcp) |

客户端会启动 `coding-harness mcp serve --repo <path>`，通过 stdin/stdout 交换 JSON-RPC 消息。默认开放五个只读工具 `view_file`、`search_code`、`list_files`、`get_repo_map`、`git_status_diff`。只读访问仍会向客户端提供仓库内容，请将 `--repo` 限定在可共享的工作区。

显式添加 `--allow-write` 才会开放 `edit_file`。给 `config-example` 添加同一开关可生成写入版配置。编辑先找唯一的精确片段，再尝试忽略行尾空白的唯一行块匹配，仍未命中时只提示相似位置。歧义匹配会被拒绝，Python 变更落盘前需通过 AST 解析。启用写入时，客户端可直接修改指定工作区，适合在独立工作树中操作。

## 作为 MCP Client

以仓库根目录的 [`.mcp.json.example`](../.mcp.json.example) 为模板，在 `.mcp.json` 的 `mcpServers` 下配置可信的服务。示例的 stdio 命令按仓库根目录解析。跨目录运行时，将 `command` 与 `--repo` 参数改为绝对路径。每个启用的 stdio 服务会作为本机子进程启动，外部工具的权限取决于服务自身。

- `allowed_tools` 是可选白名单，`denied_tools` 是黑名单。两者都接受原始工具名和挂载名 `mcp__<server>__<tool>`，黑名单优先。
- 内建工具保留注册顺序，外部工具按服务名、原始工具名排序后追加。在配置与服务返回的工具定义相同时，工具 schema 顺序稳定，便于复用 Prompt Caching 前缀。
- 在 stdio `env` 或 HTTP `headers` 中使用 `${变量名}` 引用父进程环境。加载时会校验所有服务的配置，仅展开已启用服务的变量，缺少变量时会报错。HTTP 模板默认 `enabled: false`，可直接试跑示例。启用 HTTP 服务时需要填写可信的 HTTPS 端点并由运行环境注入 `MCP_AUTH_TOKEN`。
- 挂载器会对工具输出和连接错误中的已知凭据做脱敏，包括配置的环境变量值、HTTP 头凭据及 `solve` 的模型 API key。工具参数可能被传给服务，凭据应通过配置注入。
- 默认跳过连接或发现失败的服务。`mcp list --strict` 和 `solve --mcp-strict` 在启用的服务连接或发现失败时以退出码 `2` 中止。`mcp list --json` 将挂载结果与连接错误分别放在 `tools` 和 `errors` 字段。

## 端到端命令速查

在 Harness 仓库根目录执行。第一条命令用本地 CLI 启动真实的 stdio 子进程，返回五个带 `mcp__coding_harness__` 前缀的只读工具。一次发现结束后会回收连接。

```bash
.venv/bin/coding-harness mcp list --mcp-config .mcp.json.example --strict --json
.venv/bin/coding-harness mcp list --mcp-config .mcp.json --json
.venv/bin/coding-harness solve --repo "$TARGET_REPO" --task "$PUBLIC_ISSUE" \
  --mcp-config .mcp.json --mcp-strict
```

第二条命令使用你准备好的 `.mcp.json`。`solve` 还需配置模型网关，并为每次尝试挂载工具，在尝试结束或失败时关闭连接。
