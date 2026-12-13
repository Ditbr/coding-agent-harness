# 三分钟上手 / Three-minute quickstart

## 演示前准备 / Before you start

- 安装 Git，并确认 `git --version` 可用。Git 需要能读取示例仓库和生成差异，安装应用自身已带后端。选一个可用的 OpenAI 兼容模型网关，备好端点、模型名，及服务要求的凭据。 [桌面安装与验签](desktop-guide.md#下载与验签)
- Install Git and check `git --version`. Git is needed for repository diffs and undo. The app ships its own backend. Have an OpenAI-compatible endpoint, a model name, and any required credentials ready. [Installer downloads and verification](desktop-guide.md#下载与验签)

在新目录准备一个无机密的测试仓库。Windows 可使用 Git Bash。 / Create a disposable repository with no private data. On Windows, run the commands in Git Bash.

```bash
mkdir harness-setup harness-demo
cd harness-demo
git init
printf '# Demo\n' > README.md
git add README.md
git -c user.name='Demo' -c user.email='demo@example.invalid' commit -m 'Add demo README'
```

## 中文演示

| 时间 | 屏幕操作 |
| --- | --- |
| 0:00–0:45 | 下载并打开与系统和架构匹配的安装包。如果启动先提示选目录，选择你刚创建的空目录 `harness-setup` 并确认信任。在「快速开始」选择模型商、模型和预算上限，保留「危险命令执行前需要确认」。左下角可切换「中文」。 |
| 0:45–1:30 | 输入服务所需凭据，点击「测试连接」。显示成功后完成设置，选择刚建好的 `harness-demo`，在信任提示中确认这是自己的测试仓库。若已打开其他目录，用「切换工作区目录」。录制时跳过凭据输入画面。 |
| 1:30–3:00 | 在 Solve Studio 输入「仅用终端命令 `echo "Hello from Harness" >> README.md` 添加一行，不执行其他命令」，开始任务。在审批提示中核对命令和影响，点击「允许一次」。任务结束后打开「差异」，确认新增行。点击「一键撤销本次修改」，再看差异为空或运行 `git diff -- README.md` 确认。 |

## English demo

| Time | On-screen steps |
| --- | --- |
| 0:00–0:45 | Open the installer for your OS and architecture. If the app first asks for a folder, choose and trust the empty `harness-setup` folder you just created. In **Get started**, pick the provider, model, and spending limits. Keep **Confirm before dangerous commands** enabled. Use **EN** at the lower left to switch the interface to English. |
| 0:45–1:30 | Enter any credentials required by the provider and select **Test connection**. When it succeeds, finish setup and choose `harness-demo`. Confirm trust for your disposable repository. If another folder is open, use **Switch workspace**. Leave credential entry out of the recording. |
| 1:30–3:00 | In Solve Studio, enter “Use only the shell command `echo "Hello from Harness" >> README.md` to append one line.” Start the task. Review the command and its impact in the approval prompt, then select **Allow once**. Open **Diff** when the task finishes and find the added line. Select **Undo changes** and verify the diff is empty, or run `git diff -- README.md`. |

三分钟从 Git、模型服务和示例目录已就绪开始计时，下载与模型响应时间随网络和服务变化。 / The three-minute walkthrough assumes Git, a model service, and the sample repository are ready. Download and model response times depend on your connection and provider.

[桌面工作台指南 / Desktop guide](desktop-guide.md) · [隐私政策 / Privacy Policy](privacy-policy.md)
