# 09 · 评测与择优

[返回模块化学习导航](README.md)

## 1. 模块定位与学习目标

评测模块回答两个问题：Agent 产出的补丁在官方口径下是否正确，以及在没有官方答案时如何独立选出最可能正确的候选。`src/harness/eval/` 提供数据契约、零泄露任务投影、双门禁验证、四级排序、平局评审与有界修复；`scripts/` 中的批跑与评测脚本把这些能力编排成可复现的实验流水线。上游是 [05 执行运行时](05-runtime-and-pool.md)（Docker 沙箱与沙箱池）和 08 控制器的候选补丁，下游是 12 看板消费的运行产物。[eval 包](../../src/harness/eval/__init__.py) · [择优脚本](../../scripts/select_verified_patches.py)

读完本讲，应能回答：

- 推理链路拿到的 `AgentTask` 与评分侧可用的 `EvalInstance` 差在哪里，零泄露如何被测试强制？
- 一次批跑产出哪些文件，`--resume` 凭什么判断输入没有变？
- Gold/Empty 对照各自证明什么，外部噪声题怎样被识别并从统计中剔除？
- 双门禁（既有测试回归 + 独立复现）如何映射到 Tier 1–4，`rank_candidates()` 的排序键是什么？
- V0.5 的 `fixed` 与 `early` 两轨差在哪里，Oracle 并集为什么只是上界而不是成绩？

## 2. 文件地图

| 文件 | 行数约数 | 核心类型/函数 | 职责 |
| --- | ---: | --- | --- |
| [`eval/models.py`](../../src/harness/eval/models.py) | 74 | `AgentTask`、`EvalInstance`、`Prediction`、`EvalResult`、`RunSummary`、`FailureCategory` | 数据契约与 E1–E6 失败分类。 |
| [`eval/runner.py`](../../src/harness/eval/runner.py) | 153 | `load_agent_tasks_jsonl()`、`load_instances_jsonl()`、`read_jsonl()`、`interleave_by_repo()`、`summarize_results()`、`infrastructure_failures()` | JSONL 读写、零泄露投影、跨仓交错调度与汇总。 |
| [`eval/artifacts.py`](../../src/harness/eval/artifacts.py) | 37 | `atomic_write()`、`write_json()`、`input_fingerprint()` | 原子落盘与输入指纹。 |
| [`eval/selector.py`](../../src/harness/eval/selector.py) | 486 | `CandidateVerdict`、`VerificationCache`、`verify_candidate()`、`related_modules()`、`source_candidate()`、`rank_candidates()`、`review_tied_candidates()` | 双门禁验证、四级排序、平局评审与补丁清洗。 |
| [`eval/repair.py`](../../src/harness/eval/repair.py) | 175 | `RepairOutcome`、`select_repair_seed()`、`build_repair_prompt()`、`repair_regression_candidate()` | 对复现通过但引入回归的种子候选做有界修复。 |
| [`scripts/run_agent_batch.py`](../../scripts/run_agent_batch.py) | 374 | `run_instance()`、`main()` | 并发批跑 Agent，导出 predictions/results/轨迹，支持断点续跑。 |
| [`scripts/run_swebench_eval.py`](../../scripts/run_swebench_eval.py) | 333 | `evaluate()`、`main()` | 调官方 swebench 评分，支持 empty/gold/predictions 三模式与重试。 |
| [`scripts/run_best_of_k.py`](../../scripts/run_best_of_k.py) | 208 | `PROFILES`、`main()` | 三路采样编排，fixed/early 两轨与归档回放。 |
| [`scripts/select_verified_patches.py`](../../scripts/select_verified_patches.py) | 194 | `main()` 内 `select()` | 把候选池交给验证缓存、修复与排序，产出择优决定。 |
| [`scripts/audit_swebench_controls.py`](../../scripts/audit_swebench_controls.py) | 102 | `observed_empty_failures()`、`main()` | 交叉审计四份对照报告，输出外部噪声与基础设施错误清单。 |
| [`scripts/sample_swebench.py`](../../scripts/sample_swebench.py) | 196 | `sample()`、`sample_week4()` | 从固定修订的 SWE-bench Verified 分层抽样并冻结题集。 |
| [`scripts/compare_harness_runs.py`](../../scripts/compare_harness_runs.py) | 214 | `analyze()`、`main()` | 对齐运行与评分产物，从轨迹提取消融指标。 |
| [`tests/test_selector.py`](../../tests/test_selector.py) | 351 | 26 项用例（含参数化） | 模块匹配、失败解析、分层排序、评审与清洗。 |
| [`tests/test_repair.py`](../../tests/test_repair.py) | 136 | 3 个用例 | 种子选择、提示零泄露与单调接受不变量。 |
| [`tests/test_best_of_k.py`](../../tests/test_best_of_k.py) | 239 | 8 项用例（含参数化） | 三路编排、早停锁定、验证缓存复用。 |
| [`tests/test_week4_reproducers.py`](../../tests/test_week4_reproducers.py) | 62 | `test_default_reproducer_export_does_not_read_official_answers` | 用受保护字典强制复现导出不读官方字段。 |

