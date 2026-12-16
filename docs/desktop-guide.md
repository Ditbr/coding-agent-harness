# 独立桌面工作台

Coding Agent Harness 的正式桌面包内置 Electron 与对应系统、架构的 Harness 后端。安装后，应用启动并管理内嵌后端，打开陌生目录时可先进入受限浏览。使用 Git 差异和撤销请预装 Git，运行模型任务需准备兼容的模型服务。 [三分钟上手 / Three-minute quickstart](quickstart-3min.md)

## 下载与验签

在 [GitHub Releases](https://github.com/Ditbr/coding-agent-harness/releases) 选择已有公开资产的版本。页面上的 **Pre-release** 是 Public Beta，**Latest** 是稳定渠道。查看该版本的更新说明，下载匹配架构的安装器和同一发行的 `SHA256SUMS.txt`。下表中的 `<版本>` 为文件名中的版本号，例如 `1.3.0`，公测带 `-beta.N`。

| 系统 | 架构 | 安装资产 | 平台校验 |
| --- | --- | --- | --- |
| macOS | Apple Silicon arm64 | `Coding-Agent-Harness-<版本>-arm64.dmg` | Developer ID 签名与 Apple 公证票据 |
| macOS | Intel x64 | `Coding-Agent-Harness-<版本>-x64.dmg` | Developer ID 签名与 Apple 公证票据 |
| Windows | x64 | `Coding-Agent-Harness-<版本>-x64.exe` | NSIS 安装器 Authenticode 签名与时间戳 |
| Linux | x64 | `Coding-Agent-Harness-<版本>-x86_64.AppImage` 或 `Coding-Agent-Harness-<版本>-amd64.deb` | 同版 SHA-256 清单；不可变发行也可用 GitHub 发行证明校验 |

清单逐项列出原生安装包、更新 ZIP、区块映射、更新清单和 `THIRD_PARTY_NOTICES.txt` 的摘要。只下载单个包时，计算该文件的摘要并与清单中**同名条目**逐字核对。下载完整资产时，在其目录运行支持逐项验证的命令。确认校验通过后再安装。

**macOS** 使用所下载的架构文件名。装载磁盘映像并将应用拖到“应用程序”后，校验应用签名及 Gatekeeper 评估。 `xcrun stapler` 需要 Xcode 命令行工具。

```bash
dmg='Coding-Agent-Harness-1.3.0-arm64.dmg'
shasum -a 256 "$dmg"
codesign --verify --strict --verbose=2 "$dmg"
xcrun stapler validate "$dmg"
codesign --verify --deep --strict --verbose=2 '/Applications/Coding Agent Harness.app'
spctl --assess --type execute --verbose=2 '/Applications/Coding Agent Harness.app'
```

完整目录使用 `shasum -a 256 -c SHA256SUMS.txt`。官方更新用的 macOS ZIP 也带各自架构名。

**Windows PowerShell** 核对签名状态为 `Valid`，并与发行说明中的发布者一致。

```powershell
$installer = '.\Coding-Agent-Harness-1.3.0-x64.exe'
Get-FileHash -Algorithm SHA256 -Path $installer
Get-AuthenticodeSignature -FilePath $installer |
  Format-List Status, SignerCertificate, TimeStamperCertificate
```

**Linux** 用同版清单验证后运行 AppImage 或用 Debian 系包管理器安装。

```bash
sha256sum Coding-Agent-Harness-1.3.0-x86_64.AppImage
sha256sum Coding-Agent-Harness-1.3.0-amd64.deb
sha256sum -c SHA256SUMS.txt   # 下载完整资产时
```

AppImage 可用 `chmod +x` 赋予执行权限；Debian 系发行版可用 `sudo apt install ./Coding-Agent-Harness-1.3.0-amd64.deb`。下载不可变发行资产时，还可用 `gh release verify-asset <标签> <文件> --repo Ditbr/coding-agent-harness` 验证发行证明。 [GitHub 发行证明](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases)

## 未签名预览构建 / Unsigned preview builds

在 GitHub Actions 手动运行 **Desktop unsigned preview**，完成后下载 `desktop-unsigned-preview-<运行编号>`。勾选 `create_draft_release` 可另建标记为 **Unsigned Preview** 的预发布草稿。预览版未经 Apple 公证，未作 Windows Authenticode 签名，应用内自动更新已禁用。更新预览版时请手动下载并校验新安装包。

Run **Desktop unsigned preview** manually in GitHub Actions and download `desktop-unsigned-preview-<run_number>` from the completed run. Enable `create_draft_release` to also create an **Unsigned Preview** prerelease draft. Preview builds have no Apple notarization or Windows Authenticode signing. In-app automatic updates are disabled. Download and verify each new preview manually.

安装前从同一次运行下载 `SHA256SUMS.txt`，将所选安装包的 SHA-256 与清单中的同名条目核对。完整下载时，在解压目录运行 `shasum -a 256 -c SHA256SUMS.txt`（macOS）或 `sha256sum -c SHA256SUMS.txt`（Linux）。

Before installation, compare the package's SHA-256 with its entry in `SHA256SUMS.txt` from the same run. For a complete bundle, run `shasum -a 256 -c SHA256SUMS.txt` on macOS or `sha256sum -c SHA256SUMS.txt` on Linux from the extracted directory.

| 平台 / Platform | 单文件校验 / Single-file check | 首次打开 / First launch |
| --- | --- | --- |
| macOS | `shasum -a 256 <file>` | 若 Gatekeeper 拦截，确认来源后在「系统设置 → 隐私与安全性」选择「仍要打开」。 If Gatekeeper blocks the app, confirm the source and choose **Open Anyway** in **System Settings → Privacy & Security**. [Apple Support](https://support.apple.com/guide/mac-help/open-a-mac-app-from-an-unknown-developer-mh40616/mac) |
| Windows | `Get-FileHash -Algorithm SHA256 -LiteralPath <file>` | 若 SmartScreen 提示，确认来源且系统策略允许时选择「更多信息 → 仍要运行」。 If SmartScreen warns, confirm the source and choose **More info → Run anyway** when policy allows. [Microsoft Learn](https://learn.microsoft.com/en-us/windows/security/operating-system-security/virus-and-threat-protection/microsoft-defender-smartscreen/) |
| Linux | `sha256sum <file>` | 运行前用 `chmod +x <AppImage>` 赋予执行权限，或用 `sudo apt install ./<file>.deb` 安装。 Make the AppImage executable with `chmod +x <AppImage>` or install the Debian package with `sudo apt install ./<file>.deb`. |

## 首次启动与日常使用

在「快速开始」配置模型与预算、测试连接，再选一个目录。信任你管理的仓库后，可用 Git 差异、任务修改与撤销。受限模式保留文件浏览。打包版使用安装目录内的后端。内嵌后端异常时，可用同版本已验签安装包修复。左下角可实时切换 `中文` / `EN`。

| 工作台 | 使用方式 |
| --- | --- |
| Solve Studio | 输入任务，检查审批提示，查看实时事件、费用和 Git Diff。任务结束且工作区无后续漂移时，可一键撤销该任务的修改。 |
| Dashboard | 浏览当前工作区 `runs/` 中已有的归档、汇总、对比和轨迹。 |
| MCP Hub | 选择可信的 `.mcp.json`，查看外部工具，或生成客户端配置。 |
| Sandbox Pool | 源码环境已安装 Docker extra 并配置 Docker 时，可查看受管容器和健康状态，预览及执行回收。 |

在 Settings 可测试网关的 `/models`，调整模型、预算、采样和执行参数。系统安全存储可用时，密钥加密保存；否则仅在本次应用会话内使用。可信目录可读取工作区 `.env`，启动环境中的同名变量优先。后端在回环动态端口监听，并用每次启动生成的会话令牌保护工作台 API。

## 历史恢复与回退

安装更新前结束运行中的任务并保存草稿。应用会在先行关闭后端后保存历史、预算等本地数据至用户数据目录的 `upgrade-backups/`。如果升级失败，先退出应用，将当前用户数据与升级备份分别拷贝保全，保留数据库及其附带的 WAL 文件。

从 [历史发行与恢复包入口](https://github.com/Ditbr/coding-agent-harness/releases) 打开上一已签核的公开发行页，选择同系统、同架构的安装包，按该发行页的同版清单与平台签名验证后再安装。历史发行列表只列出已发布的版本。通过 AppImage 更新时本机升级备份也可能包含 `previous.AppImage`。检查历史、预算对账提示、工作区和 Git 状态，再恢复工作。遇到预算对账或迁移错误时可先使用受限浏览，保全备份并在需要时查看本地诊断预览。

在「应用更新与诊断」可切换稳定与公测渠道、查看更新状态、预览诊断包并按需保存。更新安装需要确认。Debian 包从发行页手动更新。 [隐私政策 / Privacy Policy](privacy-policy.md) · [第三方声明](../THIRD_PARTY_NOTICES.txt) · [发布签核与异常处理](release-signoff-template.md)

## 源码开发

开发环境需要 Python 3.11+ 和 Node.js 22.12+，命令从仓库根目录执行。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
npm --prefix desktop ci
npm --prefix desktop start
npm --prefix desktop test
```

Windows 将 `.venv/bin/python` 换成 `.\.venv\Scripts\python.exe`。开发版按 `HARNESS_BIN`、已保存的启动器、`PATH` 和可信目录的虚拟环境定位 CLI。用 `coding-harness desktop serve --repo . --print-ready-json` 可单独调试后端。可选的 Docker SDK 与 RepoMap 依赖用 Python extras 在源码环境安装。 [依赖配置](../pyproject.toml)
