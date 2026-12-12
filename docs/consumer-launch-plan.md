# 独立桌面客户端上线执行计划 · Public Beta → 正式版

> 发布目标 · 普通用户在 macOS、Windows、Linux 上安装后，能直接打开文件夹，连接自选模型，在明确授权和费用上限内完成一次修改、查看差异并撤销。
>
> 版本基线 · 桌面端 v1.3.0 + 桌面端安全加固。2026-12-12 · 待执行，以下工期、阈值和发布门禁均为计划值。
>
> 关联文档 · [桌面指南](desktop-guide.md) · [Week 8 执行计划](week8-plan.md) · [总计划](../plan.md)

## 一、发布边界与现状

**本期范围（In Scope）**

- 安装包自带 Python 运行时与后端。没有 Python、Node.js、Docker、Git 或全局 CLI 也能启动并受限浏览。修改项目需明确授权，Git 相关功能单独检查依赖。
- 支持自带 API Key 和已运行的本地模型服务，交付中英文引导、审批、撤销、消费限制和可清除的本地历史。
- 覆盖三端签名或校验、安装卸载、升级恢复、离线诊断和公开下载。Public Beta 验证真实上手路径，正式版沿用同一组门禁并复验升级。

**明确不做（Out of Scope）**

- 不开放公网多租户 SaaS、微虚拟机托管、云端同步、代管模型密钥或账号扣款。
- 不自动合并 PR，不自动安装项目依赖或替用户授予工作区信任。外部服务操作、已发送的请求和已产生的费用无法通过文件回滚撤销。

**基线核对。** [桌面包](../desktop/package.json) 的版本是 1.3.0，[Python 项目](../pyproject.toml) 的版本是 0.1.0，发布标签以桌面版为准。现有构建目标为 macOS `dir`、`dmg`，Windows `nsis`，Linux `AppImage`。当前没有内嵌后端资源声明或更新器依赖。工作区信任、主帧 IPC 校验、回环握手、令牌鉴权和正常退出回收均应保留。

## 二、上线架构演进

实线表示启动与任务数据流，虚线表示替换或更新关系。更新器只接收版本和安装包信息，不能读取会话库。

```mermaid
flowchart TB
    A["现状 · 外部 CLI 或可信工作区 .venv"]
    B["目标 · 三端安装包内嵌 Python 后端"]
    C["main.js · 发现内置后端、握手、监护与进程树回收"]
    D["safeStorage · 系统钥匙串保护密文，按需解密"]
    E["127.0.0.1 动态端口 · X-Harness-Token 鉴权"]
    F["可信工作区 · 审批、任务回滚与预算熔断"]
    G["本地 SQLite · 会话、Diff 快照与费用"]
    H["electron-updater · 校验版本、签名与灰度资格"]
    I["GitHub Releases · 分渠道发布与恢复包"]
    A -.-> B
    B --> C
    C --> D
    D --> E
    E --> F
    F --> G
    C -.-> H
    I --> H
    H -.-> B
```

受限工作区在鉴权后只开放允许的浏览能力，不进入任务执行链。每个工作区独立启动后端，主进程统一管理凭据和更新，多个后端共享本机预算账本。

## 三、总阶段路线图