本讲对脚本只讲结构与数据流，不实际运行批跑或评分。

## 3. 核心数据结构与接口契约

### 任务投影与结果契约

`AgentTask` 是推理入口交给下游的任务类型，`@dataclass(slots=True)`。`EvalInstance` 继承它并追加评分侧字段——这些字段只存在于评分链路，本文仅在概念层面提及，不展示任何样本内容。[models.py](../../src/harness/eval/models.py)

| 类型 | 字段与默认值 | 使用方 |
| --- | --- | --- |
| `AgentTask` | `instance_id`、`repo`、`base_commit`、`problem_statement`、`docker_image=""` | 批跑、复现制备、修复提示、Reviewer。 |
| `EvalInstance(AgentTask)` | 追加 `fail_to_pass=[]`、`pass_to_pass=[]`、`test_modules=[]`（均 `default_factory=list`） | 仅评分与对照分析。 |
| `Prediction` | `instance_id`、`model_name_or_path`、`model_patch`；`to_dict()` 用 `asdict()` | SWE-bench 兼容的预测条目。 |
| `EvalResult` | `instance_id`、`resolved`、`steps`、`cost_usd`、`prompt_tokens=0`、`cached_tokens=0`、`failure_category=FailureCategory.NONE`、`notes=""` | 单题运行结果。 |
| `RunSummary` | `run_id`、`total`、`resolved`、`pass_at_1`、`avg_steps`、`avg_cost_usd`、`cache_hit_rate`、`failure_breakdown={}`；`to_markdown_row()` 输出一行表格 | 消融汇总。 |

`FailureCategory` 是 `str, Enum`：`NONE`、`E1_LOC_MISS`（定位偏差）、`E2_EDIT_FAIL`（编辑失败）、`E3_CTX_BLOAT`（上下文溢出）、`E4_NO_VERIFY`（未验证提交）、`E5_REGRESSION`（目标通过但回归）、`E6_LOOP_STUCK`（循环或步数耗尽）。

两个加载器都要求 `instance_id` 与 `problem_statement`，缺失的仓库或提交按空串处理，镜像优先取非空 `image` 再看 `docker_image`。`read_jsonl()` 跳过空白行，要求每行是对象。仅当启用 `allow_trailing_partial` 时，才容忍末尾未换行且无法解码的半行。`summarize_results()` 只对未解决且分类非 NONE 的结果累计失败分类，缓存率按 Token 总量相除，分母为零记 0.0。第 12 讲的看板对此显示缺失值。

### 验证判定与缓存

`CandidateVerdict`（普通 `@dataclass`）承载一份候选的全部门禁证据。[selector.py](../../src/harness/eval/selector.py)

| 字段 | 默认值 | 含义 |
| --- | --- | --- |
| `status` | 必填 | 流程终态，如 `verified`、`regression`、`reproduction_failed`、`patch_apply_failed`、`runtime_error`。 |
| `modules` | `[]` | 匹配到的既有测试模块。 |
| `baseline_failures` / `candidate_failures` | `[]` | 基线与候选的失败测试 ID 集合（排序后列表）。 |
| `regressions` | `[]` | `after - before` 的新增失败。 |
| `detail` | `""` | 运行时异常摘要保留前 400 字符，`invalid_patch` 直接保留异常文本。 |
| `reproductions` | `{}` | 每个命名复现的 `passed/failed/unverified`。 |
| `source_paths` | `[]` | 补丁触及的源码路径。 |
| `regression_status` | `"unverified"` | `unverified` / `clean` / `regression`。 |
| `reproduction_status` | `"unavailable"` | `unavailable` / `passed` / `failed`。 |

`tier` 是只读属性：无 `source_paths` 或 `status == "patch_apply_failed"` 返回 `None`；已知回归返回 4；复现通过时回归 `clean` 为 1、否则为 2；其余回归 `clean` 为 3、否则为 4。

`RegressionBaseline` 缓存仓库文件清单（`files`）与按模块元组索引的基线失败集合（`failures`，值为 `None` 表示解析失败）。`VerificationCache` 组合基线、复现基线结果（`reproductions`）和按补丁 SHA-256 摘要索引的 `verdicts`，提供 `load()`/`save()`/`verify()`。`RepairOutcome` 记录 `seed_candidate`、`accepted`、`patch=""`、`verdict=None`、`status="skipped"`、`steps=0`、`cost_usd=0.0`、`removed_non_source_paths=[]`。[repair.py](../../src/harness/eval/repair.py)

## 4. 核心流程精讲

