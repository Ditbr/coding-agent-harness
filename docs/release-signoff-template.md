# 桌面发布 Go / No-Go 签核单

Public Beta 与正式版各复制一份，记录在候选发行的 QA 工单中。九项均通过且有证据才能 Go。出现失败或证据缺失时填写 No-Go，修复并重新验证受影响的矩阵。

| 发布信息 | 填写 |
| --- | --- |
| 类型、标签、提交 SHA | Public Beta / 正式版 · ___ · ___ |
| Actions Run ID、Run Number、Run Attempt、草稿链接 | ___ |
| `RELEASE_RECORD.json` SHA-256、`SHA256SUMS.txt` SHA-256 | ___ |
| 结论、签核人、日期与时间（UTC） | Go / No-Go · ___ · ___ |

## 九项签核

| # | 签核项目及通过条件 | 责任人 | 结论与证据 |
| --- | --- | --- | --- |
| 1 | 标签、桌面版本、内嵌后端和四端资产追溯到同一候选提交。QA 从草稿下载，全部 SHA-256 与记录一致。 | 构建 | ___ |
| 2 | macOS arm64/x64 检查 Developer ID、公证和装订票据，Windows x64 检查发布者和 Authenticode 时间戳，Linux x64 验证 AppImage、Debian 包及清单。 | 平台 | ___ |
| 3 | 洁净机矩阵覆盖安装、验证及卸载。无外部工具可受限启动，缺 Git 可按引导恢复。每包 ≤ 300 MiB，冷启动 P95 ≤ 8 秒。 | QA | ___ |
| 4 | 密钥迁移及安全存储降级无新增明文，错误会话鉴权、非主帧 IPC 和受限模式写操作均被拒绝。 | 安全 | ___ |
| 5 | 未审批的危险命令执行次数为零。撤销保留任务前改动。正常退出、强制结束与超时实测无残留进程或监听端口。 | 运行时 | ___ |
| 6 | 核对预设费率。验证单次、每日和每月预算在并发、重试和重启后均能阻止超额请求。 | 计费 | ___ |
| 7 | 中英双语首任务、非 Python 示例仓库、历史恢复、跨工作区隔离通过。阻断缺陷为零。 | 产品 / QA | ___ |
| 8 | Beta 与稳定渠道隔离、更新暂停、已签名回退和后端重启通过。预览后的诊断 ZIP 无合成敏感标记。 | 运维 | ___ |
| 9 | 复核随包隐私政策、第三方许可和适用原生库声明，验证下载链接、快速上手和历史恢复入口。正式版还须附满 7 天的 Beta 观察记录及升级复验。 | 法务 / 发布 | ___ |

## Public Beta 的 7 天观察记录

从 Beta 对外发布起观察至少 7 天。反馈来自自愿提交及 QA 主动复测。记录样本量和分母，缺少样本时写明。需附证据链接，使用脱敏记录。

| 天数（UTC） | 自愿反馈数 / 样本量 | 安装与首任务、更新、崩溃、历史和预算 | 阻断缺陷、处置与值班人 |
| --- | --- | --- | --- |
| Day 1 | ___ | ___ | ___ |
| Day 2 | ___ | ___ | ___ |
| Day 3 | ___ | ___ | ___ |
| Day 4 | ___ | ___ | ___ |
| Day 5 | ___ | ___ | ___ |
| Day 6 | ___ | ___ | ___ |
| Day 7 | ___ | ___ | ___ |

观察窗口（UTC） ___ 至 ___。结论 ___。遗留缺陷及跟踪链接 ___。产品、QA 与发布负责人 ___。

## 正式版升级复验

对同一正式候选包从最后一个 Public Beta 和上一支持版本各跑一轮。截图或报告需记录系统版本、架构、来源/目标版本、安装包 SHA-256、历史条数、预算对账结果及已验证的恢复包来源。

