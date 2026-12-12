# 07 · RepoMap 仓库图
[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

`RepoMapper` 把一个 Python 仓库压缩成预算内的符号骨架，展示类与函数签名。排名路径读取并遍历函数体，用标识符估计文件之间的引用强度。边和权重只参与排序，输出中没有调用关系清单。上游是第 05 讲的 `SandboxRuntime`：`list_files()`、`read_file()` 和 `python_sources()` 提供全部输入。下游有五类消费者：CLI `repomap` 命令、`solve --with-repomap` 的静态注入、`solve --with-repomap-tool` 注册的 ACI 工具 `get_repo_map`，以及只读 Explorer 和独立装配工具的 MCP Server。[RepoMap 源码](../../src/harness/repomap/mapper.py) · [运行时接口](../../src/harness/runtime/base.py) · [工具装配](../../src/harness/tools/aci.py)

建议前置为第 05 讲（运行时文件接口）；第 06 讲会用到本讲的 `get_repo_map` 契约。读完本讲，应能回答：

- `build_map` 与 `build_ranked_map` 在符号内容、排序依据和截断粒度上各有什么不同？
- `query` 和 `focus_files` 怎样进入个性化 PageRank，为何优先尝试焦点文件仍可能看不到它？
- 指纹缓存何时命中？为什么文件的 mtime 和大小被还原后仍能发现内容变化？
- 静态 RepoMap 为什么在 Week 2 把 17/30 拖到 12/30，按需工具的结果能否与它直接比较？

## 2. 文件地图

| 文件 | 行数约数 | 核心类型或函数 | 职责 |
| --- | ---: | --- | --- |
| [repomap/__init__.py](../../src/harness/repomap/__init__.py) | 5 | `RepoMapper` 导出 | 包入口，`__all__ = ["RepoMapper"]`。 |
| [repomap/mapper.py](../../src/harness/repomap/mapper.py) | 219 | `RepoMapper`、`_PythonFileIndex`、`_RankedIndex` | AST 骨架、Tree-sitter 索引、引用图、PageRank 排名与预算输出。 |
| [test_performance_optimizations.py](../../tests/test_performance_optimizations.py) | 237（选读） | `test_ranked_map_reuses_unchanged_index_and_rebuilds_after_edits` | 断言缓存复用、内容变更重解析、增删文件后的图重建。 |
| [test_fix_regressions.py](../../tests/test_fix_regressions.py) | 701（选读） | `test_ranked_map_follows_symbol_references` | 断言引用跟随排名、预算上限和 `get_repo_map` 端到端观察。 |
| [test_cli.py](../../tests/test_cli.py) | 652（选读） | `test_cli_repomap_uses_ranked_map_with_query_and_focus` | 在临时 Git 仓库中验证 CLI 排名路径。 |

排名路径的第三方依赖来自 `pyproject.toml` 的 `repomap` 可选组：`tree-sitter>=0.23.0`、`tree-sitter-python>=0.23.0`、`networkx>=3.3`、`scipy>=1.11`。基础安装零必选依赖，AST 路径只用标准库。[打包配置](../../pyproject.toml)

## 3. 核心数据结构与接口契约

两个内部数据类都是 `@dataclass(slots=True)`，字段全部必填。[源码](../../src/harness/repomap/mapper.py)

| `_PythonFileIndex` 字段 | 类型 | 含义 |
| --- | --- | --- |
| `path` | `str` | 工作区相对路径。 |
| `fingerprint` | `bytes` | 源码 UTF-8 编码的 SHA-256 `digest()`。 |
| `symbols` | `list[tuple[str, str]]` | `(符号名, 带行号签名)` 列表。 |
| `references` | `Counter[str]` | 文件内标识符出现次数。 |

| `_RankedIndex` 字段 | 类型 | 含义 |
| --- | --- | --- |
| `files` | `list[_PythonFileIndex]` | 按 `python_sources()` 产出顺序保存的逐文件索引。 |
| `definitions` | `dict[str, list[tuple[str, str]]]` | 路径到符号列表。 |
| `graph` | `nx.DiGraph` | 文件级引用图，边带 `weight` 属性。 |
| `minimum_block` | `int` | 全仓最短"路径 + 签名 + 3"的长度，无符号时为 `0`。 |

| `RepoMapper` 方法 | 签名与默认值 | 契约 |
| --- | --- | --- |
| `__init__` | `runtime: SandboxRuntime` | 保存运行时，`_ranked_index` 初始为 `None`。 |
| `build_map` | `focus_files=None, max_tokens=1500` | 标准库 AST 骨架，焦点文件优先、浅路径优先，整块截断。 |
| `build_ranked_map` | `query="", focus_files=None, max_tokens=1500` | Tree-sitter + 个性化 PageRank；显式导入失败抛 `RuntimeError`。 |
| `_get_ranked_index` | `parser: Parser, graph: nx.DiGraph` | 指纹缓存与图重建，返回 `_RankedIndex`。 |
| `_index_python` | `root: Node`（静态方法） | 单文件 Tree-sitter 遍历，返回 `(symbols, references)`。 |
| `_extract_python_skeleton` | `rel_path: str` | 单文件 AST 骨架，读取或解析失败返回 `""`。 |

输入契约来自运行时：基类 `python_sources()` 遍历 `list_files(".")` 筛选 `.py`，跳过 `OSError` 和 `UnicodeError`；`DockerSandboxRuntime` 覆盖此方法，用一次容器内脚本按 `git ls-files` 批读已跟踪的 Python 源码，避免逐文件往返。Docker 排名路径用 120 秒、`full_output=True` 执行脚本，读取索引所列路径的当前工作树内容，要求解析后仍在根目录内、为普通文件且大小不超过 1 MiB。未跟踪的新文件不可见，已跟踪文件的未暂存编辑可见。脚本非零退出会抛 `RuntimeError`。本地排名没有这层 Git 与大小过滤。两端的 `build_map()` 都走 `list_files()` 和逐文件读取，回退时可见文件集也可能改变。[基类实现](../../src/harness/runtime/base.py) · [Docker 批读](../../src/harness/runtime/docker.py)

## 4. 核心流程精讲

`build_ranked_map()` 每次调用构造一个新的 `nx.DiGraph()` 传给 `_get_ranked_index()`。缓存命中时返回旧索引（含旧图），新图被丢弃；需要重建时在新图上累加节点和边，不会继承陈旧边。[排名路径源码](../../src/harness/repomap/mapper.py)

```mermaid
flowchart TB
    call["build_ranked_map(query, focus_files, max_tokens=1500)"]
    deps{"networkx、tree_sitter、tree_sitter_python 可导入？"}
    err["抛 RuntimeError，由调用方决定是否回退 AST"]
    scan["遍历 runtime.python_sources()，逐文件计算 SHA-256 指纹"]
    hit{"与缓存逐位置比对：路径与指纹全同且无剩余旧文件？"}
    reuse["直接复用缓存的 _RankedIndex"]
    parse["_index_python 解析位置、路径或指纹不匹配的文件，其余复用"]
    graph["重建 definitions 与 owners，按名称引用写入加权边"]
    empty{"definitions 为空？"}
    nosym["返回 (No Python symbols indexed in repository.)"]
    prior["prior[path] = 1 + 12*查询词命中数 + 30*焦点命中"]
    pr["nx.pagerank(personalization=prior, weight='weight', max_iter=200)"]
    sort["排序键 (path not in focus, -score, path)"]
    budget["逐文件 section_cap，逐签名贪心装入，remaining 按实际消耗递减"]
    out["输出符号骨架，或预算不足提示"]

    call --> deps
    deps -->|"否"| err
    deps -->|"是"| scan --> hit
    hit -->|"是"| reuse --> empty
    hit -->|"否"| parse --> graph --> empty
    empty -->|"是"| nosym
    empty -->|"否"| prior --> pr --> sort --> budget --> out
```

AST 路径没有图也没有排名：`build_map()` 对排序后的文件逐个调用 `_extract_python_skeleton()`，把 `f"{rel_path}:\n{skeleton}\n"` 作为整块装入预算，第一块装不下就 `break`。两条路径的预算都是 `max_tokens * 4` 字符的粗估，不是真实分词。

对同一个 `src/harness/repomap` 目录、同样 `--max-tokens 200`，两条路径的实际输出如下。AST 版没有行号，参数由 `ast.unparse()` 重建（默认值等号两侧无空格）；排名版将源码参数文本中的连续空白折成单空格，签名带一基行号和类前缀，且单文件份额截断了后面的长签名。

```text
# --ast-only
mapper.py:
│ class _PythonFileIndex:
│ class _RankedIndex:
│ class RepoMapper:
│     def __init__(self, runtime: SandboxRuntime)
│     def build_map(self, focus_files: list[str] | None=None, max_tokens: int=1500)
│     def build_ranked_map(self, query: str='', focus_files: list[str] | None=None, max_tokens: int=1500)
│     def _get_ranked_index(self, parser: Parser, graph: nx.DiGraph)
│     def _index_python(root: Node)
│     def _extract_python_skeleton(self, rel_path: str)

# 默认排名路径，--query "pagerank budget" --focus mapper.py
mapper.py:
20: class _PythonFileIndex
28: class _RankedIndex
35: class RepoMapper
38: def RepoMapper.__init__(self, runtime: SandboxRuntime)
42: def RepoMapper.build_map(self, focus_files: list[str] | None = None, max_tokens: int = 1500)
```

## 5. 关键实现细节

### `build_map`：stdlib AST 骨架

1. 文件排序键是 `(0 if f in focus else 1, f.count("/"), f)`：焦点文件最前，其余按路径深度（`/` 计数）再按字典序。浅层模块通常更接近包入口。
2. `_extract_python_skeleton()` 用 `ast.parse()` 解析 `runtime.read_file()` 的文本，捕获 `(OSError, UnicodeDecodeError, SyntaxError)` 返回空串。只遍历 `tree.body` 顶层：`ClassDef` 输出 `│ class {name}:` 及其直接方法，顶层 `FunctionDef` / `AsyncFunctionDef` 输出 `│ def name(args)` 或 `│ async def name(args)`，参数用 `ast.unparse()` 还原。嵌套函数、赋值和常量不可见，也没有行号。
3. 截断是整块粒度：`used_chars + len(block) > max_chars` 时 `break` 而非跳过。一个超限的大文件会挡住后面所有文件。未装入任何块（包括首块超限）时返回 `"(No Python symbols indexed in repository.)"`。计数未包含块间 `join` 额外插入的换行，末尾再 `strip()`，故多块输出可能略超粗估。[AST 路径源码](../../src/harness/repomap/mapper.py)

### `build_ranked_map`：个性化与预算

1. **懒加载依赖。** `networkx`、`tree_sitter_python`、`tree_sitter` 在函数体内导入，`ImportError` 转成 `RuntimeError("Install the repomap extra to use the ranked repository map")`。模块顶层只有 `TYPE_CHECKING` 导入，基础安装可以正常 import 本模块。
2. **个性化向量。** 查询词用 `re.findall(r"[A-Za-z_]\w+", query)` 提取并小写；每个文件的标识符集合是路径分词加符号名。先验按源码原式计算：

   ```python
   prior[path] = 1 + 12 * len(words & identifiers) + 30 * (path in focus)
   scores = nx.pagerank(index.graph, personalization=prior, weight="weight", max_iter=200)
   ranked = sorted(definitions, key=lambda path: (path not in focus, -scores[path], path))
   ```

   正则至少匹配两个字符，重复查询词只算一次，符号按未限定短名参与求交。基础分 `1` 保证无命中文件仍参与排名；焦点加 `30` 只是提高先验，真正让焦点文件无条件置顶的是排序键首项 `path not in focus`。PageRank 分数只决定焦点组与非焦点组各自的内部顺序。
3. **两级预算。** `remaining = max_tokens * 4`；`remaining < index.minimum_block` 时整体停止。单文件上限 `section_cap = min(remaining, max(240, max_tokens * 4 // 4))`，即 `min(remaining, max(240, max_tokens))`：小预算下每文件至少尝试 240 字符的份额，大预算下单文件不超过 `max_tokens` 字符。`budget = section_cap - len(header) - 1`，非正则跳过该文件。
4. **签名级贪心。** 文件内符号按 `symbol[0].lower() not in words` 稳定排序，查询命中的符号在前。每条签名满足 `len(signature) + 1 <= budget` 才装入，装不下是跳过而不是停止，后面更短的签名仍有机会。`remaining -= section_cap - budget` 扣的是实际消耗。全部装不下时返回 `"(No Python symbols fit the repository map budget.)"`。[排名路径源码](../../src/harness/repomap/mapper.py)

无输入文件时 `definitions` 为空，直接返回未索引提示。只有常量的文件仍有字典键和图节点，可能贡献出边，但空签名列表不会输出文件头。若所有文件均如此，最终走预算不足提示。两种固定提示都不再按预算截短。显式导入的异常转换只覆盖开头三个 import，PageRank 内部加载 SciPy 等阶段的异常可能原样传播。

### `_get_ranked_index`：引用图与指纹缓存

- **逐位置比对。** 缓存的 `files` 做成迭代器，与本次 `python_sources()` 产出按位置对齐：`old.path == path` 且指纹相同才复用旧 `_PythonFileIndex`。指纹是内容哈希，与 mtime、大小无关。全部未变且旧列表无剩余元素时直接返回缓存；否则重建图。尾部删除文件不会触发重新解析，只重建图；在列表前部插入文件会让后续位置全部错位、全部重解析。
- **名称级引用图。** `owners` 把符号名映射到定义它的文件集合。对每个文件的每个引用名：`target_count = len(targets) - (source in targets)`，仅当 `0 < target_count <= 8` 时建边，权重 `min(count, 4) / target_count` 累加到各目标，排除自引用。`owners` 用区分大小写的短名和文件集合，同一文件重复定义只算一个目标。假设 9 个文件都定义 `helper`，其中一个文件又引用它 6 次，则排除自身后有 8 个目标，每条边贡献 `4 / 8 = 0.5`。第 10 个只引用它的文件面对 9 个外部定义，贡献为零。若另一名字也指向同一目标，贡献相加写进一条有向边。
- **复用范围。** 改 query、焦点或预算不使索引失效，每次仍读取源码、计算指纹并重新排名（有文件时）。即使仅交换两个路径，也会重解析这两个位置。旧列表有尾项时，即使 `changed=False` 也重建整图，避免保留消失的节点或过期的分母。缓存测试中冷查、换词、同大小同时间戳编辑、尾增、尾删的累计解析次数分别为 `2 → 2 → 3 → 4 → 4`。
- **`minimum_block`** 取全仓 `len(path) + len(signature) + 3` 的最小值（`+3` 对应头行冒号与两个换行），作为"还值得尝试下一个文件"的下界。[缓存与建图源码](../../src/harness/repomap/mapper.py)

### `_index_python`：Tree-sitter 遍历

1. 显式栈 DFS，栈元素是 `(node, scopes)`。遇到 `class_definition` / `function_definition` 时取 `child_by_field_name("name")`；只有 `len(scopes) < 2` 才记录符号，限制的是外层类与函数的总层数。顶层 `outer` 内直接定义的 `inner` 会显示为 `outer.inner`，嵌套类也同理。方法内的局部函数已有类和方法两层，不再展示或进入 `owners`，但仍遍历其函数体并累计引用。签名格式为 `f"{node.start_point.row + 1}: {kind} {'.'.join((*scopes, name))}{args}"`，行号一基，参数文本做空白归一。异步函数也标作 `def`，类不带基类列表，返回注解不展示。无论是否记录，作用域都会下压，保证方法名带类前缀。
2. `identifier` 节点计入 `references` 后不再下钻；定义处的 `name_node` 被排除在子节点遍历外，不算引用。这是纯名称计数：参数、局部变量、属性名都会计入，没有 import 解析。
3. 宽节点优化：`named_child_count > 16` 时用 `node.named_children` 迭代器逆序入栈，否则用索引式 `named_child(i)` 逆序遍历。索引查找在很宽的节点上会扫描大量兄弟节点，迭代器路径避免这一开销。[遍历源码](../../src/harness/repomap/mapper.py)

### 调用方对照

| 入口 | query 来源 | 预算 | 依赖缺失时 |
| --- | --- | --- | --- |
| CLI `repomap`（`_run_repomap`） | `--query`，默认 `""`；`--focus` 可重复，`--ast-only` 直接走 AST | `--max-tokens`，默认 `1500` | 捕获 `RuntimeError` 回退 `build_map()`。 |
| `solve --with-repomap`（静态） | `args.task` | `context.repo_map_max_tokens`，默认 `1500` | 回退 `build_map()`；结果以 `## Repository Map` 代码块拼进首轮 user 消息。 |
| ACI `get_repo_map`（`--with-repomap-tool`） | `f"{repo_map_query}\n{query}"`，注册时 `repo_map_query=args.task` | `min(max_tokens, repo_map_max_tokens)`，schema 默认 `1500`、最小 `1` | 不回退；`RuntimeError` 由 `ToolRegistry.execute()` 转成错误观察。 |
| MCP `serve` 的 `get_repo_map` | 调用参数 `query`，默认 `""` | `min(max_tokens, 1500)` | 捕获 `Exception` 回退 `build_map()`。 |
| 只读 Explorer | 构造时 `repo_map_query=task_prompt` | `config.context.repo_map_max_tokens` | 与 ACI 同一注册表路径，`select(*READ_TOOLS)` 保留 `get_repo_map`。 |

ACI 侧的 `get_repo_map()` 用 `PurePosixPath` 规范化焦点路径，拒绝绝对路径、含 `..` 的路径和 `.`，并拒绝 `max_tokens <= 0`。MCP 侧另用 `runtime.list_files(path)` 做与文件工具一致的边界检查。注册了该工具时，`AgentController` 在系统提示词追加 "Use get_repo_map on demand before editing a base class, shared helper, or multi-file issue…" 的触发引导。两个 RepoMap 开关互相独立：`--with-repomap` 只影响初始提示，`--with-repomap-tool` 只影响工具注册。[CLI 装配](../../src/harness/__main__.py) · [ACI 工具](../../src/harness/tools/aci.py) · [控制器提示](../../src/harness/agent/controller.py) · [MCP 服务端](../../src/harness/mcp/server.py) · [Explorer](../../src/harness/agent/explorer.py)

## 6. 与项目实验和演进的关联

### Week 2 静态负收益 → Week 3 按需工具

Week 2 在冻结 30 题、`deepseek-flash`、36 步同条件下做单因子消融：基线 17/30（去噪 16/26），`--with-repomap` 静态组 **12/30（去噪 11/26）**。台账归因为静态前置注入在 Step 1 引入大量无关文件噪声并污染 Prompt Cache 前缀。[消融表](../../learn.md) · [FIX-007](../../fix.md#fix-007)

Week 3 Day 4 把地图改为显式 `get_repo_map` 工具，在全前缀底座上得到 **22/30、去噪 21/26**，逐题 `+1（pytest-10356）/ -1（django-13401）`，缓存 94.79%，30 题费用 ¥10.58。架构报告提醒：静态与按需成绩来自不同周的 Harness，直接证据分别是静态方案相对 Week 2 基线的退化，以及按需组对特定题目的补充覆盖，不能把 22/30 与 12/30 直接相减当作工具增益。[Day 4 实测表](../week3-fix.md#fix-025) · [案例研究](../architecture-and-benchmark-report.md) · [Week 2–3 日志](../devlog-week2-3.md)

### FIX-025：调用率过低与触发引导

`day4-repomap-tool` 全量 30 题中只有 `psf__requests-6028` 调用过 1 次 `get_repo_map`。根因是工具说明笼统，模型沿用 `search_code` 惯性。修复在系统提示词和工具描述中点名"修改基类、共享工具函数或排查多子类/多模块边界前优先调用"。强化后 4 题复验中 `sklearn-25102` 主动调用并通过（触发率 1/4）；Week 4 V0.3 的 50 题中 2 次调用 2/2 全过、零负收益。这解释了今天控制器里那段条件追加的提示词。[FIX-025](../week3-fix.md#fix-025) · [控制器源码](../../src/harness/agent/controller.py)

### Week 7 万文件性能

macOS、Python 3.12.16，种子 42 生成 10,000 个合成 Python 文件，基线与优化各测 5 轮。热查询复用同一 `RepoMapper` 实例并更换查询词，六条路径输出 SHA-256 全部一致。[性能表](../architecture-and-benchmark-report.md) · [Week 7 日志](../devlog-week7.md) · [基准脚本](../../scripts/benchmark_large_repo.py)

| 测量路径 | P50 前 → 后（ms） | P50 / P95 加速 |
| --- | ---: | --- |
| `repomap_ast` | 205.83 → 24.81 | 8.30× / 8.13× |
| `repomap_ranked_cold` | 2329.52 → 2041.75 | 1.14× / 1.16× |
| `repomap_ranked_warm` | 2352.17 → 633.16 | 3.71× / 3.72× |

冷路径收益来自减少中间对象分配和预算不足时提前停止；热路径收益来自指纹缓存复用解析结果，但读取源码和计算指纹的步骤仍然保留。缓存回归测试用计数断言钉住这些行为。[缓存测试](../../tests/test_performance_optimizations.py)

## 7. 关键设计取舍与常见坑

- **预算是字符粗估，两条路径截断粒度不同。** `max_tokens * 4` 不接分词器。AST 路径整块 `break`，一个大文件可饿死后续文件；排名路径按文件份额加签名贪心，装不下的签名被跳过而非终止。比较两种输出时不要假设覆盖同样的文件集合。
- **引用图是名称级启发式。** 没有 import 解析和类型分析，`self`、`result` 这类常见标识符也会计入引用，靠 `target_count` 摊薄和 `<= 8` 门槛抑制噪声。只有外部定义文件数在 1–8 之间才有贡献。排查具体调用者仍需 `search_code`。
- **缓存按位置对齐，且属于实例。** 列表前部插入文件会让其后所有文件重解析；缓存只活在单个 `RepoMapper` 实例里。CLI 每次命令新建实例，ACI 闭包在一次运行内共享同一个 mapper，`get_repo_map` 的多次调用才能吃到热路径收益。
- **回退策略不对称。** CLI 与 MCP 服务端捕获异常回退 AST；ACI 的 `get_repo_map` 不回退，未安装 `repomap` 扩展时模型收到的是错误观察。给 Agent 配 `--with-repomap-tool` 前应确认扩展已安装。
- **query 匹配是整词、小写、不拆驼峰。** `[A-Za-z_]\w+` 提取的查询词与完整标识符求交集，`RepoMap` 不会被拆成 `repo` 和 `map`。查询 `build_ranked_map` 能命中，查询 "ranked map" 不能。焦点组优先尝试，组内仍按分数和路径排序，预算不足时也可能没有输出。
- **地图只给结构，不给实现。** 两条路径都不输出函数体；AST 版连行号都没有，排名版行号来自 Tree-sitter 的 `start_point.row + 1`。模型拿到骨架后仍须 `view_file` 读取实现，这也是工具描述把地图定位成"编辑前枚举兄弟类与调用者"的原因。
- **输入边界与零泄露。** mapper 只经运行时读工作区源码，query 来自公开任务文本或模型参数，不接触评测字段。第 09 讲的 `AgentTask` 投影保证传入 `repo_map_query` 的任务文本本身不含评分材料。[ACI 工具](../../src/harness/tools/aci.py) · [FIX-017](../../fix.md#fix-017)

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [mapper.py](../../src/harness/repomap/mapper.py) 的 `build_map()` → `_extract_python_skeleton()` | 排序键和整块截断怎样决定哪些文件进入输出？ |
| 2 | `build_ranked_map()` → `_get_ranked_index()` → `_index_python()` | 先验、排序键、两级预算各在哪一步生效？缓存命中需要满足什么？ |
| 3 | [aci.py](../../src/harness/tools/aci.py) 的 `get_repo_map` 闭包 → [controller.py](../../src/harness/agent/controller.py) 的系统提示词追加 → [__main__.py](../../src/harness/__main__.py) 的 `_run_repomap()` 与 `solve` 装配 | 各个入口在 query、预算和回退上有什么差异？ |
| 4 | [test_performance_optimizations.py](../../tests/test_performance_optimizations.py) 的缓存测试 → [test_fix_regressions.py](../../tests/test_fix_regressions.py) 的 `test_ranked_map_follows_symbol_references` | 重解析计数、预算上限和观察内容分别有哪些可观察断言？ |

从仓库根目录执行。前两条分别走 AST 和排名路径，后者需要已安装 `repomap` 扩展。内存实验核对嵌套定义和外部目标数，两条 pytest 命令在临时目录中构造合成仓库，无需模型凭据、Git 提交、Docker 或网络服务。

```bash
.venv/bin/python -B -m harness repomap --repo src/harness/repomap --ast-only --max-tokens 200
.venv/bin/python -B -m harness repomap --repo src/harness/repomap --query "pagerank budget" --focus mapper.py --max-tokens 200
.venv/bin/python -B - <<'PY'
from unittest.mock import Mock
from harness.repomap.mapper import RepoMapper

sources = {f"{i}.py": "def helper(): pass\n" for i in range(9)}
sources["0.py"] += "def outer():\n    def inner():\n        def deep():\n" + "            helper()\n" * 6
sources["other.py"] = "helper()\n"
mapper = RepoMapper(Mock(python_sources=sources.items))
result = mapper.build_ranked_map()
assert "outer.inner()" in result and "deep" not in result
graph = mapper._ranked_index.graph
assert len(graph["0.py"]) == 8 and "0.py" not in graph["0.py"]
assert graph["0.py"]["1.py"]["weight"] == 0.5
assert not graph["other.py"]
print("RepoMap checks passed")
PY
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_performance_optimizations.py -q -k ranked_map
.venv/bin/python -B -m pytest -p no:cacheprovider tests/test_fix_regressions.py -q -k test_ranked_map_follows_symbol_references
```

第二条观察 `mapper.py` 置顶、签名带行号；`--max-tokens 200` 时单文件份额为 `min(800, max(240, 200)) = 240` 字符，长签名被跳过。首条 pytest 命令验证指纹缓存：未变文件不重解析、还原 mtime 后仍发现编辑、尾部删除只重建图，1 项通过。末条验证引用跟随排名（`logic.py` 排在 `unrelated.py` 前）、`max_tokens=32` 时输出不超过 128 字符，以及 `get_repo_map` 观察以 `logic.py:` 开头，1 项通过。

## 9. 思考题

1. `max_tokens=32` 时，为什么输出总长不会超过 128 字符？`section_cap` 里的 `max(240, ...)` 下限会不会突破总预算？

   <details><summary>参考思路</summary>

   `remaining = 32 * 4 = 128`。单文件份额 `section_cap = min(remaining, max(240, 32))`，`min` 保证份额不超过剩余额度，240 下限只在剩余额度更大时起作用。每轮 `remaining` 按实际消耗递减，且 `remaining < minimum_block` 时提前停止，所以总和受 128 约束。

   </details>

2. 测试把编辑后文件的 mtime 和大小都还原成旧值，缓存为什么仍能发现变化？如果在文件列表前部插入一个新文件，重解析范围是什么？

   <details><summary>参考思路</summary>

   指纹是源码 UTF-8 字节的 SHA-256，与 stat 元数据无关。缓存按位置对齐比对，前部插入使后续所有位置的路径比对失败，插入点之后的文件全部重解析；尾部删除则不触发重解析，只重建图。

   </details>

3. 一个 helper 函数在 10 个文件里都有同名定义，引用它的文件会得到指向这 10 个文件的边吗？这个门槛保护了什么？

   <details><summary>参考思路</summary>

   不会。`target_count = len(targets) - (source in targets)` 超过 8 时整个名字被跳过。名称级计数无法区分真正的定义与巧合的同名，门槛防止常见名字把图变成全连接 hub；权重公式 `min(count, 4) / target_count` 则在门槛内继续摊薄多定义的歧义。

   </details>

上一讲：[06 · ACI 工具与验证门禁](06-tools-and-verification.md) / 下一讲：[08 · ReAct 控制器与只读 Explorer](08-agent-and-explorer.md)