| 阶段 | 优先级 | 前置依赖 | 建议人天 | 核心改动目录 | 关键验收产物 |
| --- | --- | --- | ---: | --- | --- |
| Stage 1 · 零配置启动 | P0 | v1.3.0 加固基线 | 6–8 | `scripts/`、`desktop/`、`src/harness/desktop/` | 三端自包含目录包、退出残留报告 |
| Stage 2 · 首启与安全 | P0 | 1 的启动与信任契约 | 10–14 | `desktop/renderer/`、`src/harness/desktop/`、`src/harness/runtime/`、`src/harness/llm/` | 迁移、审批、撤销和预算故障用例 |
| Stage 3 · 签名与安装 | P0 | 1、2，证书及原生构建机 | 8–12 | `desktop/`、`src/harness/desktop/`、`src/harness/runtime/` | 已验签候选包、校验清单、洁净机记录 |
| Stage 4 · 易用性与历史 | P1 | 2 的事件与账本，可与 3 并行 | 6–9 | `desktop/renderer/`、`src/harness/desktop/` | 双语首任务录像、恢复报告 |
| Stage 5 · 更新与诊断 | P1 | 3 的签名包、4 的库版本 | 5–8 | `desktop/`、`src/harness/desktop/` | 灰度、回退演练和脱敏样包 |
| Stage 6 · 自动发布与签核 | P2 | 1–5 通过，发布权限到位 | 4–6 | `.github/workflows/`、`docs/`、`desktop/` | 可复现发布、合规材料和签核单 |

合计 39–57 人天，证书申请、平台审核与 Beta 观察期另计。Stage 3 只交内部候选版。首次公开发布前用最终候选包重跑矩阵并完成 Stage 6。P2 表示排期顺序，公开发布仍须签核。

## 四、分阶段执行拆解

以下链接指向已有文件。标为“拟新增”的文件、字段、接口与脚本在对应阶段实现。命令从仓库根目录执行，使用隔离构建机、合成项目和模拟模型服务。开发测试环境按桌面指南准备 CLI，洁净机只接收最终安装包。

### Stage 1 · P0 · 内嵌独立后端与零配置启动

**目标**　打开陌生目录也能安全启动，关闭窗口或主进程崩溃后无受管进程残留。

**涉及文件**　[构建配置](../desktop/package.json) · [主进程](../desktop/main.js) · [CLI 入口](../src/harness/__main__.py) · [服务入口](../src/harness/desktop/server.py) · [服务实现](../src/harness/desktop/service.py) · [桌面测试](../desktop/test/desktop.test.mjs)

**具体任务拆解**

- [ ] 拟新增 `scripts/build_desktop_backend.py`。在对应系统和 CPU 架构上锁定 Python 3.11+ 与 PyInstaller 版本，用薄入口调用 `harness.__main__:main`，按 `--onedir` 收集解释器、依赖、Dashboard 资源及证书链。清空本次构建的暂存目录，核对资源清单，排除评测数据和用户配置。
- [ ] 将输出统一暂存于拟新增的 `desktop/build/backend/`，入口沿用 `cliName`，Windows 带 `.exe`。在 `build.extraResources` 增加 `[{"from":"build/backend","to":"backend"}]`，保留整个目录及可执行权限，避免将后端放入 ASAR。
- [ ] 改造 `findExecutable`、`setWorkspace` 和 `confirmWorkspace`。打包版先校验 `path.join(process.resourcesPath, "backend", cliName)` 的真实路径、架构与完整性；损坏时引导修复安装，禁止静默切换外部程序。受限模式只用内置后端。
- [ ] 在可信目录执行 Git 可用性及仓库探测，区分未安装、非仓库、权限异常。缺 Git 时提供对应系统的安装说明和“重新检测”，保留浏览，关闭需要 Git 的操作。受限浏览不执行仓库程序。
- [ ] 沿用 `stopBackend` 的幂等回收。POSIX 在现有 `stopPosix` 基础上加独立监护进程，通过父管道关闭检测崩溃，登记并回收另起进程组的终端和 MCP。Windows 在子进程运行前纳入关闭即终止的 Job Object，保留 `stopWindows` 兜底。握手失败、切换关闭、正常退出和异常退出走同一套残留核验。

**接口与配置设计要点**

现有 `findExecutable` 依次尝试 `HARNESS_BIN`（含按名称搜索）、已保存路径、绝对 `PATH` 目录中的 CLI、允许时的工作区 `.venv`，顺序以主进程为准。仅开发版保留这条链。打包版不沿用旧启动器路径。受限时同时传 `--restricted` 和 `--no-workspace-dotenv`。