| 系统 / 架构 | 升级路径 | 更新方式 | 历史、预算、设置和受保护凭据 | 恢复/回退复验、证据及签核人 |
| --- | --- | --- | --- | --- |
| macOS arm64 | Beta → 正式 / 上一支持版 → 正式 | 应用内与 DMG | ___ / ___ | ___ / ___ |
| macOS x64 | Beta → 正式 / 上一支持版 → 正式 | 应用内与 DMG | ___ / ___ | ___ / ___ |
| Windows x64 | Beta → 正式 / 上一支持版 → 正式 | 应用内与 NSIS | ___ / ___ | ___ / ___ |
| Linux x64 | Beta → 正式 / 上一支持版 → 正式 | AppImage 应用内及 Debian 手动安装 | ___ / ___ | ___ / ___ |

在两条升级路径都验证活跃任务会阻止安装、升级前备份可读、重启后历史与预算对账通过，以及降级后在恢复写操作前完成核账。记录有无数据丢失、重复消费或旧版本误接收 Beta 更新。

## 发布配置与人工批准

1. 为 `v*` 启用标签保护，限制创建者并阻止更新或删除。为仓库开启发行不可变。创建 `release-approval` 环境，限制到发布标签，配置必需的人工审核者，启用禁止自批并关闭管理员绕过。 [GitHub 环境保护规则](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments) · [启用不可变发行](https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/establish-provenance-and-integrity/prevent-release-changes)
2. 在仓库 Actions secrets 中配置 macOS 的 `MAC_CSC_LINK`、`MAC_CSC_KEY_PASSWORD`、`APPLE_API_KEY_BASE64`、`APPLE_API_KEY_ID`、`APPLE_API_ISSUER`。前两项是 Developer ID Application 证书的 PKCS#12 与密码，第三项是 App Store Connect `.p8` 文件的单行 Base64。Windows 使用 Azure Artifact Signing 的 Public Trust 证书配置，将服务主体的 `AZURE_TENANT_ID`、`AZURE_CLIENT_ID`、`AZURE_CLIENT_SECRET` 存为 secrets，将 `WINDOWS_SIGNING_ENDPOINT`、`WINDOWS_SIGNING_ACCOUNT`、`WINDOWS_SIGNING_PROFILE`、`WINDOWS_SIGNING_PUBLISHER` 存为仓库变量。发布者名称应与签名证书的 SimpleName 及既有安装包身份一致。 [Apple 公证配置](https://www.electron.build/v26/docs/notarization/) · [Azure Public Trust](https://learn.microsoft.com/en-us/azure/artifact-signing/concept-trust-models)
3. 候选提交的 `desktop/package.json` 与 `desktop/package-lock.json` 需同步到计划发布的版本。预发布使用 `vX.Y.Z-beta.N`，正式版使用 `vX.Y.Z`。打开 [发布工作流](../.github/workflows/release.yml) 生成的草稿，从草稿下载，按 [桌面验签说明](desktop-guide.md#下载与验签) 验证并填写本表。
4. Go 时，在 GitHub 的 `release-approval` 审核框中粘贴汇总任务给出的完整备注行 `Release record SHA-256: <摘要>`，再点 Approve。将签核工单和工作流链接留作证据。No-Go 时拒绝部署并记录原因。发布作业会复核草稿文件及记录，发布前的草稿若需重建，先保留失败证据并由发布负责人处置旧草稿，再重跑全部任务。

## 异常暂停与回退

1. 发现数据损坏、敏感信息泄露、失控执行、签名失败或校验不符，值班人立即停止审批、暂停下载入口推广及后续放量，记录受影响标签、渠道、系统、时间和证据。安全事件只在受限工单登记脱敏信息。
2. 若草稿未发布，保留候选及验收证据供调查。若已发布，在发行说明和下载入口标记暂停及受影响范围。若必须停止现有客户端从 GitHub 获取该版本，由发布负责人确认影响、归档证据后按 GitHub 的不可变发行撤回流程处理。保持已签核资产可追溯，新修复使用新标签和完整签核。
3. 受影响用户按 [历史恢复与回退](desktop-guide.md#历史恢复与回退) 退出应用，保全当前数据及升级备份，验签后用上一支持版本恢复。Linux AppImage 可使用本机保留的前一包；其他系统从已签核的历史发行选择同架构安装器。恢复后核对 Git 状态、会话与消费账本，再恢复写操作和模型调用。
4. 发布负责人记录根因、影响、恢复结果与复验范围。平台、QA、安全和发布负责人共同决定重新放量或发布修复。 [上线计划](consumer-launch-plan.md)
