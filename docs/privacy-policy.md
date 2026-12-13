# 桌面工作台隐私政策 / Desktop Workspace Privacy Policy

适用于 Coding Agent Harness 官方桌面发行版。 / Applies to official Coding Agent Harness desktop releases.

## 中文

### 本地存储与保留

| 数据 | 位置、保留与清除 |
| --- | --- |
| 工作区与设置 | 应用用户数据目录的 `settings.json` 保存最近工作区、信任状态及更新偏好等，`harness-config.json` 保存模型、端点、预算和其他配置覆盖项。语言和外观等界面偏好保存在本地应用存储。配置保留到更改或清除。可在工作区列表移除工作区，在设置中使用「恢复默认」清除覆盖项。 |
| 模型凭据 | 可用时通过操作系统安全存储加密，并在用户数据目录保存 `credentials.enc.json` 密文。安全存储不可用时使用应用会话内存，退出即清除。用设置中的密钥覆盖和密钥池清除选项移除已保存的凭据。自行配置的环境变量或受信工作区的 `.env` 由你管理。 |
| 任务与修改 | 用户数据目录的 `history.sqlite` 保存各工作区的任务、状态、事件和差异等，通常保留每个工作区最近 50 条已结束会话。用「清除当前工作区历史」清除已结束或中断的记录。轨迹默认另存于用户数据目录的 `trajectories/`，工作区中的代码、Git 记录和已有 `runs/` 归档也各自保留。要清除这些文件，请按各自位置处理。 |
| 预算、缓存与恢复 | `budget.sqlite` 记录预算和消费，清除会话历史时继续保留。升级备份保留于 `upgrade-backups/`，更新包可暂存于本机系统缓存目录。可以在退出后删除不再需要的备份和缓存。需要完整清除本机应用数据时，先备份想保留的记录，再退出并删除系统的应用用户数据与缓存目录。删除预算数据会丢失本机的消费核账记录。 |

应用用户数据位于系统为当前用户分配的应用数据区域，例如 macOS 的 Application Support、Windows 的 AppData 和 Linux 的 XDG 配置目录。另存的诊断包、仓库文件及自定义轨迹目录由其创建者自行管理。

### 网络请求与接收方

- **无遥测。** 桌面工作台未内置用量分析或自动上传崩溃报告的服务。
- **模型服务。** 「测试连接」调用所选服务的 `/models`，按服务要求带上凭据。发起任务时，所选模型服务或你配置的中转网关会收到模型、任务提示、相关会话消息和为完成任务选入的文件片段、工具结果等上下文。若这些内容包含个人信息或机密，接收方也能收到这些内容。由对应服务的隐私政策与账号配置决定其日志、留存和训练使用规则。自行批准的联网命令与配置的外部 MCP 服务也可能将数据发给你选择的目的地。
- **应用更新。** 支持的安装包会在启动、定期检查及你主动检查时访问 GitHub Releases。请求获取发行列表、所选渠道的清单及可用更新；GitHub 和下载服务会收到正常连接元数据，例如来源网络地址、请求头以及用于灰度分组的随机更新标识。更新请求不含模型凭据、代码、任务或对话。安装须在应用内确认。
- **诊断包。** 在「应用更新与诊断」可先预览经脱敏处理的本地诊断内容，再自愿通过系统保存对话框导出 ZIP。应用不会自动上传或分享。导出文件保留在你指定的位置，直到你删除；如需分享，请先检查预览并自行选择接收方。

## English

### Local storage and retention

| Data | Storage, retention, and deletion |
| --- | --- |
| Workspaces and settings | In the app user data directory, `settings.json` stores recent workspaces, trust decisions, and update preferences. `harness-config.json` stores overrides for the model, endpoint, budget, and other settings. Language and appearance preferences use local app storage. Settings persist until changed or cleared. Remove workspaces from the workspace list and use **Reset to defaults** in Settings to clear overrides. |
| Model credentials | When secure OS storage is available, the app encrypts credentials and stores the ciphertext in `credentials.enc.json`. Otherwise credentials live in app session memory until exit. Use the key and key-pool clearing controls in Settings to remove saved credentials. You manage any credentials you provide through environment variables or a trusted workspace's `.env`. |
| Tasks and changes | `history.sqlite` in the app user data directory stores workspace tasks, their state, events, and diffs. It normally keeps the most recent 50 finished sessions per workspace. **Clear history** removes finished or interrupted entries for the current workspace. Trajectories are kept separately under `trajectories/` by default. Project files, Git records, and existing `runs/` archives remain in their own locations. Delete those files separately if needed. |
| Budget, caches, and recovery | `budget.sqlite` tracks spending and budget limits and survives history clearing. Upgrade backups are kept under `upgrade-backups/`. Update downloads can be cached in the system's app cache. Quit the app before removing obsolete backups or caches. For a complete local reset, back up anything you want to keep, quit the app, and remove its user data and cache directories. Deleting the budget database removes the local spending ledger. |

App user data is kept in the operating system's per-user app data area, such as Application Support on macOS, AppData on Windows, or the XDG configuration directory on Linux. Exported diagnostics, repository files, and custom trajectory directories are managed by their creator.

### Network requests and recipients

- **No telemetry.** The desktop workspace includes no usage analytics service or automatic crash reporting.
- **Model services.** **Test connection** calls the selected service's `/models` endpoint and supplies credentials as required. When you start a task, your model provider or configured gateway receives the selected model, task prompt, relevant messages, and context selected for the task, such as file excerpts and tool results. Any sensitive information in that content reaches the recipient. The service's privacy policy and your account settings govern its logging, retention, and training use. Network commands you approve and external MCP services you configure can also send data to destinations you choose.
- **Updates.** Supported packages contact GitHub Releases at startup, periodically, and when you manually check. Requests fetch release listings, channel metadata, and eligible update assets. GitHub and its download service receive ordinary connection metadata such as your source network address and request headers, including a random identifier used for rollout cohorts. Update requests contain no model credentials, code, tasks, or conversations. Installation requires confirmation in the app.
- **Diagnostics.** In **Updates & Diagnostics**, you can preview the locally generated and redacted contents before choosing to save a ZIP through the system dialog. The app never automatically uploads or shares it. The exported archive stays where you saved it until you delete it. Review the preview and choose a recipient yourself if you decide to share it.

[桌面指南 / Desktop guide](desktop-guide.md) · [项目入口 / Project README](../README.md)
