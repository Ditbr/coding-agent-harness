# Week 8（第八阶段）执行计划 · 技术白皮书、面试实证、演示与 v1.0.0

> 本周目标 · 将 Week 1–7 的代码、评测与实机证据整理成可复核的技术交付，完成面试实证库、看板演示、旗舰 README 和收官发布。
>
> 关联文档 · [总执行计划](../plan.md) · [Week 6 计划](week6-plan.md) · [Week 7 计划](week7-plan.md) · [项目进展](progress.md) · [技术白皮书](architecture-and-benchmark-report.md) · [面试实证库](interview-prep-evidence.md)
>
> 2026-12-07 · 🚧 进行中

## 一、设计背景与执行顺序

1. **先锁定证据口径**。从开发日志、修复台账、源码和合成基准归档交叉核对。同一指标标注题集、模型、版本、轨道和对照基线。单路通过率、归档选择结果、Oracle 并集和历史覆盖分别列示。
2. **再准备解释和展示**。面试题以源码路径、失败现象、对照指标和适用边界组织。README 和看板素材复用白皮书的同一组数字，演示与逐题样本使用可公开的脱敏内容。
3. **最后以同一候选提交验收和发布**。收官同步引用最终回归记录，按发布候选提交核对 GitHub、Gitee、版本标签与发布资产。

## 二、本周验收标准

| 阶段 | 验收条件 | 产物 |
| --- | --- | --- |
| Stage 1 · 技术白皮书 | 七章完整，五个反转案例可追溯，50 题消融、跨模型并集、6/6 实机审计和六条性能路径有明确来源。三份文档的相对链接与本地锚点、敏感信息和差异检查通过 | `docs/week8-plan.md`、`docs/architecture-and-benchmark-report.md`、总计划的关联链接与 Week 8 行 |
| Stage 2 · 面试 8+2 深挖题实证库 | 学习指南第 6.2 节八题逐一映射，增加零泄露和单因子归因两题。每题含直接回答、机制、实测对照、源码定位和适用边界，选取的模型轨迹已脱敏 | `docs/interview-prep-evidence.md` |
| Stage 3 · 看板高清截图与旗舰 README | README 展示总览、逐题矩阵和模型 Diff 两张截图，提供 ReAct／Explorer 回放入口和三组公开 CI 自愈记录。架构图、50 题曲线、跨模型矩阵和复现指引与白皮书一致 | README、两张高清截图 |
| Stage 4 · 最终封板、收官同步与 `v1.0.0` | 同一发布候选通过 Ruff、mypy、覆盖率、实机安全审计、Dashboard 与 CI dry-run 回归。GitHub/Gitee 主分支和标签指向验收提交，GitHub Release 可查看，收官记录含实测命令及结果 | 最终回归记录、收官同步、`v1.0.0` 标签和 Release |

## 三、Day 1–7 执行拆解

### Stage 1 · Day 1–2 · 技术白皮书（已完成）

- [x] 对照 Week 1–7 的日志与修复台账，检查当前 ACI、上下文、评测投影、筛选、沙箱调度、Dashboard 与 CI 源码。Week 2 和 Week 3 使用合卷开发日志。
- [x] 编写七章正文，纳入架构 Mermaid 图、五个反转案例、五代消融和 E1–E6 归因、三模型同配置对比及端到端实战表。
- [x] 添加总计划关联链接，并将总路线图 Week 8 行标为 `🚧 进行中`。
- [x] 检查文档链接、敏感信息和 Git 差异，并完成本地提交 `a27ca05`。`git show --stat HEAD` 确认该提交只含本计划、白皮书和 `plan.md`。Stage 1 的 Ruff、mypy、pytest 不适用。

### Stage 2 · Day 3–4 · 面试 8+2 深挖题实证库（已提交）

- [x] 按学习指南第 6.2 节逐题回答八道必问题，补齐评测数据泄露和单因子归因两题。十题均包含核心结论、实测对照与失败归因、源码行号和追问话术。 [面试实证库](interview-prep-evidence.md)
- [x] 对照 `a27ca05` 的 Git 对象检查全部源码范围与关键符号。缓存、沙箱、CI 与评分指标注明归档口径；另外复核万文件性能归档的六组输出摘要与正式实机审计的 6/6、零残留结果。
- [x] Python 核验通过，覆盖 10 道题的四段结构、106 处相对链接、69 段 HEAD 源码范围及 101 个关键符号或注释标记。敏感格式扫描和人工复核通过。`git diff --check` 及新文件差异检查通过。本地提交 `aada70f` 仅含实证库和本计划两份 Markdown。

