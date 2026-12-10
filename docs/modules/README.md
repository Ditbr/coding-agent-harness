# Coding Agent Harness 模块化学习导航

这套课程面向希望系统读懂 Coding Agent Harness 源码与工程设计的学习者。从一次 `coding-harness solve` 调用出发，沿着配置、模型请求、工具执行、事件记录和补丁输出追踪数据，再看评测、MCP、CI 自愈与桌面工作台怎样复用同一套能力。学完后，你应能定位一项行为由哪个模块负责、通过哪个接口接入，以及用什么测试验证它。

## 分层依赖图

箭头从能力提供方指向使用方。图中保留主要的源码依赖与运行产物关系。01 的箭头表示 `config.py` 向底层提供配置契约。同一讲的 `__main__.py` 位于组装入口，会调用图中的多个模块。MCP 桥接工具层，CI 和桌面工作台则会组装自己的 Agent。三者可以按需独立学习。

```mermaid
flowchart TB
    subgraph foundation["基础设施"]
        m01["01 CLI 与配置"]
        m02["02 事件流与 JSONL 轨迹"]
        m03["03 LLM 网关与计费"]
        m05["05 执行运行时与沙箱池"]
    end
    subgraph engine["核心 Agent 引擎"]
        m04["04 上下文管理"]
        m07["07 RepoMap"]
        m06["06 ACI 工具与验证门禁"]
        m08["08 ReAct 控制器与只读 Explorer"]
    end
    subgraph applications["评测、协议、自愈与 UI"]
        m09["09 评测与补丁择优"]
        m10["10 MCP 双向协议"]
        m11["11 CI 自愈"]
        m12["12 看板与 Electron 工作台"]
    end

    m01 --> m03
    m01 --> m04
    m01 --> m05
    m02 --> m03
    m02 -->|"事件类型与轨迹"| m08
    m03 -->|"历史压缩所用的模型接口"| m04
    m03 -->|"模型调用"| m08
    m05 --> m07
    m05 -->|"命令与文件操作"| m06
    m07 -->|"按需仓库图"| m06
    m04 --> m08
    m06 --> m08
    m06 -->|"工具注册与桥接"| m10
    m08 -->|"运行结果与候选补丁"| m09
    m08 -->|"修复控制器"| m11
    m05 -->|"执行租约"| m11
    m08 -->|"桌面求解"| m12
    m10 -->|"桌面工具接入"| m12
    m02 -->|"轨迹产物"| m12
    m09 -->|"评测运行产物"| m12
```

## 12 讲课程表

代码规模按当前工作树的物理行数取近似值，包含空行和注释。01 统计表中列出的三个文件，02 至 11 统计对应 Python 模块，09 另计 `scripts/` 中的 Python 和 Shell 脚本。12 计入两个 Python 后端、看板 HTML/CSS/JS 和 Electron 主进程、预加载脚本及渲染器源码。测试、构建产物和依赖目录未计入。建议前置模块按学习顺序给出，可按图补读。