保留 `launchBackend` 的 `desktop serve --host 127.0.0.1 --port 0 --token-env HARNESS_DESKTOP_TOKEN --print-ready-json`，继续传工作区和设置文件参数。`handshake` 在 10 秒内校验首行 JSON 的 `host`、`port`、`pid`、`url`，标准输出首行前不得打印日志。

**测试与退出标准**　拟新增脚本就绪后运行以下命令，Windows 将 `python3` 换为 `py -3`。

```bash
npm --prefix desktop ci
python3 scripts/build_desktop_backend.py
npm --prefix desktop test
npm --prefix desktop run dist:dir
```

无外部工具的洁净机可受限读文件。模拟内置文件丢失与伪造工作区启动器，确认不会执行后者。每端各做 10 轮关闭、强制结束主进程、握手超时测试，5 秒后受管 PID 和监听端口残留均为 0。

### Stage 2 · P0 · 钥匙串加密、首次引导与安全护栏

**目标**　用户知道密钥交给谁、命令将改什么、最多花多少，以及如何恢复任务前的文件。

**涉及文件**　[主进程](../desktop/main.js) · [预加载桥](../desktop/preload.js) · [交互](../desktop/renderer/app.js) · [路由](../src/harness/desktop/server.py) · [服务](../src/harness/desktop/service.py) · [配置](../src/harness/config.py) · [模型客户端](../src/harness/llm/client.py) · [本地运行时](../src/harness/runtime/local.py)

**具体任务拆解**

- [ ] 主进程独占 `safeStorage`。启动后端前在 `withBackendSettings` 串行区迁移 `harness-config.json` 的 `llm.api_key` 和 `llm.api_keys`。加密写入独立私有密文文件，回读解密核对后原子移除旧字段，保留其他覆盖项。工作区 `settings.json` 不存密钥。模拟各步断电，重试须幂等，迁移失败时阻止旧配置自动加载并提示安全清理。
- [ ] 在 `registerIpc` 与 `harnessDesktop` 增加仅主帧可用的写入、清除和状态查询能力。通过专用父子管道向后端注入内存凭据，禁止通过命令行、工具环境、日志或设置响应回传。调整 `update_settings` 和 `_write_settings`，堵住旧版明文写入路径，清除或轮换后同步所有实例。
- [ ] 首启改为先显示向导，解决现有 `initializeWorkspace` 早于 `createWindow` 的顺序问题。第一步选模型商、模型、费率和预算，第二步输入密钥并一键测试，第三步调用 `pickDirectory`、`setWorkspace` 选择首个目录并确认信任。前两步用临时空目录启动受限后端，完成或取消即回收，跳过配置仍可浏览。
- [ ] 在 `_SolveWorkspaceRuntime.run_command`、`exec_terminal` 和有副作用的工具入口统一检查策略。删除、覆盖、安装、网络外发及无法分类的命令先暂停，弹窗展示来源、目录、完整脱敏命令和影响。默认拒绝，允许一次或取消。可选自动放行仅限本次可信会话中明确列出的低风险只读操作，危险操作始终逐次确认。
- [ ] 在 `_run_solve` 首次修改前调用 `LocalWorkspaceRuntime.checkpoint(label, as_patch_base=True)`，沿用子类 Git 锁，按任务保留运行时与标签。结束或取消后展示 Diff 和“一键撤销”，比对任务结束时的索引与工作树，未漂移才调用 `rollback(label)`。同仓库写任务串行化，有外部修改时停止并展示冲突。非 Git 目录提示无法撤销并默认禁用写任务，明确忽略文件和外部副作用不在恢复范围。
- [ ] 建立所有工作区共享的本地 SQLite 预算账本。每次实际模型请求含重试、探索和压缩都在发送前以事务预留费用，任务、自然日、自然月任一额度不足即拒绝。按请求唯一标识结算，未能确认扣款时保留预留并提示核对，重启和并发不得重置额度。

**接口与配置设计要点**