```mermaid
flowchart TB
    frozen["冻结题集 JSONL（SHA-256 固定修订）"]
    project["load_agent_tasks_jsonl：AgentTask 零泄露投影"]
    scoreload["read_jsonl：官方评分所需完整行"]
    batch["run_agent_batch.py：单路多题并发"]
    artifacts["predictions.jsonl + results.jsonl + instances/ + trajectories/"]
    controls["run_swebench_eval.py --mode gold/empty"]
    audit["audit_swebench_controls.py：噪声与基础设施审计"]
    official["run_swebench_eval.py --mode predictions：官方评分"]
    clean["source_candidate：清洗非源码变更"]
    verify["verify_candidate：回归门禁 + 复现门禁"]
    cache["VerificationCache：基线与补丁摘要缓存"]
    repair["repair_regression_candidate：有界修复（可选）"]
    rank["rank_candidates：四级排序"]
    reviewer["review_tied_candidates：领先平局评审（可选）"]
    decision["decisions.json + 择优 predictions.jsonl"]

    frozen --> project --> batch --> artifacts
    frozen --> scoreload --> controls --> audit
    artifacts --> clean --> verify
    cache <--> verify
    verify --> rank
    verify -->|"复现通过但有回归且无 Tier 1/2"| repair --> rank
    rank -->|"五项排序键全平"| reviewer --> decision
    rank --> decision
    scoreload --> official
    artifacts -->|"单路预测也可直接评分"| official
    decision --> official
    audit -.->|"external_noise_ids 去噪"| official
```

`read_jsonl()` 会把整行反序列化。推理入口 `load_agent_tasks_jsonl()` 只把五个公开字段投影到任务对象，隔离发生在字段使用和向下游传递时。`load_instances_jsonl()` 是可选的评分数据转换器。官方脚本直接把完整行传给 `make_test_spec(row)`，不经过 `EvalInstance`。图中审计虚线表示改变统计口径，所有题仍参与评分。

### 批跑输出契约

`run_agent_batch.py` 的 `run_instance()` 为每个任务建立 `EventStream` + `JsonlTrajectoryLogger`，轨迹写到输出目录下 `trajectories/<instance_id>.jsonl`（重名时追加 8 位 uuid 后缀），经 `SyncSandboxPool.acquire()` 或独立 `DockerSandboxRuntime` 进入容器，装配 ACI 后调用 `AgentController.run()`。返回值是 `(Prediction, outcome)`，`outcome` 为 `asdict(result)` 去掉 `patch` 后追加 `trajectory`、`patch_chars`、`seconds`。[run_agent_batch.py](../../scripts/run_agent_batch.py)

输出目录的完整契约：

| 产物 | 内容 | 写入方式 |
| --- | --- | --- |
| `instances/<iid>.json` | `{"prediction": ..., "result": ...}` 单题检查点 | 每题完成后 `write_json()` 原子写。 |
| `predictions.jsonl` / `results.jsonl` | 按数据集顺序聚合的导出 | 每完成一题用 `atomic_write()` 全量重写。 |
| `inputs.json` | `{"fingerprint": ...}` 输入指纹 | `input_fingerprint()` 对任务、脱敏配置与开关标签求 SHA-256。 |
| `trajectories/*.jsonl` | 事件流轨迹 | 订阅者逐条追加。 |

池关闭或取消触发的 `_DispatchStopped` 继续向外传播。其他单题执行异常被隔离。`run_instance()` 捕获异常后先用 `redact_api_keys()` 脱敏，补发 `ERROR` 与 `TASK_FINISHED(status="error")` 事件，从已有事件的 `usage` 汇总费用，`patch` 置空。存在 `inputs.json` 时 `--resume` 要求指纹一致，`status == "error"` 的检查点会重跑；指纹输入含 `"scoped-test-prompt-v1"` 标签，配置剔除 `api_key`、`api_keys` 与 `trajectories_dir`。调度用 `interleave_by_repo()` 按仓库轮转，避免重仓库扎堆。退出码：停派未完成为 `130`，存在 error 记录为 `1`，否则 `0`。

批跑默认 4 个 worker、每仓最多 2 个沙箱（非正值解除每仓限制）。`--with-repomap` 与 `--with-repomap-tool` 互斥，`--with-verification` 会强制 pipefail，验证或循环恢复都会开启工具检查点。缺少清单时允许恢复旧式成对导出，按题号和模型配对，缺预测的题重跑。若已有产物且开启验证、压缩、按需 RepoMap 或 Explorer，则拒绝无清单续跑。原子替换只保证单个文件完整，聚合文件之间没有事务，恢复时优先看单题检查点。

### Gold/Empty 对照与去噪