| 编号 | 文档名 | 核心源码路径 | 代码规模参考 | 一句话核心职责 | 建议前置模块 | 当前状态 |
| --- | --- | --- | --- | --- | --- | --- |
| 01 | [01-cli-and-config.md](01-cli-and-config.md) | `pyproject.toml`、`src/harness/config.py`、`src/harness/__main__.py` | 约 815 行 | 定义包入口与配置契约，把命令参数转换为运行时组件。 | 无 | 已编写 |
| 02 | [02-events.md](02-events.md) | `src/harness/events/` | 约 230 行 | 将结构化事件分发给订阅者并持久化为 JSONL 轨迹。 | 01 | 已编写 |
| 03 | [03-llm-client.md](03-llm-client.md) | `src/harness/llm/` | 约 410 行 | 封装兼容网关、工具调用协议、密钥池与缓存 Token 计费。 | 01、02 | 已编写 |
| 04 | [04-context.md](04-context.md) | `src/harness/context/` | 约 250 行 | 构造模型消息，维护全前缀缓存友好的历史，并在满足阈值与节流条件时压缩。 | 02、03 | 已编写 |
| 05 | [05-runtime-and-pool.md](05-runtime-and-pool.md) | `src/harness/runtime/` | 约 1,960 行 | 统一工作区执行接口，管理本地和 Docker 执行、隧道健康与异步沙箱租约。 | 01 | 已编写 |
| 06 | [06-tools-and-verification.md](06-tools-and-verification.md) | `src/harness/tools/` | 约 810 行 | 将工作区操作封装为结构化 ACI，并接入验证门禁。 | 02、05、07 | 已编写 |
| 07 | [07-repomap.md](07-repomap.md) | `src/harness/repomap/` | 约 220 行 | 用 Python AST 或 Tree-sitter 加个性化 PageRank 生成预算内的仓库符号图。 | 05 | 已编写 |
| 08 | [08-agent-and-explorer.md](08-agent-and-explorer.md) | `src/harness/agent/` | 约 630 行 | 驱动 ReAct 循环，处理预算和重复工具调用，并接入只读 Preflight Explorer。 | 02、03、04、05、06 | 已编写 |
| 09 | [09-eval-and-selector.md](09-eval-and-selector.md) | `src/harness/eval/`、`scripts/` | 约 940 行模块及 4,320 行脚本 | 执行零泄露任务投影、候选补丁清洗、多路择优与批跑。 | 05、08 | 已编写 |
| 10 | [10-mcp.md](10-mcp.md) | `src/harness/mcp/` | 约 1,280 行 | 实现 Stdio Client/Server，将本地工具导出并把外部工具桥接进注册表。 | 02、05、06 | 已编写 |
| 11 | [11-ci-healer.md](11-ci-healer.md) | `src/harness/ci/` | 约 1,870 行 | 从 GitHub Actions 失败输入推进修复、验证和 Draft PR 发布，并在入口执行 Webhook 验签与护栏。 | 05、06、08 | 已编写 |
| 12 | [12-dashboard-and-desktop.md](12-dashboard-and-desktop.md) | `src/harness/dashboard/`、`src/harness/desktop/`、`desktop/` | 约 5,350 行 Python 后端及看板、4,590 行 Electron 源码 | 读取评测轨迹生成看板与离线导出，并通过 Electron 提供交互式工作台。 | 02、08、09、10 | 已编写 |

## 与仓库其他文档配合阅读

| 文档 | 适合回答的问题 |
| --- | --- |
| [仓库 README](../../README.md) | 项目能做什么，如何安装、快速运行和定位主要成果？ |
| [学习笔记](../../learn.md) | 各周按什么顺序实施，哪些实验改变了下一步计划？ |
| [工程化深度学习手册](../coding-agent-study-guide.md) | SWE-bench、ACI、上下文工程和 RepoMap 的行业背景是什么？ |
| [架构与基准评测报告](../architecture-and-benchmark-report.md) | 系统设计和实验结果如何相互印证，消融、成本与性能数据怎样解释？ |
| [面试实证库](../interview-prep-evidence.md) | 怎样把设计取舍讲成带源码定位、对照实验与数据依据的回答？ |

按这套课程读具体接口与调用顺序，遇到陌生概念时翻学习手册，遇到参数取舍时查学习笔记和基准报告，需要复述工程决策时用面试实证库核对论点。

## 建议学习方法

1. **先看图。** 从 01 开始，先走通 `01 → 02 → 03 → 04` 的观测与模型链，再走 `05 → 07 → 06` 的执行与工具链，最后在 08 合流。按目标选读 09 至 12。
2. **读核心类型与流程。** 为每一讲记下输入、输出、资源的创建者与释放者。追一个具体值，例如 `--max-steps` 从解析到配置再到控制器的路径。
3. **跑单测或只读命令验证。** 先预测输出、退出码和资源行为，再对照结果及断言。沿用每讲给出的本地验证入口。
4. **做思考题。** 先用源码说清触发条件和边界，再展开参考思路。遇到反例时回到负责该行为的模块。