| 环节 | 已有契约 | 拟实施设计 |
| --- | --- | --- |
| 密钥 | `GET/POST /api/studio/settings`，现有 `clear_api_key`、`clear_api_keys` | 保留非敏感设置与清除语义。密钥按服务地址绑定，换地址须重新授权。系统加密不可用或 Linux 仅有弱存储时只在内存使用，退出清空 |
| 预设 | `_MODEL_PRESETS` 为模型名列表，`LLMConfig` 默认输入、缓存输入、输出为 0.27、0.07、1.10 美元/百万 token | 为 DeepSeek、OpenAI、GLM、Qwen 分别维护按模型生效的三项默认费率、核价日期和来源，发布前逐项核价。现有默认值不可套用全部模型。本机 Ollama 默认服务费 0，新增仅限回环的免密分支，适配当前 `start_solve` 和客户端密钥检查 |
| 连接 | `POST /api/studio/settings/test` 接收扁平的 `base_url`、`model`、`api_key`、`timeout_seconds` | 复用 `test_llm_connection` 探测 `/models`，分别显示 `ok`、`status_code`、`model_found`、`latency_ms`。模型列表可达不代表生成成功 |
| 审批 | `POST /api/studio/solve/start`、`GET /api/studio/solve/jobs/{id}/events`、`POST /api/studio/solve/jobs/{id}/cancel` | 拟新增 `POST /api/studio/approvals/{id}/decision` 和 `POST /api/studio/solve/jobs/{id}/rollback`。同步更新 `studioRoute` 和服务端分派。Solve 通过 SSE、终端通过拟新增待审批查询通知前端。绑定工作区、操作摘要与一次性审批 ID，等待时释放锁，超时、断连或取消即拒绝 |
| 熔断 | `harness.max_cost_usd` 默认 0.50，可由 `HARNESS_MAX_COST_USD` 配置。桌面费率字段为 `input_cost_per_1m_cny`、`cached_input_cost_per_1m_cny`、`output_cost_per_1m_cny` 和 `usd_to_cny` | 拟新增 `harness.daily_max_cost_usd`、`harness.monthly_max_cost_usd`，同步扩展校验与设置界面。单次覆盖只能收紧上限。固定账期时区，锁定模型费率和汇率，以整数微美元向上取整，按输入上界和最大输出预留。无法确定上界或费率时阻断付费请求 |

硬上限约束本机经客户端发出的模型调用，按已确认费率计算。显示估算与供应商账单可能存在的差异，禁止仅依赖 `_record` 的事后累计。

**测试与退出标准**　扩充 [服务测试](../tests/test_desktop_server.py) 和 [桌面测试](../desktop/test/desktop.test.mjs)，执行 `python3 -m pytest -q tests/test_desktop_server.py` 与 `npm --prefix desktop test`。用合成标记验证迁移、重启、清除与钥匙串锁定，扫描设置、日志和事件无明文。拒绝、重放、跨工作区审批均执行 0 次。撤销后预存暂存项、未暂存项和未跟踪文件逐字节一致。并发争用最后一笔额度时只允许一笔发出，覆盖跨日、跨月、重试及崩溃恢复。

### Stage 3 · P0 · 跨平台签名、公证、安装包与洁净机验收

**目标**　用户从公开下载位置取得的每个安装包都能验证来源，完成安装、执行、退出和卸载。

**涉及文件**　[打包目标](../desktop/package.json) · [启动与停止](../desktop/main.js) · [终端与文件服务](../src/harness/desktop/service.py) · [本地执行](../src/harness/runtime/local.py) · [安装指南](desktop-guide.md)

**具体任务拆解**

