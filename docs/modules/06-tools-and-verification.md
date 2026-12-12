# 06 · ACI 工具与验证门禁
[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

ACI（Agent-Computer Interface）把模型的结构化调用变成有边界的工作区操作。上游由 AgentController 提供工具名、实参和调用 ID，下游由 `SandboxRuntime` 负责文件、命令和 Git 工作区。按需 RepoMap 补足结构信息，事件层提供可记录的 `Observation`。启用 VerificationGate 后，工具层还负责判断当前工作区是否具备提交条件。[工具装配](../../src/harness/tools/aci.py) · [运行时接口](../../src/harness/runtime/base.py) · [控制器](../../src/harness/agent/controller.py)

建议先读 02 的事件、05 的运行时和 07 的 RepoMap。读完应能回答：模型怎样获知工具参数？搜索命中太多时会看到什么？哪种编辑会在写入前被拒绝？测试通过后继续改源码或清理附带文件，怎样影响 `finish`？

## 2. 文件地图

| 文件 | 行数约数 | 核心类型或函数 | 职责 |
| --- | ---: | --- | --- |
| [registry.py](../../src/harness/tools/registry.py) | 88 | `ToolSpec`、`ToolRegistry` | 声明工具、稳定导出 schema、按名分发并转换异常。 |
| [aci.py](../../src/harness/tools/aci.py) | 415 | `build_default_tool_registry()`、`_find_whitespace_tolerant_span()` | 装配默认与可选工具，提供面向模型的操作语义。 |
| [verification.py](../../src/harness/tools/verification.py) | 298 | `PatchChanges`、`patch_changes()`、`VerificationGate` | 识别工作区变更，记录测试证据并检查提交条件。 |
| [test_aci_tools.py](../../tests/test_aci_tools.py) | 116 | `TestACIToolsAndRuntime` | 覆盖阅读窗、搜索、编辑回执、路径边界、回滚和截断。 |
| [test_fix_regressions.py](../../tests/test_fix_regressions.py) | 701（选读） | `test_verified_source_survives_cleanup_of_existing_test_and_temporary_files` 等 | 覆盖证据作废、测试识别、定向清理和推理输入隔离。 |

## 3. 核心数据结构与接口契约

### 工具描述、分发和观察

`ToolSpec` 是 `@dataclass(frozen=True, slots=True)`。四个字段均为必填，冻结约束字段赋值，`parameters` 本身仍是字典。`ToolHandler` 定义为 `Callable[..., Observation]`。[注册表源码](../../src/harness/tools/registry.py)

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `name` | `str` | 模型调用的名称，同时是注册键。 |
| `description` | `str` | 模型可见的能力说明和使用纪律。 |
| `parameters` | `dict[str, Any]` | OpenAI 兼容函数的 JSON Schema 参数声明。 |
| `handler` | `ToolHandler` | 工作区操作入口，留在 Python 进程内。 |

| 注册表方法 | 接口行为 |
| --- | --- |
| `register(spec)` | 按名称插入，重复时抛 `ValueError`。 |
| `schemas()` | 按注册顺序调用 `to_openai_schema()`，输出外层 `type="function"`，内层 `function` 含 `name`、`description`、`parameters`。固定顺序有利于前缀缓存复用。 |
| `has(name)` | 查询该名称是否已注册。 |
| `select(*names)` | 按给定名称及顺序构造新注册表，复用已有 `ToolSpec`，名称缺失时抛 `KeyError`。 |
| `with_tool(spec)` | 按原顺序复制注册表，再追加一个工具。 |
| `execute(name, arguments, call_id="")` | 查名后执行 `spec.handler(**arguments)`，回填 `obs.call_id`。未知名称、`TypeError` 和其他 `Exception` 都转成错误观察。 |

`Observation` 必填 `tool`、`status`（`"ok"` 或 `"error"`）、`content`。其余字段为 `call_id=""`、`truncated=False`、`exit_code=None`、`metadata=dict()`（每个实例单独创建）。`to_dict()` 补充 `output_chars=len(content)`。控制器将文字作为工具消息回放，事件则保留完整观察字段。[观察类型](../../src/harness/events/schema.py) · [消息写回](../../src/harness/context/manager.py)

### 默认工具与开关

`build_default_tool_registry(runtime, *, enable_verification=False, enable_checkpoints=False, repo="", repo_map_query=None, repo_map_max_tokens=1500)` 返回一个新注册表。下表按实际注册顺序排列，必填字段与可选字段的默认值来自工具 schema。[工具装配](../../src/harness/tools/aci.py)

| 工具 | 注册条件 | 必填参数 | 可选参数及默认值 |
| --- | --- | --- | --- |
| `view_file` | 始终 | `path: string` | `start_line: integer = 1`、`end_line: integer = 250` |
| `search_code` | 始终 | `query: string` | `path: string = "."`、`file_glob: string = ""` |
| `edit_file` | 始终 | `path`、`old_str`、`new_str`，均为 string | — |
| `run_command` | 始终 | `command: string` | `timeout: integer`，最小值 `1`，默认取运行时配置中的整型 `cmd_timeout_seconds`，否则 `60` 秒 |
| `git_status_diff` | 始终 | — | `include_diff: boolean = True` |
| `finish` | 始终 | `summary: string` | — |
| `checkpoint` | `enable_checkpoints` 或启用验证 | `label: string` | — |
| `rollback` | 同上 | `label: string` | — |
| `run_test` | 启用验证 | `target: string` | `timeout: integer = 120` 秒 |
| `get_repo_map` | `repo_map_query is not None` | — | `focus_files: array[string] = []`、`query: string = ""`、`max_tokens: integer = 1500`（最小值 `1`） |

`get_repo_map()` 的 Python 参数 `focus_files` 默认是 `None`。它用 `PurePosixPath` 规范化焦点文件，拒绝绝对路径、含 `..` 的路径和 `.`。注册时的查询与本次查询以换行拼接，实际预算为 `min(max_tokens, repo_map_max_tokens)`，交给 `build_ranked_map()`。[工具装配](../../src/harness/tools/aci.py) · [RepoMap 源码](../../src/harness/repomap/mapper.py)

### 验证状态

`VerificationGate(runtime, repo)` 保存两个构造参数，立即调用 `runtime.checkpoint("baseline")`。它用 `reproductions: set[tuple[str, ...]]` 记录无源码差异时失败的测试目标元组，初始为空。用 `verified_patch: str | None` 记住一个已验证的源码 diff 摘要，初始为 `None`。检查点和证据各自保存，`rollback()` 委托运行时恢复工作区。[门禁源码](../../src/harness/tools/verification.py)

| `PatchChanges` 字段 | 默认值 | `patch_changes()` 的输出 |
| --- | --- | --- |
| `source` | `""` | 含源码路径的完整 diff 段按原序拼接。 |
| `source_paths` | 空集合 | 命中源码分类的路径。 |
| `non_source_paths` | 空集合 | 同一分类规则下其余路径。 |
| `existing_tests` | 空集合 | 非新增段里的测试路径，删除或重命名也可能命中。 |
| `new_artifacts` | 空集合 | 新增段里被识别为产物的路径。 |

## 4. 核心流程精讲

同一注册表中的 `edit_file`、`run_command`、`run_test` 和 `finish` 闭包或绑定方法共享门禁实例。运行时每次提供当前工作区 diff，门禁因此能识别通过 shell 发生的源码变化。[工具装配](../../src/harness/tools/aci.py) · [门禁源码](../../src/harness/tools/verification.py)

```mermaid
flowchart TB
    schema["ToolRegistry.schemas() 将有序工具声明交给模型"]
    dispatch["ToolRegistry.execute() 按名称调用 handler"]
    edit["edit_file 校验唯一匹配与 Python AST"]
    test["run_test 或可识别的 run_command"]
    finish["finish 调用 finish_issue()"]
    execute["读取测试前源码 diff，运行命令"]
    evidence{"退出码、输出和测试前后源码满足记证条件？"}
    bind["记录当前源码 diff 的 SHA-256"]
    checks{"补丁非空、清理完成、含源码且摘要一致？"}
    blocked["返回错误观察及下一步提示"]
    done["返回包含 finished=True 和 summary 的观察"]
    write["写入文件，源码编辑清空 verified_patch"]
    schema --> dispatch
    dispatch --> edit --> write
    dispatch --> test --> execute --> evidence
    evidence -->|"是"| bind
    evidence -->|"否"| none["返回本次测试结果，按条件保留或作废旧证据"]
    dispatch --> finish --> checks
    checks -->|"否"| blocked
    checks -->|"是"| done
```

上图的验证分支以启用门禁为前提。关闭时，`run_command` 直接委托运行时，`finish` 直接返回完成观察。启用时，门禁拒绝会把原因交给控制器继续回放，因此同一轮任务可清理或补测后重试。

## 5. 关键实现细节

### 分页读文件与聚合搜索

- **阅读窗按一基行号闭区间计算。** `view_file()` 先检查存在性，再用 `splitlines()` 拆分全文。空文件直接返回提示。非空文件取 `start=max(1, int(start_line))`，`requested_end=max(start, int(end_line))`，最后取 `end=min(total, requested_end, start + MAX_VIEW_LINES - 1)`，其中 `MAX_VIEW_LINES=300`。输出行形如 `L0001 | ...`。
- **翻页由参数决定。** 页尾提示从 `end + 1` 读到 `min(total, end + 250)`。过大的 `start_line` 不会回跳到文件末行，会得到空正文。单页上限是行数，长单行仍可产生较长的观察。
- **搜索返回命中行数和样例。** `search_code()` 拒绝空白查询，向 runtime 传入 `MAX_SEARCH_MATCHES=40`。共享的 `search_files()` 按行执行正则搜索，正则编译失败时按字面量搜索。每行最多计一次。非空 glob 匹配完整相对路径或文件名，摘录会去掉行首尾空白并截到 160 字符。
- **总数超过 40 时改回文件计数。** `0` 命中返回正常空结果，`1–40` 命中按文件输出每个样例。超过 `40` 时返回总命中数、文件数和按命中数降序的前 `25` 个文件，置 `truncated=True`。缩窄 `query`、`path` 或 `file_glob` 才能重新获得具体行号。[ACI 源码](../../src/harness/tools/aci.py) · [共享搜索实现](../../src/harness/runtime/search.py)

### 唯一匹配编辑与写入前校验

1. `edit_file()` 要求文件存在且 `old_str` 非空。第一级用 `original.count(old_str)` 检测精确子串。计数为 `1` 时只替换一次。多次命中立即给出候选行号，要求补充上下文。
2. 精确匹配为 `0` 时，`_find_whitespace_tolerant_span()` 才逐行比较连续块。它用 `rstrip()` 消除行尾差异，保留前导缩进。命中多处同样拒绝。唯一命中时替换整块，若替换文本非空、末尾无换行且原块末行带 `\n`，则为替换末行补换行。
3. 两级均找不到时，提示先用 `view_file`。当前 `edit_feedback=True`，以目标首个非空行比较各行去首尾空白后的文本，`SequenceMatcher.ratio() >= 0.65` 的候选最多提示 `3` 个行号。候选仅用于定位。
4. `updated == original` 时拒绝空操作。路径以 `.py` 结尾时，用 `ast.parse(updated, filename=path)` 校验整份新文本，`SyntaxError` 时直接返回错误。成功才调用 `runtime.write_file()`，启用门禁时再调用 `record_edit(path)`，最后返回变更处附近的带行号预览。[ACI 源码](../../src/harness/tools/aci.py)

模块头注释仍写 150 行和三级容错。实际阅读上限是 300 行，只有两级匹配，第三步是语法检查。以下细节会直接影响替换结果。

- 精确匹配允许行内子串，保留子串外的所有字符。比如 `"aaa".count("aa") == 1`，会替换最左侧一次。多命中诊断用 `find` 从上个起点加一继续找，可能报告重叠位置或重复行号。
- 容错匹配用原文的 `splitlines(keepends=True)` 和目标的 `splitlines()` 滑窗比较，允许重叠窗口。空白行经 `rstrip()` 变为空串，非空行的缩进和行内空格仍须一致。若精确命中一次，即使还有另一处仅差行尾空白也不会进入此级。容错级以空串替换会连同行尾删除整块，精确级只删除命中的字符。
- 成功预览从变更起行前 5 行到起行加 `max(1, len(new_str.splitlines())) + 5`，按新文件边界裁剪。相似行提示按相似度、行号的二元组降序排列，永远不会触发写入。

### 命令超时与输出截断

`run_command()` 要求 `type(timeout) is int` 且 `timeout > 0`，布尔值也会被拒绝。调用者在仓库根目录发起无状态 shell 命令，退出码为 `0` 时观察状态为 `ok`。回执有退出码、耗时和运行时超时标记，空输出用 `(no output)`。工具描述要求前台执行测试，用 `-x` 定位首错，并验证直接受影响的完整模块。[工具定义](../../src/harness/tools/aci.py)

| 输出通道 | 限制与回执 |
| --- | --- |
| `run_command` 的 stdout、stderr | 本地与 Docker 运行时默认给 stdout `8000` 字符，stderr 取 `max(1000, max_output_chars // 2)`。任一路截断会传给 `Observation.truncated`。合并时 stderr 带 `[stderr]` 标记。 |
| `git_status_diff` | 固定执行 `git status -s`，超时 `20` 秒。只读状态命令的 stdout，即使返回非零且 stdout 为空也可能显示 clean。默认另取 `runtime.git_diff()`，按 `6000` 字符截取首尾，仅此截断设置观察标志。 |
| `truncate_head_tail()` | 默认保留预算的 `30%` 开头和其余尾部，插入标明省略量的提示。完整回执长度包含这条提示。 |

[运行时输出契约](../../src/harness/runtime/base.py) · [本地实现](../../src/harness/runtime/local.py) · [Docker 实现](../../src/harness/runtime/docker.py)

### 测试识别与源码证据

`run_test(target, timeout=120)` 接受存在的仓库相对 Python 文件，要求完整匹配 `[\w./-]+\.py`，拒绝以 `/` 或 `-` 开头的输入和独立的 `..` 分量，随后去掉一次 `./` 再检查存在性。不能传 pytest 的 `::` 节点。此处理器没有 `run_command` 的正整数超时校验。常规项目运行 `python -m pytest -q` 加目标。若 `repo == "django/django"` 且目标在 `tests/` 下，则用 `python tests/runtests.py` 加点分选择器。若 `repo == "sympy/sympy"`，则用 `python bin/test` 加目标。命令用 `shlex.join()` 构造。

`run_command()` 经 `_test_selection()` 切分 shell 命令，检查真实命令位置，识别 pytest、Django runner、`python -m unittest`、SymPy 的 `bin/test` 或 `python -c` 中的 `sympy.test()` 等。遇到可掩盖退出状态的 `||`、后台 `&` 等情形时，命令仍执行，观察元数据为空。识别时允许有限的输出过滤器，管道的真实退出状态依赖运行时的 `pipefail` 配置。

| 识别阶段 | 精确边界 |
| --- | --- |
| 分词 | 反斜杠续行先换成空格，POSIX `shlex` 处理引号。遇到 here-document、here-string 或引号解析失败，整条放弃识别。常见重定向会跳过目标，前置独立的 `0/1/2` 也被移除。逐段跳过前导变量赋值，`env pytest` 和 `echo pytest` 不匹配。 |
| 入口 | 取程序基名识别 `pytest`、`py.test`、`runtests.py`。另接受移去前缀 `/testbed/`、`./` 后等于 `bin/test` 的路径。Python 可带主版本和一次小版本，跳过 `-b -bb -B -u -Werror` 后接受上述脚本、`-m pytest`、`-m unittest`。对 `-c` 只找 AST 中首个直接形如 `sympy.test(...)` 的调用，只取字符串常量位置实参，不验证分支是否执行。 |
| 后续命令 | 从首个识别的 runner 起，任一 `||` 或后台 `&` 均否决。紧接 runner 的 `;` 要求下一段恰为 `echo exit=$?`。所有后续段必须非空，且为该回显或基名属于 `cat/grep/head/sed/tail` 的命令。因此 `pytest -q \| tail` 可识别，`pytest ; tail`、`pytest && pytest` 和末尾单独的分号均不行。 |
| 目标 | 跳过 `discover` 和以短横线开头的参数，遇到 `TEST_SELECTION_OPTIONS` 中的独立选项（如 `-k`、`-m`、`--tb`）再跳过下一项。保留其余参数的顺序。`()` 仍执行证据判定，只有 `None` 绕过。复现按元组相等判断，过滤条件不同也可能共用一个键。 |

| `_execute_test()` 判定 | 证据状态 |
| --- | --- |
| 未超时，输出命中 `TEST_FAILURE` | `test_result="failed"`。测试前无源码差异时记录复现目标。若测试的是当前已验证摘要，则清空该摘要。 |
| 未超时、退出码为 `0`、无失败信号，并有正数通过计数，或 unittest 的正数运行计数与有效 `OK` | `test_result="passed"`。只有测试前源码 diff 非空且测试后与测试前相同，才保存 `patch_digest(source)`。unittest 分支只排除整行恰为 `OK (skipped=N)` 且 N 等于 `Ran` 计数的格式。 |
| 超时或信号不足 | `test_result="inconclusive"`，不更新成功证据。 |

`TEST_FAILURE` 忽略大小写，检查行首失败、错误、Traceback、非零 `exit=` 等标记和正数 failed/error 计数，优先于通过信号。非零退出码但无失败标记时仍为 `inconclusive`，不会清除旧摘要。通过分支要求正数 `N passed` 或 `Ran N test(s)` 配合独立的 `OK` 行（可带括号）。匹配对象为运行时截断后的 `combined_output`。

识别到测试时，元数据包含 `test=True`、`test_result`、`targets` 和 `baseline_reproduction`。`run_test` 还返回 `target`。观察状态取退出码，验证结果取这里的组合判定。复现信息供追踪，`finish_issue()` 没有复现前置条件。[门禁源码](../../src/harness/tools/verification.py)

### 变更分类与清理顺序

`patch_changes()` 按 `diff --git` 分段，用 hunk 前的文件头识别路径和新增状态。新增依据是 `new file mode` 或 `--- /dev/null`。优先取 `---`、`+++` 和重命名两端，缺失时回退到 `diff --git` 文件头。跨类别重命名可同时进入两类路径集，只要一端是源码，整段就参与摘要。路径分类依据如下。[门禁源码](../../src/harness/tools/verification.py)

| 分类 | 规则 |
| --- | --- |
| 测试 | 父目录含 `test`、`tests`、`testing`，文件名为 `conftest.py`、`test.py`，或 stem 以 `test_` 开头、以 `_test` 结尾。 |
| 产物 | 路径分量命中 `changelog`、`changes`、`news`、`newsfragments`，stem 是 `changelog`，或文件名匹配 `TEMPORARY_FILE`。后者识别可选下划线开头的 `repro`、`reproduce`、`scratch`、`tmp`、`debug`、`verify`，后接分隔符、数字或结束。产物分类忽略大小写。 |
| 源码 | 后缀属于 `.py`、`.pyi`、`.pyx`、`.pxd`、`.c`、`.cc`、`.cpp`、`.h`、`.hpp`，通过测试和产物排除规则，且父目录不在 `NON_SOURCE_DIRS` 的范围内（含 `benchmarks`、`docs`、`examples`）。 |

1. `finish_issue()` 先拒绝空白补丁。
2. 若有既有测试变更或新增产物，返回定向清理提示。既有测试提示用 `git restore --staged --worktree --` 恢复，新产物提示用 `git rm --cached --ignore-unmatch --` 和 `rm -f --` 移除。路径先排序再用 `shlex.join()` 引用，门禁只生成提示。
3. 清理通过后要求存在源码段，再比较 `verified_patch` 与 `patch_digest(changes.source)`。`patch_digest()` 对 UTF-8 编码后的完整源码 diff 文本取 SHA-256 十六进制摘要。
4. 摘要匹配时 `finish_issue()` 返回空字符串，`finish()` 交回 `metadata={"finished": True, "summary": summary}`。

## 6. 与项目实验和演进的关联

- **SWE-agent 的 ACI 思想。** 把高频操作设计成模型容易正确调用的接口。这里的对应实现是阅读窗、聚合搜索、唯一片段替换与语法校验。无状态命令提供通用操作入口，工具回执附行号、诊断或截断信息，模型可据此直接发起下一次调用。[工程化深度学习手册](../coding-agent-study-guide.md) · [学习笔记](../../learn.md)
- **FIX-016 的阅读窗扩展。** 台账把 300 行窗口与提示词纪律、上下文修复及软循环恢复一起部署。两组运行记录了零空补丁、零循环熔断。这个结果对应组合改动，无法单独量化窗口贡献。[FIX-016](../../fix.md#fix-016)
- **FIX-017 在加载入口隔离评分材料。** 推理批跑改用独立的 `AgentTask` 投影，只传实例 ID、仓库、基线提交、公开问题描述和镜像。评分专用字段留在独立评分链路。清理名单由当前工作区 diff 推出，合成回归夹具检查工具 schema、模型消息和轨迹的输入边界。[FIX-017](../../fix.md#fix-017) · [架构与基准评测报告](../architecture-and-benchmark-report.md)
- **FIX-018 把证据绑定到源码范围。** 完整 diff 取摘要时，恢复测试文件也会改变摘要，导致连续两次提交被拒。按源码段绑定后，清理测试和新产物可以复用证据，继续修改源码仍需重测。[FIX-018](../../fix.md#fix-018) · [学习笔记](../../learn.md)
- **FIX-033 收紧测试范围。** Week 4 V0.3 在旧 26 题同题集上记录 `run_command` 累计耗时从 `3,207.7s` 降到 `1,799.4s`，下降 `43.9%`。该口径对应版本实测。单条命令的统一硬上限仍在台账中追踪。[FIX-033](../week3-fix.md#fix-033) · [FIX-041](../week4-fix.md#fix-041)

## 7. 关键设计取舍与常见坑

- **Schema 与执行各有职责。** `parameters` 描述模型契约，`execute()` 直接传递关键字实参。运行时合法性由 handler 检查。例如 `view_file()` 会把行号交给 `int()`，`run_command()` 则明确拒绝浮点数、字符串和布尔值。
- **匹配唯一性按实际算法判断。** 第一级按 Python `str.count()` 的非重叠计数。两级都失败时相似行提示仅用于重新取样。加入足够的相邻代码、保留缩进，可以减少误匹配与返工。
- **AST 校验覆盖整份候选 Python 文本。** 文件中原有的语法错误也可能阻止本次写入。错误回执中的 `rolled back` 来自写入前拒绝。非 `.py` 文件的通用成功回执也写了 `AST check passed`，实际校验条件仍以路径后缀为准。
- **退出码、日志和覆盖范围要一起读。** 退出码为零仍可能只有跳过结果，日志过长也可能把成功标记截掉。门禁通过表明可识别测试对当前源码差异留下证据，覆盖程度取决于测试实际执行的范围。独立 Verifier 和官方评分会重新检查。
- **清理规则有明确边界。** 新增普通测试不会进入 `existing_tests`，也不能单独满足源码要求。只有运行时 diff 中可见的新增路径才有机会命中 `new_artifacts`。需要精确区分 `finish_issue()` 的启发式分类与调用方后续的补丁清洗。
- **工作区回滚和验证证据采用不同状态。** `record_edit()` 遇到源码编辑会立即清掉摘要。通过 shell 变更源码则在最终 diff 比较中暴露。恢复到某份已测源码能否复用证据，还取决于摘要是否仍被保留。
- **观察预算与实际交付是两条路径。** `git_status_diff` 中的 6000 字符只影响模型回执。门禁和控制器在各自的检查或导出点重新获取运行时 diff。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [registry.py](../../src/harness/tools/registry.py) 的 `ToolSpec.to_openai_schema()` → `ToolRegistry.execute()` | 哪些字段跨模型边界，哪些异常成为观察？ |
| 2 | [aci.py](../../src/harness/tools/aci.py) 的 `build_default_tool_registry()` → `view_file` → `search_code` → `edit_file` | 哪些限制发生在运行时调用前，哪些只影响回执？ |
| 3 | [verification.py](../../src/harness/tools/verification.py) 的 `patch_changes()` → `_execute_test()` → `finish_issue()` | 证据何时绑定源码，清理哪个字段能保留证据？ |
| 4 | [test_aci_tools.py](../../tests/test_aci_tools.py) 的 `test_edit_file_level2_whitespace_and_ast_guardrail`，再读 [test_fix_regressions.py](../../tests/test_fix_regressions.py) 的 `test_verified_source_survives_cleanup_of_existing_test_and_temporary_files` | 从断言核对拒绝写入和清理后可提交的条件。 |

从仓库根目录运行。第一段使用内存夹具验证分页、搜索聚合、AST 拦截、容错匹配和命令识别。`test_edit_file_level2_whitespace_and_ast_guardrail` 中的目标省略行尾空格，也没有末尾换行，仍是原行的精确子串。下例特意在 `old_str` 末尾保留换行，迫使精确匹配失败，再断言整行替换和多处拒绝。第二段只运行使用 mock 工作区和合成 diff 的门禁回归。两段均无需模型凭据、Docker 或网络服务。ACI 测试类的 `setUp()` 会初始化并提交临时 Git 仓库，因此这里用内存夹具复验对应行为。

```bash
.venv/bin/python -B - <<'PY'
from unittest.mock import Mock

from harness.runtime.search import search_files
from harness.tools.aci import build_default_tool_registry

runtime = Mock()
runtime.read_file.return_value = "value = 1\n" * 301
runtime.search.side_effect = lambda query, path, glob, limit: search_files(
    query, glob, ["sample.py"], runtime.read_file, limit
)
tools = build_default_tool_registry(runtime)
page = tools.execute("view_file", {"path": "sample.py", "end_line": 999})
assert "L0300 | value = 1" in page.content and "start_line=301" in page.content
search = tools.execute("search_code", {"query": "value", "file_glob": "*.py"})
assert search.truncated and "sample.py (301 matches)" in search.content
runtime.read_file.return_value = "value = 1\n"
bad = tools.execute("edit_file", {"path": "sample.py", "old_str": "1", "new_str": "("})
assert bad.status == "error" and "SyntaxError" in bad.content
runtime.write_file.assert_not_called()
runtime.read_file.return_value = "x = 1  \ny = 2\n"
edit = {"path": "sample.py", "old_str": "x = 1\n", "new_str": "x = 3"}
assert tools.execute("edit_file", edit).status == "ok"
runtime.write_file.assert_called_once_with("sample.py", "x = 3\ny = 2\n")
runtime.read_file.return_value = "x = 1  \nx = 1\t\n"
assert tools.execute("edit_file", edit).status == "error"
assert runtime.write_file.call_count == 1

from harness.tools.verification import _test_selection
assert _test_selection("pytest -k unit | tail") == ()
assert _test_selection("python3 -B -m pytest a.py; echo exit=$?") == ("a.py",)
assert _test_selection("pytest || true") is None
assert _test_selection("pytest; tail") is None
print("ACI checks passed")
PY

.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_fix_regressions.py -q -k 'verification_evidence_is_invalidated or guardrail or run_command_records_reproduction or verified_source_survives_cleanup'
```

## 9. 思考题

1. 一个查询恰好命中 40 行，再多命中 1 行，两次结果分别包含什么？如何拿到第 41 行所在文件的具体代码？

   <details>
   <summary>参考思路</summary>

   正好 40 行会分文件输出行号和摘录。41 行触发文件计数模式，只列前 25 个文件。可先缩窄目录或 glob，再用更具体的 query 定位，拿到行号后调用 `view_file`。

   </details>

2. 唯一的 `old_str` 因行尾空格差异无法精确匹配。若 `new_str` 会让另一段 Python 代码出现语法错误，工作区和验证状态怎样变化？

   <details>
   <summary>参考思路</summary>

   容错块匹配有唯一命中时会构造新文本。整文件 `ast.parse()` 发现错误就返回观察，`runtime.write_file()` 和 `record_edit()` 均未执行。

   </details>

3. 源码、既有测试和 `repro.py` 都出现在 diff 中，当前测试已经留下成功证据。何时需要重跑？

   <details>
   <summary>参考思路</summary>

   若 `repro.py` 是新增产物，先恢复既有测试并删除它。源码 diff 摘要相同且证据仍保留时可再次提交。若清理期间也改变了源码段，或一次新的源码编辑已清空摘要，则应针对当前源码重新验证。

   </details>

上一讲：[05 · 执行运行时与沙箱池](05-runtime-and-pool.md) / 下一讲：[07 · RepoMap 仓库图](07-repomap.md)