`run_swebench_eval.py --mode` 三选一：`empty` 提交空补丁、`gold` 提交数据集参考补丁、`predictions` 提交模型预测。前两者是评分环境自身的 sanity check：`empty` 要求全部 `unresolved` 且观察到目标失败（`sanity_passed`），`gold` 要求全部 `resolved`。评分调用官方 `swebench.harness.run_evaluation.run_instance`，瞬时传输错误（`TRANSPORT_ERRORS` 标记、连接类异常、502/503/504）按 `2 ** attempt` 退避重试，默认 `--retries 2`、`--timeout 900`、`--workers 6`。`--docker-timeout` 默认 60 秒，`--network` 默认 `default`，`--pip-no-build-isolation` 默认开启。容器清理断连时先尝试回读官方报告。若日志已指明测试超时或补丁应用失败，则分别记 `timeout`、`patch_apply_failed` 并停止本轮重试。[run_swebench_eval.py](../../scripts/run_swebench_eval.py)

`audit_swebench_controls.py` 交叉比对 default/offline 两组网络条件下的 gold/empty 四份报告（default 覆盖全集，offline 仅覆盖 `psf/requests`，并校验模式、网络和 ID 集合）：`gold_ok` 要求 gold 已解出，`empty_ok` 要求空补丁未解出、观察到目标失败且既有测试无失败。只在失败方向上出现的 `network_failure_evidence`（`NETWORK_FAILURES` 正则命中 httpbin、DNS、超时等标记）才计入 `observed_external_noise`。输出的 `external_noise_ids` 被 `--noise-audit` 消费：`infrastructure_failures()` 把 `evaluation_error/timeout/missing_prediction` 分成 `clean_infra_failures` 与 `noise_infra_failures`，汇总另列 `without_external_noise` 口径。`sample_swebench.py` 则从源头固定题集：钉住数据修订与 Parquet SHA-256，`SEED = 20261126` 分层抽 30 题，smoke 子集排除依赖公共 httpbin 服务的 `psf/requests`；Week 4 用 `WEEK4_SEED = 20261201` 保留 26 道干净题并补入 24 题，要求恰好 4 个已记录噪声排除项，已冻结题集的 UTF-8 文本不一致即报错。[audit_swebench_controls.py](../../scripts/audit_swebench_controls.py) · [sample_swebench.py](../../scripts/sample_swebench.py)

### 从脚本输入判断实验边界

| 环节 | 要检查的约束 |
| --- | --- |
| 制备与准入 | [qualify_swebench_50.py](../../scripts/qualify_swebench_50.py) 先经 [pull_images.py](../../scripts/pull_images.py) 准备镜像，再用断网的 Gold/Empty 报告检查入选资格与补题。[prepare_week4_reproducers.py](../../scripts/prepare_week4_reproducers.py) 优先尝试已有检查，必要时根据公开问题最多生成三次，只保留干净基线明确失败的复现。对照结论不能作为生成提示。 |
| 生成与择优 | `run_best_of_k.py` 调度多路批跑。选择脚本接收 1–3 个预测池，要求任务非空、ID 唯一、有镜像和 40 位小写十六进制提交号。每池须唯一且覆盖当前子集，允许额外题目。复现允许整题缺失，已提供的条目仍须合法。 |
| 官方评分 | `predictions` 模式拒绝重复或未知 ID。缺行记 `missing_prediction`，空白补丁记 `empty_patch`，二者均提前返回。控制组的 empty 则传 `skip_patch=True` 真正执行测试。续跑严格匹配模式、网络、数据行和预测的指纹，只重试已有记录中的 `evaluation_error` 与 `timeout`。 |
| 判读退出码 | 评分中断未完成返回 130，对照 sanity 失败或存在干净集基础设施错误返回 1，正常完成返回 0，参数错误通常为 2。普通未解题不会让 predictions 模式失败。去噪只另算分母，无法覆盖原始 sanity 失败。 |
| 事后分析 | `compare_harness_runs.analyze()` 对齐结果、评分和轨迹，并借助参考改动路径计算首次定位等指标，只能用于事后分析。[run_week4_day6.py](../../scripts/run_week4_day6.py) 另负责分阶段编排和分组报告。 |

## 5. 关键实现细节逐条剖析

### 零泄露投影与强制审计

`load_agent_tasks_jsonl()` 只选取五个公开字段构造 `AgentTask`；`load_instances_jsonl()` 才解析评分侧字段（含从测试补丁头部提取 `test_modules`）。投影边界不是类型系统保证的——`EvalInstance` 是 `AgentTask` 的子类，误传不会报错——因此 [`tests/test_week4_reproducers.py`](../../tests/test_week4_reproducers.py) 用 `GuardedRow` 字典把守：`__getitem__` 和 `get()` 一旦触碰 `patch`、`test_patch`、`FAIL_TO_PASS`、`PASS_TO_PASS` 四个键立即断言失败，并断言模型请求内容不含官方答案、复现制备只在干净基线上运行（`apply_patch` 被替换为直接抛断言）。

### `source_candidate` 补丁清洗