- [ ] macOS 分别生成 arm64 和 x86_64（构建参数 `x64`）DMG。先签内嵌解释器、动态库和辅助程序，再以 Apple Developer ID Application 签应用，开启 Hardened Runtime，仅授予实测所需权限。公证应用并装订票据后制作签名 DMG，再用 `notarytool` 提交 DMG，成功后用 `stapler` 装订并离线复验。Universal 仅在所有原生依赖均验证双架构后替代分包。
- [ ] Windows 对内嵌可执行文件、应用与 NSIS 安装程序执行带时间戳的代码签名。补齐盘符、长路径、中文空格、大小写、目录联接和重解析点校验。为依赖目录文件描述符的文件操作、`_terminal_argv`、`_stop_process_group` 及依赖 Bash 的 `LocalWorkspaceRuntime.run_command` 增加 Windows 分支，验证参数引用、编码、超时和 Job Object 回收。隔离不可用时拒绝执行并说明原因。
- [ ] Linux 保留 `AppImage`，拟新增 `deb` 目标并补齐维护者等包信息。验证启动权限、桌面入口、密钥服务和终端隔离，缺少 AppImage 运行条件时提供 `.deb` 下载入口。当前终端依赖 macOS 的 sandbox-exec 或 Linux 的 bwrap，不能把普通 Shell 当作隔离回退。
- [ ] 所有签名、装订结束后生成拟新增的发布资产 `SHA256SUMS.txt`，逐项记录最终文件名和 SHA-256，签署清单。QA 从候选下载源重新取包，核对后再安装，保存版本、架构、摘要、耗时、结果与失败截图。

**接口与配置设计要点**　保持 `build.appId` 为 `dev.codingharness.desktop`。构建机按 Stage 1 先生成同架构后端，再执行对应目标。发布用签名身份由受保护的构建环境提供，缺少身份立即失败。

**测试与验收命令**　各行在对应原生环境执行。验证命令中变量由构建任务绑定到本轮产物，公证身份由构建机预配置。

```bash
npm --prefix desktop run dist -- --mac dmg --arm64
npm --prefix desktop run dist -- --mac dmg --x64
npm --prefix desktop run dist -- --win nsis --x64
npm --prefix desktop run dist -- --linux AppImage deb --x64
```

| 洁净机实测矩阵 | 验签或校验命令 | 必测差异 |
| --- | --- | --- |
| macOS arm64、Intel 各一台 | `codesign --verify --deep --strict "$APP"`、`xcrun stapler validate "$DMG"`、`spctl --assess --type execute "$APP"` | 下载隔离标记保留，离线首次打开、钥匙串拒绝、关窗退出 |
| Windows x64 标准用户 | `signtool verify /pa /all "$INSTALLER"`（签名机），洁净机用 `Get-AuthenticodeSignature $Installer` | 无 Bash、中文空格目录、取消带子进程的命令、覆盖安装和卸载 |
| Linux x64，AppImage 与 Debian 系各一轮 | `sha256sum -c SHA256SUMS.txt`（完整资产目录） | 无密钥服务、无 bwrap、桌面启动、包管理器卸载 |

**退出标准**　矩阵每行每个架构或格式均从无开发工具的干净快照开始。先受限浏览、验证缺 Git 提示，再按指引准备 Git 和合成仓库，完成配置模型、授权、Solve、拒绝一次危险命令、查看 Diff、撤销、重启和卸载。每格全部通过。建议每个安装包 ≤ 300 MiB，基准机每端 20 次冷启动到可浏览的 P95 ≤ 8 秒，记录硬件与系统版本。

### Stage 4 · P1 · 界面去术语化、人话报错与会话持久化

**目标**　首次用户能找到任务、修改和设置，出错后知道下一步，重启后能找回历史。

**涉及文件**　[页面](../desktop/renderer/index.html) · [交互](../desktop/renderer/app.js) · [文案](../desktop/renderer/i18n.js) · [样式](../desktop/renderer/styles.css) · [服务](../src/harness/desktop/service.py) · [路由](../src/harness/desktop/server.py)

**具体任务拆解**

