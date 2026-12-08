# 独立桌面工作台

Coding Agent Harness 桌面应用使用 Electron 提供图形界面，并自动启动所选工作区的 Python 后端。安装 `.app`、NSIS 安装包或 AppImage 后，工作区仍需有可用的 `coding-harness` CLI。

## 安装与首次启动

需要 Python 3.11 或更高版本。若工作区已安装 Harness，可直接打开应用。若需安装，先在 Harness 源码根目录创建虚拟环境：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

在 Windows PowerShell 中使用 `py -3 -m venv .venv` 和 `.\.venv\Scripts\python.exe -m pip install -e .`。

打包版首次启动时，在目录选择器中选择信任的工作区。应用优先使用 `HARNESS_BIN` 指定的 CLI，其次查找工作区内的 `.venv/bin/coding-harness`（Windows 为 `.venv\Scripts\coding-harness.exe`）和启动环境的 `PATH`，也可沿用已保存的 CLI 路径。CLI 安装在其他位置时，从终端设置 `HARNESS_BIN` 为其绝对路径后启动应用。设置 `HARNESS_REPO` 可预选工作区。界面中可通过 Solve Studio 的「选择目录」和「切换工作区」更换目录，成功后应用会记住工作区。

应用读取所选工作区根目录下的 `.env`，可为 Solve 配置 `LLM_BASE_URL`、`LLM_API_KEY` 和 `LLM_MODEL`。请在本机填入模型服务配置并将 `.env` 保留在版本控制之外。如果连接状态显示「LLM 未配置」，可检查当前工作区和启动环境中的模型配置。

## 四个工作台

| Tab | 使用方式 |
| --- | --- |
| Solve Studio | 选择仓库、输入任务，按需开启 RepoMap、Preflight Explorer、Verification Gate 或自动压缩。运行期间可查看实时事件、步数、Prompt Cache、费用和 Git Diff，也可停止任务。 |
| Dashboard | 浏览当前工作区 `runs/` 中的归档，在 Overview、Compare 和 Replay 中查看汇总、对比和轨迹。 |
| MCP Hub | 选择可信的 `.mcp.json` 后发现工具与参数，或生成只读、可写的 JSON 或 Codex TOML 客户端配置。 |
| Sandbox Pool | 使用当前 Docker 配置刷新受管容器和健康状态。设置 `max-age`，先用 Dry-run 预览回收目标，再按需执行 GC。 |

## 开发与打包

准备 Node.js 22.12 或更高版本，并先按上文安装 Python CLI。从仓库根目录运行：

```bash
npm --prefix desktop ci
npm --prefix desktop start
npm --prefix desktop test
npm --prefix desktop run dist
```

开发版默认使用源码仓库作为工作区。运行桌面测试前，请在仓库根目录的 `.venv` 中安装 CLI。单独调试后端可运行 `coding-harness desktop serve --repo . --print-ready-json`，服务会输出回环地址、端口和 PID。手动启动时可通过环境变量 `HARNESS_DESKTOP_TOKEN` 启用 API 鉴权。

在目标系统上执行 `npm --prefix desktop run dist`，在 `desktop/dist/` 查找产物：

| 系统 | 产物 |
| --- | --- |
| macOS | `.app` 与 `.dmg`。Apple Silicon 的应用包位于 `desktop/dist/mac-arm64/`。 |
| Windows | NSIS `.exe` 安装包。 |
| Linux | `.AppImage`，赋予执行权限后可直接运行。 |

macOS 本机验证可使用 `CSC_IDENTITY_AUTO_DISCOVERY=false npm --prefix desktop run dist` 跳过开发者证书自动发现。对外分发前应配置 macOS 签名与公证。

## 安全边界

- **回环服务与令牌。** Electron 在 `127.0.0.1` 的动态端口启动 `coding-harness desktop serve`，校验后端返回的握手信息。每次启动生成新的随机会话令牌，工作台 API 通过 `X-Harness-Token` 鉴权。
- **工作区环境。** 主进程以数据形式解析 `.env`，将合规变量传给后端子进程。启动环境中的同名变量优先，`PATH`、运行时注入类变量和桌面会话令牌等受保护。工作区设置只保存目录和 CLI 路径。
- **渲染进程隔离。** 工作台启用 `contextIsolation`、`sandbox` 和 `webSecurity`，并关闭 Node.js 集成。预加载桥与主进程 IPC 都校验 `harness-studio://workbench/index.html` 主帧。工作台 API 由该协议经主进程转发，Dashboard 在独立的回环 HTTP 沙箱 iframe 中运行。
- **退出回收。** 正常关闭应用时，主进程等待后端退出。macOS 和 Linux 按进程组发送 `SIGTERM` 并对超时残留升级到 `SIGKILL`，Windows 使用 `taskkill /T` 回收进程树，必要时强制结束。