### Stage 3 · Day 5 · 看板高清截图与旗舰 README（已完成，待 Review）

- [x] 从本地六组 Week 4 归档用 `dashboard export --include-trajectories diffs` 导出，通过回环 HTTP 用本机 Headless Chrome 渲染。导出包含 6 个 Run 和 210 份逐题详情，其中 210 份有轨迹。
- [x] [总览截图](assets/dashboard-overview.png)显示六组指标和 Pass@1／成本 Pareto 曲线。[对比截图](assets/dashboard-compare.png)显示 V0.3 与 V0.4 Preflight 的净增益矩阵、`django__django-13401` 的 FAIL → PASS 判定及双侧模型 Diff。两图均为 1440×1080。评分仅提取判定字段，截图中的 F2P／P2P 缺省值显示为短横线。可见文本扫描和逐图复核通过，临时 HTTP 服务及导出目录已清理。
- [x] [旗舰 README](../README.md)已加入架构图、五代消融与同 Harness 横评、Oracle 并集、真实看板、六项实机审计、六组性能对照与复现入口。三个公开 Draft PR 及对应的转绿 Actions 逐一核实。Stage 3 文件留在工作区供 Review。

### Stage 4 · Day 6–7 · 最终封板全回归、收官同步与发布

- [ ] 记录候选提交、Python 与 Docker 环境，执行全仓质量门禁、实机审计、万文件一致性、RepoMap 冒烟、Dashboard 导出及 CI 自愈 dry-run 定向回归。
- [ ] 汇总最终实测结果、Review 结论和复现命令，更新进展、周计划与总计划状态，核对发布说明及资产。
- [ ] Review 通过且进入发布操作后，为验收通过的提交创建 `v1.0.0`，同步 GitHub 与 Gitee。核对两个远端的主分支与标签指向、GitHub Release 及公开资产。

## 四、复核命令速查

### Stage 1 · 三份文档链接、敏感信息与工作区

在仓库根目录执行。脚本跳过围栏代码，检查相对 Markdown 链接和图片、引用式链接定义，以及 Markdown 目标的显式 ID 或标题锚点。

```bash
python3 - <<'PY'
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

docs = [Path(name) for name in (
    "docs/architecture-and-benchmark-report.md", "docs/week8-plan.md", "plan.md"
)]
destination = r'<([^>]+)>|((?:[^()\s]|\([^()\s]*\))+)'
links = re.compile(r'(?<!\\)\]\(\s*(?:' + destination + r')')
references = re.compile(r'^ {0,3}\[[^]]+\]:\s*(?:' + destination + r')')


def markdown_lines(path):
    fence = None
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if marker:
            run, rest = marker.groups()
            if fence is None:
                fence = run
            elif run.startswith(fence) and not rest.strip():
                fence = None
            continue
        if fence is None:
            yield number, line


def markdown_ids(path):
    ids = set()
    counts = {}
    for _, line in markdown_lines(path):
        ids.update(re.findall(r'\bid=["\x27]([^"\x27]+)["\x27]', line))
        heading = re.match(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            label = re.sub(r"<[^>]+>", "", heading[1]).casefold()
            slug = re.sub(r"[^\w -]", "", label).strip().replace(" ", "-")
            count = counts.get(slug, 0)
            ids.add(f"{slug}-{count}" if count else slug)
            counts[slug] = count + 1
    return ids


errors = []
checked = 0
for doc in docs:
    for number, line in markdown_lines(doc):
        for match in [*links.finditer(line), *references.finditer(line)]:
            dest = match[1] or match[2]
            url = urlsplit(dest)
            if url.scheme or url.netloc or url.path.startswith("/"):
                continue
            target = doc.parent / unquote(url.path) if url.path else doc
            fragment = unquote(url.fragment)
            checked += 1
            if not target.exists() or (
                fragment and target.suffix.lower() == ".md"
                and fragment not in markdown_ids(target)
            ):
                errors.append(f"{doc}:{number}: {dest}")
if errors:
    raise SystemExit("\n".join(errors))
print(f"{checked} relative Markdown links checked")
PY

git diff --check
git diff --no-index --check /dev/null docs/week8-plan.md || test "$?" -eq 1
git diff --no-index --check /dev/null docs/architecture-and-benchmark-report.md || test "$?" -eq 1
git status --short
```