- [ ] 默认标准模式只突出“开始任务”（Solve）、“查看修改”（Diff）与“设置”（Settings），折叠 Dashboard、MCP Hub、Sandbox Pool 及高级参数。开发者模式可展开，切换保留草稿和任务，不改变信任、权限或预算。
- [ ] 在服务边界区分本地会话错误、模型商响应和系统依赖异常。前端按下表显示短句和操作按钮，详情只提供脱敏错误编号，保留一键切换语言。
- [ ] 非 Python 项目逐项验收 Node.js、Go、Rust、纯文档目录。检查文件树、搜索、中文及 CRLF 文件读写、任务生成、Diff 和撤销。按项目选择验证命令，缺工具链时提示跳过并标记“未验证”，禁止默认运行 Python 测试或静默安装依赖。
- [ ] 扩展 Stage 2 的 SQLite 数据库，在应用用户数据目录按工作区标识隔离会话、事件、最终 Diff 和费用。将 `_record` 的脱敏事件和任务终态事务落库，费用引用账本，禁止重复计费。提供保留期限和按工作区清除历史，保留当期熔断必需的最小累计值。

**接口与配置设计要点**　沿用 `GET /api/studio/solve/jobs` 和 `GET /api/studio/solve/jobs/{id}` 的列表与详情结构，事件按任务和序号去重，沿用 `Last-Event-ID` 续读。拟新增中断状态，重启只恢复展示，不自动续跑命令。现有 `_checkpoints` 在内存中，历史 Diff 仅供查看，重启后禁用失效的撤销按钮。数据库升级前备份，事务迁移失败时保留原库并进入只读恢复界面。

| 信号 | 中文操作提示 | English |
| --- | --- | --- |
| 模型商 401 | 密钥未通过验证，请检查服务地址和密钥后重试 | Check the provider URL and API key, then retry. |
| 本地代理 401 | 工作区连接已失效，请重新连接 | Reconnect this workspace. |
| 429 限流 | 请求过于频繁，请等待倒计时结束后重试 | Wait for the retry timer, then try again. |
| 供应商明确返回余额不足 | 余额不足，请检查账户余额或切换模型服务 | Check your balance or switch providers. |
| 连接超时 | 请检查网络或本地模型服务，再测试连接 | Check your network or local model server and test again. |
| 缺 Git | 安装 Git 后点击“重新检测”，仍可浏览文件 | Install Git and select Check again. You can still browse files. |

**测试与退出标准**　运行 `npm --prefix desktop test`、`python3 -m pytest -q tests/test_desktop_server.py`。逐项注入表中错误，验证双语按钮可达。两个工作区交错执行后强制退出，重启核对任务数、Diff 摘要、费用与中断状态，重复恢复无新增扣费、无跨区记录。验证旧库升级、磁盘满和清除历史。

### Stage 5 · P1 · 自动更新、后端自愈与一键脱敏诊断包

**目标**　升级失败仍能打开原有项目，后端异常可恢复，用户能先查看诊断内容再决定是否分享。

**涉及文件**　[依赖和打包](../desktop/package.json) · [依赖锁](../desktop/package-lock.json) · [主进程](../desktop/main.js) · [预加载桥](../desktop/preload.js) · [服务脱敏](../src/harness/desktop/service.py) · [统一脱敏函数](../src/harness/config.py)

**具体任务拆解**