`source_candidate(patch)` 调 `patch_changes()` 解析 diff：同时存在源码与非源码变更时返回 `(changes.source, sorted(non_source_paths))`；只有单类变更或解析抛 `SyntaxError/ValueError/UnicodeError` 时原样保留。它是尽力而为的清洗，不猜测语义。`verify_candidate()` 则更严格：`changes.source != patch`（即混入任何非源码内容）直接判 `non_source_changes`，**不创建沙箱**。`test_candidate_with_test_edits_is_rejected_before_creating_a_sandbox` 断言工厂零调用。01 讲的 CLI `solve` 在每轮结束后也调用同一函数。[selector.py](../../src/harness/eval/selector.py)

### 既有测试模块匹配与失败解析

`related_modules()` 按四级策略匹配：源文件词干（含 `父目录_词干`、`__init__.py` 取包名）→ 深度 ≥4 时的下划线拼接包路径（Sphinx `sphinx/ext/napoleon/docstring.py` → `tests/test_ext_napoleon_docstring.py`）→ 同级 `tests/` 目录邻接 → 特性包命名。邻接分支收下全部邻接模块，其余分支按 `commonpath` 深度保留所有并列最近者；**任一源文件未匹配则整体返回 `[]`**，候选落入 `no_existing_test_modules` 而不是只验证部分模块。

`_test_command()` 按仓库选择 runner：仅 `django/django` 且模块全在 `tests/` 下时用 `python tests/runtests.py --parallel 1`，`sympy/sympy` 用 `python -W ignore::DeprecationWarning bin/test`，其余用 `python -m pytest -q --tb=no -r fE --color=no --disable-warnings`。`_failures()` 先排除超时与截断。退出 0 且匹配通过标记直接返回空集。退出 1 才按 runner 核对失败条数与汇总，pytest/Django 要求非空 ID，SymPy 还要求汇总有通过标记。核对成功返回去重集合，否则返回 `None` 表示不可验证——宁可弃权也不猜测。回归判定是 `after - before` 的**新增**失败，基线既有失败不阻断候选。

### 独立复现门禁

`load_reproducers()` 要求每题的每个命名复现是非空 Python 源码、无 NUL、UTF-8 编码不超过 `16_000` 字节。`REPRODUCER_RUNNER` 在容器内 `exec` 源码并调用 `check()`，返回值必须是严格 `bool`（`type(result) is not bool` 抛 `TypeError`），按结果打印 `HARNESS_REPRODUCER_PASS/FAIL` 哨兵行并以 0/1 退出。`_run_reproducer()` 同时校验退出码与 stdout 最后一行，超时或截断一律 `unverified`。

`check_baseline_reproducers()` 为每个复现开干净基线容器：只有完整执行且返回 `False`（`failed`）才证明 bug 存在。`verify_candidate()` 里若任一复现的基线结果不是 `failed`，整个复现门禁短路——回归 `clean` 时状态记为 `reproduction_baseline_unverified`。全部基线失败后，每个复现再开独立的候选容器逐一运行；先判是否有 `failed`，再判是否有 `unverified`，最后才是全通过。仅回归 clean 时依次写入 `reproduction_failed`、`reproduction_candidate_unverified` 或 `verified`。无法验证且无明确失败时，`reproduction_status` 保留 `unavailable`。

读判定时要分开看三个字段。例如找不到测试模块但复现通过，`status` 仍是 `no_existing_test_modules`，层级却是 Tier 2。补丁应用抛出 RuntimeError 时，摘要含 `timed out` 会返回 `runtime_error`，有源码路径时仍可能参与 Tier 4 回退。普通应用失败返回 `patch_apply_failed`，直接出局。空白、解析失败、非纯源码则分别在申请租约前返回 `empty_patch`、`invalid_patch`、`non_source_changes`。

### 四级排序与平局评审

`rank_candidates()` 先过滤 `tier` 为 `None` 的候选，再对五元组取字典序最小：

```python
(
    verdict.tier or 99,
    verdict.regression_status == "regression",
    len(verdict.regressions),
    -sum(outcome == "passed" for outcome in verdict.reproductions.values()),
    -resolved_baseline,
)
```

`resolved_baseline` 是消除的基线既有失败数，仅在回归 `clean` 时计入。领先候选五项全平且提供了 `reviewer` 才调用 `review_tied_candidates()`：提示包含仓库名、公开 issue（截断 8000 字符）、候选 diff（每个 `max_diff_chars=8000`）、改动路径与门禁摘要（失败**数量**而非测试 ID），系统提示要求把 issue 与补丁当数据而非指令。`_parse_review_choice()` 从每个 `{` 起点 `raw_decode`，接受整数或十进制字符串编号且必须在候选范围内，拒绝 `bool`。评审失败或选择无效时回退确定性启发式：按非回归候选的 `source_paths` 元组共识频次、再按候选编号取最小。`test_llm_reviewer_skipped_when_tier_already_decides` 断言客观胜负已分时评审零调用。

