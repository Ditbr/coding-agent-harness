# 独立桌面客户端上线执行计划 · Public Beta → 正式版

> 发布目标 · 普通用户在 macOS、Windows、Linux 上安装后，能直接打开文件夹，连接自选模型，在明确授权和费用上限内完成一次修改、查看差异并撤销。
>
> 2026-12-13 进度 · Stage 1–6 的仓库实现、构建配置和自动化测试见下方分阶段清单。最近一次本地全仓 pytest 通过 939 项、跳过 1 项，42 个子测试通过，语句覆盖率为 92.62%。桌面 Node 测试通过 63 项，包含 Stage 5 渲染层回归。
>
> 发布仍待签核 · Apple 公证和 Windows 签名所需身份、原生洁净机矩阵、真实签名版本的热更新与回退演练、GitHub 发布环境审批和至少 7 天的 Public Beta 观察仍待完成。工期与性能阈值沿用计划值。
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

桌面包版本为 1.3.0，Python 项目版本为 0.1.0，发布标签与桌面包版本一致。构建目标为 macOS `dir`、`dmg`、`zip`，Windows `nsis`，Linux `AppImage`、`deb`。桌面包已声明内嵌后端目录与 `electron-updater` 依赖。 [桌面包](../desktop/package.json) · [Python 项目](../pyproject.toml)

## 二、上线架构演进

实线表示启动与任务数据流，虚线表示替换或更新关系。更新器只接收版本和安装包信息，不能读取会话库。