- [ ] 拟新增运行依赖 `electron-updater`，以 `build.publish` 配置 GitHub Releases feed，`provider` 为 `github`，`owner` 和 `repo` 由实际发布仓库确定。macOS 增加已签名公证应用的 `zip` 更新资产，Windows 使用 NSIS，Linux 使用 AppImage，`.deb` 走包管理器或引导下载。发布对应更新元数据并核对架构与摘要。
- [ ] 分离 Beta 和稳定渠道，默认稳定版不接收预发布。按本机随机分组从 5% 到 25% 再到 100%，每档至少观察 24 小时，以测试组反馈和主动提交的诊断评估。更新前提示保存草稿，任务结束、账本落盘和后端回收后才安装。
- [ ] 发现签名异常、启动失败或库迁移失败时暂停放量，保留上个签名安装包和升级前库副本。优先发布更高版本号的修复包，必要时引导离线重装上一版。恢复旧库前保全新增记录，核对当期消费，无法对账时暂停付费请求。
- [ ] 改造 `launchBackend` 的 `instance.exited` 分支，区分主动关闭与崩溃，保留失联工作区和草稿。确认旧进程树已回收后允许一次自动重连，失败则展示“一键重启”。重新握手、轮换令牌，废止旧审批，不重放付费请求或命令。
- [ ] 仅收集版本、平台、状态码、阶段耗时和脱敏错误摘要。沿用 `_Redactor`，导出前统一调用 `redact_api_keys(message, keys)`，另行剔除令牌、路径、URL 参数与个人标识。排除源码、Diff、完整轨迹、原始配置和会话库。用户预览后本地保存，禁止自动上传。

**接口与配置设计要点**　仅主进程发起更新和保存文件，拟新增受主帧校验的检查更新、重启指定工作区、导出诊断 IPC。复用 `GET /api/studio/status` 检查恢复结果。后端完全离线时仅允许导出固定枚举和版本号，跳过无法脱敏的自由文本。

**测试与退出标准**　运行 `npm --prefix desktop test` 和 `npm --prefix desktop run dist`。用两个连续签名版本演练跨版本更新、断网续试、篡改拒绝、暂停放量与回退。模拟后端连续崩溃，验证无重启循环、旧令牌失效、其他工作区不中断。解压诊断样包逐文件搜索合成敏感标记，命中数必须为 0。

### Stage 6 · P2 · CI/CD 自动发布、法务合规与上线签核

**目标**　让下载页、更新通道和签核记录指向同一批经过验证的二进制文件。

**涉及文件**　[现有 CI](../.github/workflows/ci.yml) · [桌面构建](../desktop/package.json) · [Python 依赖](../pyproject.toml) · [桌面指南](desktop-guide.md) · [项目入口](../README.md)。拟新增 `.github/workflows/release.yml` 和 `THIRD_PARTY_NOTICES.txt`。

**具体任务拆解**

- [ ] 受保护的 `v*` 标签触发工作流，校验桌面版本与标签一致，区分 `vX.Y.Z-beta.N` 与 `vX.Y.Z`。先测试，再由 macOS 双架构、Windows x64、Linux x64 原生矩阵构建后端和桌面包，分别签名、公证与验签。
- [ ] 矩阵任务只上传候选资产。汇总任务核对同一提交、架构、清单和更新元数据，防止同名文件互相覆盖。先生成 GitHub Releases 草稿，QA 下载原包重跑 Stage 3，再经受保护环境人工签核发布。仅发布任务拥有发布写权限，签名材料不进入产物或日志。
- [ ] 隐私政策写明本地存储位置类别、保留与清除方式、无遥测、模型商收到的任务和上下文、更新检查网络请求及诊断包自愿分享机制。按实际随包的 Electron、Python、原生库和依赖整理第三方许可及声明，法务审核后随包分发。
- [ ] 官网下载页展示系统、架构、版本、签名、校验值、更新说明与历史恢复包。提供 3 分钟上手指南，按“安装并选模型 → 测试连接并选示例目录 → 批准一次修改、看差异并撤销”录制双语演示，说明 Git 和模型服务前提。
- [ ] Public Beta 至少观察 7 天，汇总自愿反馈和复现记录。正式版候选从 Beta 与上一支持版本分别演练升级，重新签核。出现数据损坏、敏感信息泄露或失控执行立即暂停分发并启动 Stage 5 恢复流程。

**接口与配置设计要点**　发布记录保存标签、提交、构建编号、资产摘要、签名及公证结果、矩阵报告与签核人。官网和更新元数据引用同一不可变资产，禁止签核后重打包。