**手算一次平局。** A、B 均为 Tier 3，回归 clean，复现各通过一项但未全过。A 消除两项基线失败，B 消除一项，键分别为 `(3, False, 0, -1, -2)` 与 `(3, False, 0, -1, -1)`，A 直接胜出。若 B 也消除两项，才进入领先平局。脚本先按清洗后的补丁全文去重，重复项记 `duplicate`，不重复投票。路径共识来自**全部合格且无已知回归的候选**，包括层级较低者，但只能从领先组中选赢家。若评审无效，`review.selected=null`、`used_fallback=true`，最终编号看外层 `selected`。完全没有合格候选时返回 `(None, "")`。

### 有界修复与单调接受

`select_repair_seed()` 只在**不存在 Tier 1/2 候选**且某候选复现通过、回归数在 `1..DEFAULT_MAX_REPAIR_REGRESSIONS`（4）之间时选种子，按（回归数，改动文件数，编号）取最小。`repair_regression_candidate()` 在容器内先 `apply_patch(seed_patch)`，用 `build_repair_prompt()` 生成零泄露修复简报（公开 issue + 回归测试 ID + 复现源码 + 修复纪律），以 `max_steps=24`、`max_cost_usd=0.30`、`recover_tool_loops=True` 运行修复控制器。产物经 `source_candidate()` 清洗后重新走完整 `verify_candidate()`，**只接受 `tier == 1`**：靠回退修复来消除回归的补丁会因复现失败被拒。`test_repair_accepts_tier1_and_rejects_revert_that_breaks_reproducer` 正反两例都覆盖。

修复通过 `--repair-regressions` 单独开启。清洗后为空或与种子相同直接记 `unchanged_or_empty`，此分支可能保留原补丁文本，不能凭文本非空判断成功。只有 `accepted` 且有复验判定才追加编号 `len(pools) + 1` 的候选，原池不变。单调性只约束独立门禁，不能推出官方得分单调。缓存文件在修复前保存，修复复用基线并重新执行候选验证。

### 验证缓存

`VerificationCache.verify()` 以 `sha256(patch.encode("utf-8", errors="surrogatepass"))` 为键；`runtime_error` 判定**不写缓存**，下次重验。`select_verified_patches.py` 的缓存文件按 `[cache_scope, instance_id, repo, base_commit, docker_image, checks]` 指纹隔离，`cache_scope` 含版本号 `2`、超时、沙箱配置与 `DOCKER_CONTEXT/DOCKER_HOST`——改超时会使缓存失效（`test_selector_reuses_sandbox_evidence_across_three_stages` 末段断言）。该脚本还把验证沙箱固定为 `pipefail=True`、`network_disabled=True`、`max_output_chars >= 200_000`，评审和修复共享客户端，固定 `temperature=0.0`，`--reviewer-thinking` 默认为 `enabled`，启用时 `max_tokens` 至少 16384，否则至少 4096，择优输出的 `model_name_or_path` 为 `"verified-selector"`。

### V0.5 三路 fixed/early 与 Oracle 口径

`run_best_of_k.py` 的 `PROFILES` 固定三路：`("fullprefix-1", "0.0", ())`、`("fullprefix-2", "0.4", ())`、`("preflight", "0.4", ("--explorer-mode", "preflight"))`，每路以子进程调 `run_agent_batch.py --max-steps 40 --thinking enabled --pipefail --with-loop-recovery`，环境注入 `HARNESS_KEEP_RECENT_OBSERVATIONS=0` 与对应 `LLM_TEMPERATURE`。两轨差异：

- **fixed**：三路全部采样后一次性择优，`sampling.json` 记 `fixed_k_samples = len(tasks) * 3`。
- **early**（`--early-exit`）：每路结束即对仍待处理的题验证，选中 **Tier 1** 才锁定并跳过后续采样（`tier_one or final_stage`），共享 `--verification-cache`；决定里记 `sampling_stage` 与 `early_exit`。`--archived-pools` 按 profile 顺序回放三个已完成运行目录，仅归档模式可用的 `--preflight-first` 把顺序换为 `(2, 1, 0)`，让更强的首路先接受早停检验。

归档池的预测和结果必须各自精确覆盖全集，不能含 error 结果。在线阶段一般透传子进程非零退出码，例外是 early 模式下批跑返回 1 且预测 ID 集合恰好覆盖待处理题。最后一轮无论层级都记下决定，`early_exit` 只标记末轮之前锁定的 Tier 1。归档回放按各阶段仍待处理的题累计采样次数和费用，不会返还历史运行已支付的成本。

**Oracle 并集是事后上界**：它假设已知哪份候选通过官方评分再取并集，只说明候选池里存在正确解；实际交付取决于独立门禁能否选中它。早停的双门禁也不是官方真值——Week 4 回放中 25 个早停锁定有 2 例假阳性（精确率 92.0%）。

### Held-out 盲测方法