```mermaid
flowchart TB
    A["开发态 · 外部 CLI 或可信工作区 .venv"]
    B["打包态 · 三端安装包内嵌 Python 后端"]
    C["main.js · 发现内置后端、握手、监护与进程树回收"]
    D["safeStorage · 系统钥匙串保护密文，按需解密"]
    E["IPv4 回环动态端口 · X-Harness-Token 鉴权"]
    F["可信工作区 · 审批、任务回滚与预算熔断"]
    G["本地 SQLite · 会话、Diff 快照与费用"]
    H["electron-updater · 校验版本、签名与灰度资格"]
    I["GitHub Releases · 分渠道发布与恢复包"]
    A --> C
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

已勾选条目有仓库代码、配置、文档或自动化用例作为依据。原生构建、人工签核及公开发布的实测证据由各阶段退出标准记录。命令从仓库根目录执行，使用隔离构建机、合成项目和模拟模型服务。开发测试环境按桌面指南准备 CLI，洁净机只接收最终安装包。

### Stage 1 · P0 · 内嵌独立后端与零配置启动

**目标**　打开陌生目录也能安全启动，关闭窗口或主进程崩溃后无受管进程残留。

**涉及文件**　[构建配置](../desktop/package.json) · [主进程](../desktop/main.js) · [CLI 入口](../src/harness/__main__.py) · [服务入口](../src/harness/desktop/server.py) · [服务实现](../src/harness/desktop/service.py) · [桌面测试](../desktop/test/desktop.test.mjs)

**具体任务拆解**

- [x] `scripts/build_desktop_backend.py` 调用 PyInstaller `--onedir`，将 Python 运行时、CLI 和 Dashboard 静态资源构建到 `desktop/build/backend/`，生成入口 SHA-256 清单并提供 `--verify-only`。发布工作流固定 Python 与 PyInstaller 版本，按原生目标构建。 [构建脚本](../scripts/build_desktop_backend.py) · [脚本测试](../tests/test_build_desktop_backend.py)
- [x] `build.extraResources` 将完整后端目录放到应用资源的 `backend/` 下。打包态由 `bundledBackendExecutable()` 检查真实路径、可执行性和已有清单的入口名、平台。开发态的 `findExecutable()` 才查询外部启动器，受限工作区排除目录内虚拟环境。 [打包配置](../desktop/package.json) · [主进程](../desktop/main.js)
- [x] `launchBackend()` 用动态回环端口和每次启动新生成的会话令牌启动后端，`handshake()` 校验首行 JSON。服务端通过 `--parent-watch-stdin` 监听父管道 EOF 并执行清理。主进程的 `stopBackend()` 在 POSIX 按受管进程组回收，在 Windows 调用 `taskkill /T`，必要时加 `/F`。 [服务入口](../src/harness/desktop/server.py) · [桌面 Node 测试](../desktop/test/desktop.test.mjs)
- [x] 服务层探测可信工作区的 Git 状态，区分缺 Git、非仓库和权限失败，界面提供本地化提示及重新检测。 [服务实现](../src/harness/desktop/service.py) · [渲染器](../desktop/renderer/app.js)
- [ ] 核对原计划中的运行时架构与摘要复验、独立 POSIX 监护进程和 Windows Job Object。当前摘要复验位于构建侧，进程回收使用父管道监视和平台清理逻辑。
- [ ] 原生洁净机确认受限启动、无 Git 提示与平台允许的浏览能力。每端各做 10 轮关窗、强制结束父进程、握手超时，记录 5 秒后受管 PID 和监听端口的残留数，要求均为 0。

**测试与退出标准**　`npm --prefix desktop test` 覆盖启动器选择、握手与令牌、父管道清理及独立的工作区进程回收。安装包的零外部依赖验收纳入 Stage 3 洁净机矩阵。

### Stage 2 · P0 · 钥匙串加密、首次引导与安全护栏

**目标**　用户知道密钥交给谁、命令将改什么、最多花多少，以及如何恢复任务前的文件。

**涉及文件**　[主进程](../desktop/main.js) · [预加载桥](../desktop/preload.js) · [交互](../desktop/renderer/app.js) · [路由](../src/harness/desktop/server.py) · [服务](../src/harness/desktop/service.py) · [配置](../src/harness/config.py) · [模型客户端](../src/harness/llm/client.py) · [本地运行时](../src/harness/runtime/local.py)

**具体任务拆解**

- [x] 主进程用 `safeStorage` 按规范化模型服务地址保护凭据。启动前迁移 `harness-config.json` 的旧密钥字段，回读解密核验后原子移除明文旧字段。密钥服务不可用、锁定或 Linux 只有弱存储时，新凭据可仅在内存使用。 [主进程](../desktop/main.js) · [迁移测试](../desktop/test/desktop.test.mjs)
- [x] 首次引导和设置支持 DeepSeek、OpenAI、GLM、Qwen 与本地 Ollama 预设。模型连接探测复用 `POST /api/studio/settings/test`，展示状态、延迟和模型匹配情况。免密服务限于回环地址。 [服务实现](../src/harness/desktop/service.py) · [渲染器](../desktop/renderer/app.js)
- [x] 启用危险命令审批时，Solve 和工作台终端共享一次性审批流程。终端轮询 `GET /api/studio/approvals`，Solve 通过 SSE 通知。决定端点为 `POST /api/studio/approvals/{id}/decision`，取消、超时、断连与重放由服务端检查。 [服务测试](../tests/test_desktop_server.py)
- [x] Git 工作树保存任务前检查点和任务结束时的 HEAD、暂存区、工作树快照。通过 `POST /api/studio/solve/jobs/{id}/rollback` 撤销时检查漂移，保护用户后续改动。非 Git 任务显示撤销不可用。 [服务测试](../tests/test_desktop_server.py)
- [x] 共享 SQLite 预算账本以 UTC 区分自然日和自然月，以整数微美元结算。各后端在请求前检查任务、日、月额度，按请求 ID 结算或释放，保留未确认的预留。自动化测试覆盖跨工作区并发、重试、保留额度和损坏账本。 [账本代码](../src/harness/desktop/budget.py) · [预算测试](../tests/test_desktop_budget.py)
- [ ] 以候选版实测系统钥匙串的锁定和拒绝场景，发布前逐项核对模型预设的参考费率。

**测试与退出标准**　运行 `python3 -m pytest -q tests/test_desktop_server.py tests/test_desktop_budget.py` 与 `npm --prefix desktop test`。用合成标记检查密钥迁移，确认拒绝、重放或跨工作区审批无法执行原命令，撤销保留任务前改动。费用账本按实际供应商账单复核。

### Stage 3 · P0 · 跨平台签名、公证、安装包与洁净机验收

**目标**　用户从公开下载位置取得的每个安装包都能验证来源，完成安装、执行、退出和卸载。

**涉及文件**　[打包目标](../desktop/package.json) · [启动与停止](../desktop/main.js) · [终端与文件服务](../src/harness/desktop/service.py) · [本地执行](../src/harness/runtime/local.py) · [安装指南](desktop-guide.md)

**具体任务拆解**

- [x] macOS 双架构 DMG、更新 ZIP、Hardened Runtime 权限、应用签名及 DMG 公证和装订步骤已配置，工作流验证架构、签名和票据。 [打包配置](../desktop/package.json) · [发布工作流](../.github/workflows/release.yml)
- [x] Windows NSIS 和签名验证已配置，通过 Azure 签名服务对目标签名并检查 Authenticode。后端具备 Windows Shell 分支，Studio Files 和独立 Terminal 面板保留明确的平台限制。 [兼容测试](../tests/test_windows_compat.py) · [发布工作流](../.github/workflows/release.yml)
- [x] Linux AppImage 和 Debian 包配置已落盘，发布作业校验两种包的内容与元数据。macOS 和 Linux 终端隔离仍依赖系统沙箱。 [打包配置](../desktop/package.json) · [发布工作流](../.github/workflows/release.yml)
- [x] 发布资产汇总生成并复查 `SHA256SUMS.txt`；封存的 `RELEASE_RECORD.json` 将各文件摘要绑定到候选提交和人工审批。 [校验和脚本](../scripts/generate_release_checksums.py) · [发布验证](../scripts/verify_release_bundle.py)
- [ ] 配置有效的 Apple 和 Windows 签名身份与公证材料，在原生构建机执行正式验签。保留批准的发布证据及适用的独立校验清单签署记录。
- [ ] 完成原计划中的 Windows Studio 文件与终端能力验收。当前专用面板受 POSIX 限制，Windows 实机矩阵需记录路径与重解析点检查、功能限制提示，以及 Solve 的命令执行和取消结果。
- [ ] QA 从候选草稿下载原包，完成下方洁净机矩阵与退出标准，保存版本、架构、摘要、耗时及失败记录。

**接口与配置设计要点**　应用 ID 保持 `dev.codingharness.desktop`。原生构建作业先生成同架构后端，再构建桌面目标。缺少必需的签名身份会使对应构建失败。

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

**退出标准**　矩阵每行每个架构或格式均从无开发工具的干净快照开始。先验证受限启动、平台允许的浏览能力与缺 Git 提示，再按指引准备 Git 和合成仓库，完成配置模型、授权、Solve、拒绝一次危险命令、查看 Diff、撤销、重启和卸载。每格记录结果与平台限制。建议每个安装包 ≤ 300 MiB，基准机每端 20 次冷启动到可浏览的 P95 ≤ 8 秒，记录硬件与系统版本。

### Stage 4 · P1 · 界面去术语化、人话报错与会话持久化

**目标**　首次用户能找到任务、修改和设置，出错后知道下一步，重启后能找回历史。

**涉及文件**　[页面](../desktop/renderer/index.html) · [交互](../desktop/renderer/app.js) · [文案](../desktop/renderer/i18n.js) · [样式](../desktop/renderer/styles.css) · [服务](../src/harness/desktop/service.py) · [路由](../src/harness/desktop/server.py)

**具体任务拆解**

- [x] 标准模式突出 Solve、Diff 和设置。开发者模式展开 Dashboard、MCP Hub、Sandbox Pool 及高级参数，切换保留草稿与任务。 [渲染器](../desktop/renderer/app.js) · [桌面 Node 测试](../desktop/test/desktop.test.mjs)
- [x] 服务层输出错误代码，界面提供双语短句与操作按钮。设置和历史界面提供实时语言切换。 [服务实现](../src/harness/desktop/service.py) · [本地化字典](../desktop/renderer/i18n.js)
- [x] Node.js、Go、Rust 和文档目录的验证提示、工具链缺失及 Unicode/CRLF 文件用例已落盘。 [服务测试](../tests/test_desktop_server.py)
- [x] `history.sqlite` 按工作区保存脱敏会话、事件、Diff 和费用快照。重新打开时将旧运行任务展示为中断，旧会话的即时撤销入口禁用。支持迁移前备份、只读降级、最大保留条数和按工作区清除，清除过程保留当期账本和活跃任务。 [历史存储](../src/harness/desktop/history.py) · [历史测试](../tests/test_desktop_history.py)
- [ ] 在最终候选版录制双语首任务，并对 Node.js、Go、Rust 与文档示例实测任务、Diff、撤销、工具链提示及重启恢复。

列表与详情沿用 `GET /api/studio/solve/jobs` 和 `GET /api/studio/solve/jobs/{id}`。事件使用序号去重，以 `Last-Event-ID` 续读。 [服务路由](../src/harness/desktop/server.py)

| 信号 | 中文操作提示 | English |
| --- | --- | --- |
| 模型商鉴权失败 | 检查服务地址和 API Key | Check the base URL and API key. |
| 本地代理会话失效 | 重新连接工作区 | Reconnect to continue. |
| 429 限流 | 稍后重试 | Try again in a moment. |
| 余额或配额不足 | 检查余额或切换模型服务 | Check billing or switch providers. |
| 连接或响应超时 | 检查网络或本地模型服务 | Check the network or the local model service. |
| 缺 Git | 安装 Git 后重新检测 | Install Git and check again. |

**测试与退出标准**　运行 `npm --prefix desktop test` 和 `python3 -m pytest -q tests/test_desktop_server.py tests/test_desktop_history.py`。安装候选版后验证两个工作区交错执行并强制退出的恢复结果，核对任务数、Diff、费用及中断状态，复核旧库升级、存储故障和清除历史。

### Stage 5 · P1 · 自动更新、后端自愈与一键脱敏诊断包

**目标**　升级失败仍能打开原有项目，后端异常可恢复，用户能先查看诊断内容再决定是否分享。

**涉及文件**　[主进程](../desktop/main.js) · [预加载桥](../desktop/preload.js) · [更新器](../desktop/updater.js) · [诊断包](../desktop/diagnostics.js) · [服务脱敏](../src/harness/desktop/service.py) · [通用脱敏](../src/harness/config.py)

**具体任务拆解**

- [x] 运行依赖 `electron-updater` 和 GitHub Releases feed 已配置。stable 映射到 `latest`，beta 映射到 `beta`。支持 macOS ZIP、Windows NSIS、Linux AppImage 更新，Debian 包手动更新。更新器按持久化设备分组匹配比例与暂停状态，校验版本、摘要及平台要求的签名。
- [x] 更新安装前等待写入并检查运行中的任务，提示保存草稿，回收后端并备份 SQLite 数据。启动时检查迁移失败或版本回退，按需提示离线恢复并阻断待对账的模型请求。 [历史恢复指南](desktop-guide.md#历史恢复与回退)
- [x] 后端异常退出后回收旧实例，短期连续故障最多自动重启一次，随后提供手动重启入口。重新握手轮换令牌，渲染层保留草稿与视图、清除失效审批。
- [x] Python 服务生成脱敏且受限的摘要，Electron 校验诊断字段并再次脱敏，提供逐文件预览和本地 ZIP。离线工作区只贡献允许的状态与退出数据。 [服务测试](../tests/test_desktop_server.py)
- [x] 自动化覆盖灰度阈值、暂停、篡改拒绝、备份与回退对账、ZIP 敏感标记扫描，以及恢复横幅、更新卡、诊断导出和双语切换的渲染层回归。 [桌面 Node 测试](../desktop/test/desktop.test.mjs)
- [ ] 用两个连续签名版本和真实 feed 演练热更新、断网续试、暂停放量、拒绝篡改、升级失败及离线回退。按 5% → 25% → 100% 试放量，每档至少观察 24 小时。实机验证连续后端崩溃时无重启循环、旧令牌失效、其他工作区仍能使用。

**测试与退出标准**　`npm --prefix desktop test` 验证程序路径和合成样包。签核须附真实版本与分渠道元数据、升级前后账本和历史复核、回退记录，以及诊断 ZIP 零合成敏感标记扫描结果。

### Stage 6 · P2 · CI/CD 自动发布、法务合规与上线签核

**目标**　让下载页、更新通道和签核记录指向同一批经过验证的二进制文件。

**涉及文件**　[CI 工作流](../.github/workflows/ci.yml) · [发布工作流](../.github/workflows/release.yml) · [发布验证脚本](../scripts/verify_release_bundle.py) · [第三方声明](../THIRD_PARTY_NOTICES.txt) · [发布签核单](release-signoff-template.md)

**具体任务拆解**

- [x] 工作流校验受保护的 `v*` 标签与桌面版本，区分 beta 和稳定版。测试通过后启动 macOS 双架构、Windows x64、Linux x64 原生矩阵。 [发布工作流](../.github/workflows/release.yml)
- [x] 四个矩阵作业只上传候选资产。汇总作业校验提交、架构、摘要与更新元数据后创建 GitHub Releases 草稿。发布作业要求 `release-approval` 人工审核意见与封存记录 SHA-256 一致，复验草稿原包后才公开。只有创建草稿和发布的任务授予发布写权限。 [发布工作流](../.github/workflows/release.yml) · [发布演练测试](../tests/test_release_workflow.py)
- [x] 隐私政策和第三方许可声明已经入库并声明随包分发，仓库已提供下载验签、历史恢复、双语三分钟上手及签核指引。 [隐私政策](privacy-policy.md) · [第三方声明](../THIRD_PARTY_NOTICES.txt) · [桌面指南](desktop-guide.md) · [三分钟上手](quickstart-3min.md)
- [ ] 在 GitHub 配置标签保护、发行不可变、`release-approval` 审核组和证书，执行一次真实预发布草稿演练并记录 QA 与人工签核结果。法务核对实际随包依赖和隐私政策，逐项检查公开资产链接和双语上手效果。
- [ ] Public Beta 连续观察至少 7 天，汇总自愿反馈和复现记录。正式版从 Beta 和上一支持版本分别演练升级并重新签核。发现数据损坏、敏感信息泄露或失控执行时暂停分发，按 Stage 5 恢复。

**测试与退出标准**　`python3 -m pytest -q tests/test_release_workflow.py` 用合成资产验证缺签名、缺架构、资产变更或未批准时的阻断。真实草稿下载、跨平台验签、上线批准和正式版复验以签核单为准。 [发布签核单](release-signoff-template.md)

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