敏感信息复核扫描两份新文档全文和 `plan.md` 新增行，包括代码块。检查真实 IPv4／IPv6、私钥头、服务商令牌格式和写成字面量的凭证赋值，对候选命中人工确认。回环地址、文档示例地址及 `<ECS_PUBLIC_IP>` 等占位符允许使用。检查现有工作区的未跟踪项与本阶段产物范围，Stage 1 已在本地提交。

### Stage 2 · 证据链接、关键符号与边界

在仓库根目录运行。实证库使用内联链接，每条源码链接在标签中标出路径、行号，以及用反引号括住的关键符号。脚本核对十题结构、全部相对链接、HEAD 中的行号及每个标注符号，并扫描实证库中的敏感格式。另以人工通读确认评测证据只涉及聚合数据、机制和脱敏行为。

```bash
python3 - <<'PYVERIFY'
import ipaddress
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

root = Path.cwd().resolve()
doc = root / "docs/interview-prep-evidence.md"
body = doc.read_text(encoding="utf-8")
links = re.compile(r"!?\[([^\[\]\n]+)\]\(([^()\s]+)\)")
span = re.compile(r"L([1-9]\d*)-L([1-9]\d*)")
relative = ranges = markers = 0


def git(*args):
    return subprocess.check_output(["git", *args], cwd=root, text=True)


@lru_cache(maxsize=None)
def head_lines(path):
    return git("show", f"HEAD:{path}").splitlines()


matches = list(links.finditer(body))
assert len(matches) == body.count("]("), "Unparsed inline link"
assert not re.search(r"(?m)^ {0,3}\[[^\]]+\]:|\]\[", body), "Use inline links"
for match in matches:
    label, destination = match.groups()
    url = urlsplit(destination)
    if url.scheme or url.netloc:
        continue
    assert not url.path.startswith("/"), destination
    path = (doc.parent / unquote(url.path)).resolve() if url.path else doc
    key = path.relative_to(root).as_posix()
    assert path.is_file() and git("cat-file", "-t", f"HEAD:{key}").strip() == "blob", key
    relative += 1
    fragment = unquote(url.fragment)
    if match_span := span.fullmatch(fragment):
        assert key.startswith(("src/", "tests/", "scripts/")), destination
        first, last = map(int, match_span.groups())
        lines = head_lines(key)
        assert 1 <= first <= last <= len(lines), destination
        assert label.startswith(f"{key} L{first}–L{last} · "), label
        named = re.findall(r"`([^`]+)`", label)
        assert named, f"Missing verification marker in {label}"
        excerpt = "\n".join(lines[first - 1:last])
        for item in named:
            assert item in excerpt, f"{item} is absent from {destination}"
        ranges += 1
        markers += len(named)
    elif fragment:
        assert key.startswith("docs/") or key == "fix.md", destination
        assert any(f'id="{fragment}"' in line for line in head_lines(key)), destination

questions = re.split(r"(?m)^## Q(\d+)[^\n]*\n", body)
assert questions[1::2] == [str(n) for n in range(1, 11)]
expected = [
    "30 秒核心结论", "本项目实测数据与对比", "源码精准定位", "面试官常见追问与防御话术",
]
for section in questions[2::2]:
    assert re.findall(r"(?m)^### (.+)$", section) == expected

for value in re.findall(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])|[0-9a-fA-F:]*:[0-9a-fA-F:]+", body):
    try:
        ipaddress.ip_address(value)
    except ValueError:
        continue
    raise AssertionError("IP address literal found")
for pattern in (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"\b(?:sk-[\w-]{16,}|gh[pousr]_[\w]{16,}|github_pat_[\w]{16,}|AKIA[A-Z0-9]{16}|xox[baprs]-[\w-]{12,})",
    r"(?i)\bBearer\s+[A-Za-z0-9_.-]{12,}",
    r"(?i)\b(?:api[_-]?key|token|secret|password)\s*[:=]\s*['\x22]?[A-Za-z0-9_./+-]{12,}",
    r"(?m)^\s*(?:diff --git |@@ -\d|\+\+\+ b/|['\x22]?(?:FAIL_TO_PASS|PASS_TO_PASS|test_patch)['\x22]?\s*[:=])",
):
    assert not re.search(pattern, body), "Credential or benchmark-answer format found"

print(f"10 questions, {relative} relative links, {ranges} HEAD ranges, {markers} markers checked")
print("Sensitive format scan passed")
PYVERIFY

git diff --check
git diff --no-index --check /dev/null docs/interview-prep-evidence.md || test "$?" -eq 1
git status --short
```

### Stage 3 · 看板导出

从本地归档准备临时 Run 根目录 `DASHBOARD_RUNS_DIR`，保留下面六个相对 ID。只复制模型生成侧的 `results.jsonl`、`predictions.jsonl` 和 `trajectories/`，保持各 Run 原有的平铺结构或 `agent/` 子目录结构。评分侧仅提取 `summary.json` 开头的聚合字段，以及 `score/instances/` 下逐题记录开头的 `instance_id`、`status`、`resolved`。用这些逐题判定重建 `summary.json` 的 `instances` 数组，其余评分数据留在原归档。V0.2 Core 的评分目录为平级的 `v02-core-score/`，其余为各 Run 的 `score/`。

```bash
.venv/bin/coding-harness dashboard export --runs-dir "$DASHBOARD_RUNS_DIR" \
  --runs week4/v01-baseline-50 week4/day3/v02-core \
  week4/day3/v03-reasoning-20261201-194301 week4/day3/v04-preflight-20261202-090116 \
  week4/day6/v03-glm-5.3-flash-50 week4/day6/v03-qwen3.8-reasoner-50 \
  --include-trajectories diffs --out "$DASHBOARD_EXPORT_DIR" --json
test -s "$DASHBOARD_EXPORT_DIR/index.html" && test -s "$DASHBOARD_EXPORT_DIR/data/manifest.json"
.venv/bin/python -m http.server 8765 --bind 127.0.0.1 --directory "$DASHBOARD_EXPORT_DIR"
```

以 1440×1080 视口截取 Overview，再在 Compare 选择 V0.3 和 V0.4 Preflight，选中 `+Net Gain` 与 `django__django-13401`，等待双侧 Diff 加载后截图。关闭临时服务并清理临时 Run 根目录、导出目录和浏览器配置目录。

### Stage 4 · 全回归与发布复核

```bash
.venv/bin/ruff check src tests scripts
.venv/bin/mypy --strict src/harness
.venv/bin/pytest --cov=harness --cov-report=term-missing --cov-fail-under=85 -q
.venv/bin/coding-harness repomap --repo . --max-tokens 400
DOCKER_CONTEXT=win-docker HARNESS_RUN_DOCKER_STRESS=1 \
  HARNESS_STRESS_IMAGE=ci-autofix-demo:stage6 HARNESS_STRESS_MEMORY=256m \
  .venv/bin/pytest tests/test_security_stress.py -m docker_stress -v
DOCKER_CONTEXT=win-docker .venv/bin/coding-harness pool status --json
.venv/bin/pytest tests/test_ci_healer.py tests/test_ci_webhook.py tests/test_dashboard_server.py -v
git diff --check
git status --short
```

Dashboard 使用 Stage 3 导出命令复验，万文件一致性使用白皮书第七章命令。发布后将下列命令返回的分支 SHA 和标签解引用 SHA 与验收提交比对。 [白皮书复现指引](architecture-and-benchmark-report.md)

```bash
git rev-parse HEAD 'v1.0.0^{commit}'
git ls-remote origin refs/heads/main refs/tags/v1.0.0 'refs/tags/v1.0.0^{}'
git ls-remote gitee refs/heads/main refs/tags/v1.0.0 'refs/tags/v1.0.0^{}'
gh release view v1.0.0 --json tagName,url,assets
```

## 五、数据与交付边界

- SWE-bench 证据限已公开记录的聚合指标与方法，禁止读取或引用官方参考补丁、官方评分测试清单及任何具体题目的官方补丁和测试细节。
- 文档、截图、录屏、轨迹摘录均须剔除密钥、令牌和真实服务器 IP。
- Stage 1 改动范围仅为本计划、白皮书和 `plan.md` 的两处指定内容。后续阶段的产物与命令按阶段执行。