泛化验证冻结开发集使用的 V0.4 Preflight 配置，在独立 Held-out 50 上零改动重跑：按 `instance_id` 与历史 30 题、开发集 50 题求交均为 0，题集文件以 SHA-256 固定，代码与 Prompt 改动为 0，另跑 Gold/Empty 双对照确认评分环境。结果与口径见第 6 节引用的报告。

## 6. 与项目实验/演进的关联

以下数据均引自既有文档，不新增实验。

- **硬门禁的弃权代价。** 双门禁初版只提交双通过候选，单路 22/30 但硬门禁回放仅 10/30，18 题因弃权提交空补丁（其中 12 题原单路已通过）。四级分层保留可用回退后，两池配置均提交 30 份非空补丁并达 22/30；引入零泄露 Reviewer 后归档三池 23/30、含 Preflight 三池 24/30（去噪 23/26），兑现该三池的干净 Oracle。[架构报告 §双门禁](../architecture-and-benchmark-report.md) · [learn.md](../../learn.md) · [FIX-036](../week3-fix.md#fix-036)
- **V0.5 双轨回放。** 原顺序 fixed/early 同为 43/50，采样 150 → 102，费用 ¥43.43 → ¥32.08；Preflight 置首后 early 达 44/50（88.0%），计入 100/150 次采样，后两路省 50.0%，早停精确率 92.0%。[learn.md Day 5](../../learn.md) · [devlog-week4.md](../devlog-week4.md) · [FIX-046](../week4-fix.md#fix-046)
- **复现来源审计。** 早期复现导出曾用参考补丁做过滤，FIX-044 将该轮移出正式对照；现行导出只依据公开 issue 与干净离线基线，50 题导出 35 条复现，其余 15 题仍参加官方评分。[FIX-044](../week4-fix.md#fix-044) · [复现导出脚本](../../scripts/prepare_week4_reproducers.py)
- **Oracle 与实选分开报告。** 异构三池（DeepSeek V0.4 + GLM/Qwen V0.3）Oracle 并集 47/50；排序改进前的存档回放 early 实得 44/50、fixed 42/50，fixed 只选回 27 份主力池补丁，暴露同层异构评审对主力池的稀释。改进后的主排名即第 5 节的五元组。[架构报告 §六](../architecture-and-benchmark-report.md) · [FIX-054](../week4-fix.md#fix-054)
- **模块匹配的边界。** Sphinx Napoleon 源文件曾匹配不到回归模块而只能落 Tier 2，修复保留精确名称优先、未命中再用下划线拼接包路径；基线与候选含相同失败时门禁只看新增失败，三份候选可同进 Tier 1。[FIX-047](../week4-fix.md#fix-047)
- **Held-out 泛化。** 零重叠盲测 V0.4 单路 42/50（84.0%），较开发集低 4.0 个百分点，两集累计 86/100；盲测 Gold 50/50、Empty 0/50。[架构报告 §Held-out](../architecture-and-benchmark-report.md)

## 7. 关键设计取舍与常见坑

- **投影靠加载器与测试，不靠类型系统。** `EvalInstance` 继承 `AgentTask`，把评分对象误传给推理函数不会触发类型错误。防线是入口纪律（批跑只调 `load_agent_tasks_jsonl()`）加 `GuardedRow` 式的读取审计测试。新增推理侧入口时要沿用同一投影函数，而不是自行 `read_jsonl()` 后取字段。
- **不可验证时门禁弃权，排序仍能回退。** `_failures()` 在超时、截断或 ID 数与汇总计数不一致时返回 `None`；复现哨兵行不匹配退出码时记 `unverified`；`related_modules()` 任一源文件未匹配就整体放弃。这些 `None/unverified` 会压低 Tier 而不是伪造 `clean`，代价是弃权、收益是门禁可信。
- **回归只看新增失败。** 基线既有失败被减掉，避免历史仓库的预存失败阻断所有候选；副作用是候选保留相同失败也能过门禁（FIX-047 的 Sphinx 场景），需要复现门禁与 Reviewer 补位。
- **清洗与验证的严格度不同。** `source_candidate()` 解析失败时原样保留（尽力而为），`verify_candidate()` 却要求 `changes.source == patch` 才继续。先清洗再验证是调用方责任：`select_verified_patches.py` 与 CLI `solve` 都先清洗；直接拿原始补丁调验证会因混入测试改动被判 `non_source_changes`。
- **缓存不吸收瞬时错误。** `runtime_error` 不入缓存、`None` 失败集合照常缓存（表示本次无法确认，也可能来自超时或截断）；超时与 Docker 端点进入缓存指纹。把 `runtime_error` 也缓存会让断隧道期间的判定永久污染后续阶段。
- **修复的单调接受不变量。** 只接受 `tier == 1` 意味着修复不能比种子更差：破坏复现的非空回退会被复现门禁拒绝，`RepairOutcome.patch` 置空。若放宽到 Tier 3，修复就退化成"撤销修复"。
- **早停省的是采样，不是正确性保证。** early 轨只锁定 Tier 1，Tier 2 候选仍继续采样；双门禁通过不等于官方通过（92.0% 精确率）。对比两轨时必须用同一组归档池（`--archived-pools`），否则采样方差会混入策略差异。

## 8. 源码导读与动手实验

| 顺序 | 阅读路径 | 带着这个问题读 |
| --- | --- | --- |
| 1 | [`models.py`](../../src/harness/eval/models.py) → [`runner.py`](../../src/harness/eval/runner.py) 的两个 `load_*_jsonl()` | 哪些字段在推理侧不可见？`test_modules` 从哪里提取？ |
| 2 | [`selector.py`](../../src/harness/eval/selector.py) 的 `verify_candidate()` → `CandidateVerdict.tier` → `rank_candidates()` | 每个状态分支对应哪个 Tier？排序键的每一项防什么？ |
| 3 | [`repair.py`](../../src/harness/eval/repair.py) → [`select_verified_patches.py`](../../scripts/select_verified_patches.py) | 种子条件、修复预算与缓存作用域怎样衔接？ |
| 4 | [`run_best_of_k.py`](../../scripts/run_best_of_k.py) → [`tests/test_best_of_k.py`](../../tests/test_best_of_k.py) | early 轨何时锁定？归档回放如何保证与在线采样同口径？ |
| 5 | [`run_swebench_eval.py`](../../scripts/run_swebench_eval.py) → [`audit_swebench_controls.py`](../../scripts/audit_swebench_controls.py) | 重试、sanity 与去噪分别在哪一层兜底？ |

从仓库根目录使用已安装项目的 `.venv`。以下命令只用测试替身与临时目录，无需模型凭据，不启动 Docker 或网络服务；测试禁用 pytest 缓存与字节码写入。两条命令均已实际运行通过。

```bash
env -i PATH="$PATH" .venv/bin/python -B -m pytest -p no:cacheprovider -o tmp_path_retention_policy=none -q tests/test_selector.py tests/test_repair.py
env -i PATH="$PATH" .venv/bin/python -B -m pytest -p no:cacheprovider -o tmp_path_retention_policy=none -q tests/test_best_of_k.py tests/test_week4_reproducers.py
```

第一条 29 项通过：模块匹配、失败解析、四级排序、评审回退与修复接受不变量全部用 Mock 运行时验证。第二条 9 项通过：`test_best_of_k.py` 以 `runpy` 加载编排脚本并替换 `subprocess.run`，`test_week4_reproducers.py` 用受保护字典验证零泄露导出。

## 9. 思考题

1. 某候选复现全部通过，但既有测试基线解析失败（`regression_status="unverified"`）。它落在哪个 Tier？若另一候选复现通过且带 1 项已知回归，两者谁排前？

   <details>
   <summary>参考思路</summary>

   前者 `reproduction_status="passed"` 且回归非 `clean`，落 Tier 2；后者已知回归直接落 Tier 4。`tier` 属性先检查 `regression_status == "regression"`，再检查复现通过。排序键第一项即 Tier，因此 Tier 2 胜出——未验证优于已知回归，这正是 `test_four_tiers_keep_usable_fallbacks_and_prefer_unverified_over_known_regression` 的断言。

   </details>

2. 一个复现脚本在干净基线上就返回 `True`，另一个在基线上抛出 `ModuleNotFoundError`。双门禁会怎么处理这道题的复现证据？为什么这样设计？

   <details>
   <summary>参考思路</summary>

   `check_baseline_reproducers()` 分别记 `passed` 与 `unverified`。`verify_candidate()` 要求**所有**复现的基线结果都是 `failed`，否则短路：回归 `clean` 时状态为 `reproduction_baseline_unverified`，候选无法凭复现进 Tier 1/2。基线已通过说明脚本没有演示 bug，崩溃说明脚本本身不可信——两者都不能作为"修复生效"的证据。

   </details>

3. 修复控制器把种子的回归全部清零，但代价是撤销了对原 issue 的修复。`repair_regression_candidate()` 会接受吗？如果接受条件放宽为"回归 clean 即可"，早停轨会发生什么？

   <details>
   <summary>参考思路</summary>

   不会。重验时复现门禁返回 `failed`，`repaired_verdict.tier == 3`，不满足 `accepted = repaired_verdict.tier == 1`，`patch` 置空、状态 `rejected_reproduction_failed`。若放宽为回归 clean，回退补丁会以 Tier 3 身份被接受甚至参与排序，可能影响最终回退选择。早停仍要求选中 Tier 1，Tier 3 无法提前锁定。

   </details>

---

上一讲：[08 · ReAct 控制器与只读 Explorer](08-agent-and-explorer.md) / 下一讲：[10 · MCP 双向协议](10-mcp.md)
