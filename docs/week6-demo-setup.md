# Week 6 Stage 6 GitHub Demo 演练

## 1. 创建 Demo 仓库并确认基线 CI 转绿

用已登录的 GitHub CLI 操作，先确认 `gh auth status` 和 `gh auth setup-git` 均成功。将示例 owner 改为自己的 GitHub 用户或组织。下面在 Harness 仓库之外创建独立的公开 Demo，使用 GitHub Free 也能验收 Draft PR。Demo 只使用下方的自造样例。 [GitHub Draft PR 支持范围](https://docs.github.com/en/rest/pulls/pulls)

```bash
DEMO_REPO=Ditbr/ci-autofix-demo
DEMO_DIR="$HOME/ci-autofix-demo"
mkdir "$DEMO_DIR" && cd "$DEMO_DIR" || exit 1
git init -b main
mkdir -p .github/workflows

cat > pricing.py <<'PY'
def subtotal(prices):
    return sum(prices)


def shipping_fee(order_total):
    return 0 if order_total >= 100 else 10
PY

cat > receipt.py <<'PY'
from pricing import shipping_fee, subtotal


def receipt_total(prices):
    order_total = subtotal(prices)
    return order_total + shipping_fee(order_total)
PY

cat > test_pricing.py <<'PY'
from pricing import shipping_fee, subtotal
from receipt import receipt_total


def test_subtotal_adds_all_prices():
    assert subtotal([30, 40]) == 70


def test_shipping_threshold():
    assert shipping_fee(99) == 10
    assert shipping_fee(100) == 0
    assert shipping_fee(101) == 0


def test_receipt_includes_shipping():
    assert receipt_total([30, 40]) == 80
PY

printf '%s\n' 'pytest==8.4.2' > requirements.txt

cat > .github/workflows/ci.yml <<'YAML'
name: CI
'on':
  push:
    branches: [main, 'demo/**']
  pull_request:
    branches: ['demo/**']
permissions:
  contents: read
jobs:
  pytest:
    if: github.event_name == 'push' || github.event.pull_request.head.repo.full_name == github.repository
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v6
        with:
          persist-credentials: false
      - uses: actions/setup-python@v6
        with:
          python-version: '3.12'
      - run: python -m pip install -r requirements.txt
      - run: pytest -q
YAML

git add pricing.py receipt.py test_pricing.py requirements.txt .github/workflows/ci.yml
git commit -m "Add passing CI demo baseline"
gh repo create "$DEMO_REPO" --public --source . --remote origin --push
```

在 Demo 的 **Actions → CI** 确认 `main` 的首个 Run 为 `success`。故障分支 `demo/*` 由 push 触发 CI，Draft PR 打开后由 `pull_request` 触发 CI。 [GitHub Actions Python 示例](https://docs.github.com/en/actions/tutorials/build-and-test-code/python)

## 2. 准备本机凭据和沙箱镜像

在 GitHub **Settings → Developer settings → Personal access tokens → Fine-grained tokens** 生成短期 PAT。将 **Resource owner** 设为 Demo 所有者，在 **Only select repositories** 下仅选择 Demo 仓库。仓库权限设为 **Actions: Read**、**Contents: Write**、**Pull requests: Write**，保留自动附带的 **Metadata: Read**。如组织要求审批，待批准后再演练。 [GitHub PAT 指南](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)

在本机 Harness 根目录执行。保留已有 `.env` 和 LLM 网关配置，在本地编辑器中把 PAT 和生成的随机值分别填入 `GITHUB_TOKEN` 和 `GITHUB_WEBHOOK_SECRET`。在第三节的 GitHub Webhook 配置中使用同一个随机值。

```bash
test -f .env || (umask 077 && cp .env.example .env)
chmod 600 .env
openssl rand -hex 32
```

在同一个 `.env` 中填好 `LLM_API_KEY`（或 `LLM_API_KEYS`）及对应网关配置，设置 `CI_ALLOWED_REPOS` 为实际 Demo 仓库全名，并将 `CI_AUTOFIX_IMAGE` 设为 `ci-autofix-demo:stage6`。激活已安装 `coding-harness` 的环境。若需安装，在 Python 3.11+ 虚拟环境中运行 `python -m pip install -e '.[docker]'`。沙箱禁网，先在 Harness 实际使用的 Docker daemon 构建带 Git 和 pytest 的镜像。下面以本机 daemon 为例，准备镜像、运行 Harness 和验收容器须使用同一 daemon。

```bash
set -a
source ./.env
set +a

docker build -t "$CI_AUTOFIX_IMAGE" - <<'DOCKERFILE'
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir pytest==8.4.2
DOCKERFILE

docker run --rm --network none "$CI_AUTOFIX_IMAGE" sh -c 'git --version && pytest --version'
coding-harness pool status --json
```

确认 Docker 可达，且演练前受管容器 `total` 为 `0`。

## 3. 配置 ECS 反向隧道与 HTTPS

使用已有阿里云 ECS。把演练域名的 DNS 指向 ECS，确保安全组和防火墙允许 Caddy 使用 TCP 80/443。SSH 账号需允许远程端口转发，ECS 上的 8780 保持仅回环可达。若采用单次核验，可跳过本节。

在本机另开终端，替换 SSH 登录名和主机占位符后执行，保留前台会话。

```bash
ssh -NT -R 127.0.0.1:8780:127.0.0.1:8780 \
  -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 \
  -o ServerAliveCountMax=3 ecs-user@ecs.example.com
```

在 ECS 的 Caddy 配置中加入站点块，将域名替换为演练域名。代理保留 Webhook 路径、请求体及签名头。

```caddyfile
webhook.example.com {
    reverse_proxy /webhook/github 127.0.0.1:8780
}
```

若现有 Caddy 服务使用 `/etc/caddy/Caddyfile`，在 ECS 执行以下命令加载配置。 [Caddy 自动 HTTPS](https://caddyserver.com/docs/automatic-https) · [Caddy 反向代理](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy)

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

启动下一节的本机服务后，在 Demo 的 **Settings → Webhooks → Add webhook** 填写 Payload URL `https://webhook.example.com/webhook/github`（替换域名），Content type 选 `application/json`，Secret 填本地生成的值，保留 SSL verification 和 Active。选择 **Let me select individual events → Workflow runs**，仅订阅该事件。保存后在 **Recent Deliveries** 确认 `ping` 收到 HTTP 202，响应为 `ignored`。 [GitHub Webhook 创建指南](https://docs.github.com/en/webhooks/using-webhooks/creating-webhooks) · [Workflow run 事件](https://docs.github.com/en/webhooks/webhook-events-and-payloads#workflow_run)

## 4. 启动本机服务或单次核验

在加载了本地 `.env` 的 Harness 终端执行。将报告写到 Harness 仓库之外。

```bash
DEMO_RESULTS="$HOME/week6-demo-results"
coding-harness ci serve --host 127.0.0.1 --port 8780 \
  --allowed-repos "$CI_ALLOWED_REPOS" --image "$CI_AUTOFIX_IMAGE" \
  --regression-cmd "pytest -q" --create-pr --out-dir "$DEMO_RESULTS/webhook"
```

在本机另开终端运行 `curl -fsS http://127.0.0.1:8780/healthz`，确认 `status` 为 `ok`。每轮故障 CI 结束后，在 GitHub **Recent Deliveries** 找到相同 Run ID 的 `workflow_run` 失败完成事件，确认 HTTP 202 且响应为 `queued`。

没有公网 Webhook 时，每轮等故障 Run 结束后，从失败 Run URL 的 `/actions/runs/` 后取数字 ID，手动输入该 ID 和该轮故障分支。单次核验使用同一个镜像与回归命令，并显式指定 PR 的 base 分支。每个 Run 选用一种触发方式。

```bash
# 在 Harness 根目录执行，先加载 .env 并激活 CLI 环境。
DEMO_RESULTS="$HOME/week6-demo-results"
printf 'Failed Run ID: '
read -r RUN_ID
printf 'Base branch (demo/logic, demo/boundary or demo/interface): '
read -r DEMO_BASE_BRANCH
coding-harness ci heal --repo "$CI_ALLOWED_REPOS" --run-id "$RUN_ID" \
  --base-branch "$DEMO_BASE_BRANCH" --image "$CI_AUTOFIX_IMAGE" \
  --regression-cmd "pytest -q" --create-pr --json \
  --out-dir "$DEMO_RESULTS/manual/$RUN_ID"
```

## 5. 依次推送三个故障并记录终态

回到 Demo 工作目录。逐块执行，每轮完成下方验收后再执行下一块。三条分支均基于绿色的 `origin/main`，修复 PR 的 base 为本轮故障分支。

**逻辑 Bug**。把求和误改为取最大值，单元测试和收据测试应失败。

```bash
git fetch origin main
git switch -c demo/logic origin/main
python3 - <<'PY'
from pathlib import Path

path = Path("pricing.py")
path.write_text(path.read_text().replace("return sum(prices)", "return max(prices)"))
PY
git add pricing.py
git commit -m "Demo logic regression in subtotal"
git push -u origin demo/logic
```

**边界回归**。满 100 免运费被误改为超过 100 才免运费，阈值测试应在 100 处失败。

```bash
git switch -c demo/boundary origin/main
python3 - <<'PY'
from pathlib import Path

path = Path("pricing.py")
path.write_text(path.read_text().replace("order_total >= 100", "order_total > 100"))
PY
git add pricing.py
git commit -m "Demo off-by-one shipping threshold"
git push -u origin demo/boundary
```

**多文件接口破坏**。被调用方新增必填参数，调用方错误地展开价格列表。直接调用测试和收据集成测试都应失败。

```bash
git switch -c demo/interface origin/main
python3 - <<'PY'
from pathlib import Path

pricing = Path("pricing.py")
pricing.write_text(pricing.read_text().replace("def subtotal(prices):", "def subtotal(prices, currency):"))
receipt = Path("receipt.py")
receipt.write_text(receipt.read_text().replace("subtotal(prices)", "subtotal(*prices)"))
PY
git add pricing.py receipt.py
git commit -m "Demo incompatible subtotal API and receipt call"
git push -u origin demo/interface
```

每轮确认 GitHub 原始 Run 的结论为 `failure`，并记录 Run URL。等 Harness 创建 `ci-autofix/<run-id>` 的 Draft PR 后，确认 base、修复范围和 PR **Checks → CI / pytest** 已转绿，记录该 Run URL。步数和人民币费用从 PR 正文或 `report.json` 的 `steps`、`cost_cny` 获取。Webhook 模式的报告位于 `$DEMO_RESULTS/webhook/<owner>/<repo>/<run-id>/report.json`，单次模式位于 `$DEMO_RESULTS/manual/<run-id>/report.json`。成功状态为 `fixed_pr_created`。

Webhook 模式等本机 `/healthz` 的 `queue_depth` 和 `in_flight` 均为 `0` 后，在使用同一 Docker daemon 的 Harness 终端执行容器检查。单次模式在命令退出后执行。三轮结束后停用 Demo Webhook，用 Ctrl-C 停止本机服务和 SSH 隧道，再执行一次容器检查。

```bash
coding-harness pool status --json
docker ps -a --filter 'label=coding-harness.managed=true' --format '{{.ID}} {{.Status}}'
```

验收通过时，`docker_reachable` 为 `true`、`total` 为 `0`，且 `docker ps -a` 无输出。

| 故障 / 分支 | 触发方式及响应 | 失败 Run URL | 自动 Draft PR URL | PR CI 状态及 Run URL | 步数 | 费用（CNY） | 终态受管容器数 |
| --- | --- | --- | --- | --- | ---: | ---: | ---: |
| 逻辑 Bug / `demo/logic` | 待填写 | 待填写 | 待填写 | 待填写 | — | — | — |
| 边界回归 / `demo/boundary` | 待填写 | 待填写 | 待填写 | 待填写 | — | — | — |
| 多文件接口破坏 / `demo/interface` | 待填写 | 待填写 | 待填写 | 待填写 | — | — | — |

最终容器复查时间、Docker 可达状态和受管容器总数均待填写，验收目标为 **0 残留**。