**测试与退出标准**　工作流先执行 `npm --prefix desktop ci`、`npm --prefix desktop test` 和 `python3 -m pytest -q tests/test_desktop_server.py`，再复用 Stage 1、3、5 构建与验证步骤。用预发布标签演练一次完整草稿发布，在缺签名、缺架构、校验不符和未批准四种情况下均不能公开。下载页所有链接逐项实测，首次用户在已备好模型服务和示例项目时可按指南在 3 分钟内完成首任务。

**可选后续演进**　仅当连续两个发行周期的自愿反馈显示自备密钥是主要上手障碍，且单位成本测算可持续时，另立官方托管中转网关与账号额度体系项目。先完成模型商转售授权、数据合规评估、账号隔离、服务端配额与对账、风控、退款和运维值守方案，独立征得用户同意，保留自带密钥入口。

## 五、风险台账与缓解策略

| 风险 | 触发信号 | 缓解与处置 | 负责人 |
| --- | --- | --- | --- |
| Apple 公证失败或延迟 | 提交被拒或发布窗口前仍未通过 | 提前送审，按公证日志检查嵌套签名和权限，重签后重新装订与验签，未通过不发布 | macOS 发布负责人 |
| Windows 杀软误报 | 洁净机隔离内嵌程序或拦截安装 | 保持稳定签名身份，禁用额外加壳，向厂商提交误报复核，禁止要求用户关闭防护 | Windows 发布负责人 |
| 体积与冷启动超标 | 超过 300 MiB 或冷启动 P95 超过 8 秒 | 分析依赖清单和分段耗时，裁剪评测依赖、延迟加载可选功能，重新测量 | 构建负责人 |
| 钥匙串不可用 | 系统拒绝、锁定或仅有弱存储 | 进入仅本次使用模式，保留可重试迁移状态，禁止写回明文 | 桌面安全负责人 |
| 模型商调价 | 费率过期、模型切换或账单异常 | 版本化费率，重新核价并提示确认，不能计算上界则暂停调用 | 计费负责人 |
| 本地命令误操作 | 操作超出预期或出现并发修改 | 默认受限，逐次审批，任务前检查点，漂移时禁止覆盖，外部影响单独提示 | 运行时负责人 |
| 升级导致历史丢失 | 迁移失败、费用不一致或无法启动 | 停止放量，保全新旧数据库，按签名恢复包演练结果回退并核账 | 发布负责人 |

## 六、上线前 Go / No-Go 最终签核

Public Beta 和正式版分别填写。发布负责人记录版本、提交、日期、证据链接和各项签核人。任一项未通过或缺少证据即为 **No-Go**，修复后复验受影响矩阵并重新签核。

- [ ] 构建负责人确认标签、桌面版本、内嵌后端和全部资产可追溯到同一候选提交，签核后摘要未变化。
- [ ] 平台负责人确认 macOS 双架构公证和票据、Windows 签名、Linux 两种包及完整 SHA-256 清单验证通过。
- [ ] QA 确认洁净机矩阵全绿，零外部依赖受限启动、缺 Git 引导、体积和冷启动均达标。
- [ ] 安全负责人确认密钥迁移及降级无新增明文，错误令牌、非主帧 IPC 与受限写操作全部被拒。
- [ ] 运行时负责人确认危险命令未批准时零执行，撤销保留原有修改，退出及崩溃测试零残留。
- [ ] 计费负责人确认预设费率已核价，单次、每日、每月预算在并发、重试和重启下都能阻断超额请求。
- [ ] 产品与 QA 确认双语首任务、非 Python 项目、历史恢复及跨工作区隔离通过，阻断发布的缺陷为 0。
- [ ] 运维负责人确认更新灰度、暂停、版本回退和后端重启演练通过，诊断样包敏感标记为 0。
- [ ] 法务与发布负责人确认隐私政策、第三方声明、下载页和上手指南随候选版就绪，正式版另附 Beta 观察结论及升级报告。
