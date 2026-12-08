"use strict";

const desktop = window.harnessDesktop;
const byId = id => document.getElementById(id);
const wait = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));
const tabs = [...document.querySelectorAll("#tabs [role=tab]")];
const money = new Intl.NumberFormat("zh-CN", {
  style: "currency", currency: "CNY", minimumFractionDigits: 4, maximumFractionDigits: 4,
});
const percent = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 1 });
const statuses = {
  running: "运行中", cancelling: "正在停止", cancelled: "已停止", success: "已完成",
  finished: "已完成", error: "失败", budget_exceeded: "达到费用上限",
  max_steps: "达到步数上限", loop_detected: "检测到循环",
};
let session;
let activePanel = "solve";
let activeJob;
let pending = false;
let cancelPending = false;
let usdToCny = 0;
let configRequest = 0;
let poolRequest = 0;
let dashboardOrigin;
let loadedPool = false;

function message(id, value = "", error = false) {
  const target = byId(id);
  target.textContent = value;
  target.classList.toggle("error", error);
}

function errorMessage(error) {
  // IPC may prefix the message with the channel name.
  return error.message.replace(/^Error invoking remote method '[^']+': (?:Error: )?/, "");
}

async function api(route, { data, cursor } = {}) {
  if (!session?.token) throw new Error("请先连接 Harness 工作区。");
  const headers = { "X-Harness-Token": session.token };
  if (cursor !== undefined) headers["Last-Event-ID"] = String(cursor);
  if (data !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch("/api/studio/" + route, {
    method: data === undefined ? "GET" : "POST",
    headers,
    body: data === undefined ? undefined : JSON.stringify(data),
    cache: "no-store",
  });
  if (!response.ok) {
    const problem = await response.json().catch(() => null);
    throw new Error(problem?.error ?? "Harness 请求失败（" + response.status + "）。");
  }
  return response;
}

async function jsonApi(route, options) {
  return (await api(route, options)).json();
}

function updateControls() {
  const busy = pending || Boolean(activeJob);
  byId("start").disabled = busy;
  byId("stop").disabled = !activeJob || cancelPending || activeJob.status === "cancelling";
  byId("choose-workspace").disabled = busy;
  byId("apply-workspace").disabled = busy;
  byId("workspace").readOnly = busy;
}

function updateConnectionControls() {
  byId("discover").disabled = !session?.token;
  byId("refresh-pool").disabled = !session?.token;
  byId("refresh-dashboard").disabled = !session?.apiBaseUrl;
  byId("preview-gc").disabled = !session?.token;
  byId("execute-gc").disabled = !session?.token;
}

function renderMetrics(job = {}) {
  byId("job-state").textContent = statuses[job.status] ?? job.status ?? "空闲";
  byId("job-steps").textContent = job.steps ?? 0;
  byId("job-cache").textContent = job.cache_hit_rate == null ? "—" : percent.format(job.cache_hit_rate);
  byId("job-cost").textContent = money.format(job.cost_cny ?? 0);
}

function showOutput(diff) {
  byId("events").hidden = diff;
  byId("diff").hidden = !diff;
  byId("show-events").setAttribute("aria-pressed", String(!diff));
  byId("show-diff").setAttribute("aria-pressed", String(diff));
}

function resetOutput() {
  const empty = document.createElement("p");
  empty.className = "empty";
  empty.textContent = "正在等待 Solve 事件。";
  byId("events").replaceChildren(empty);
  renderDiff("");
}

function renderDiff(patch) {
  const panel = byId("diff");
  if (!patch) {
    panel.textContent = "暂无 Git Diff。";
    return;
  }
  const lines = document.createDocumentFragment();
  for (const line of patch.replace(/\n$/, "").split("\n")) {
    const element = document.createElement("span");
    if (/^(?:diff --git |index |--- |\+\+\+ )/.test(line)) element.className = "file";
    else if (line.startsWith("+")) element.className = "add";
    else if (line.startsWith("-")) element.className = "remove";
    else if (line.startsWith("@@")) element.className = "hunk";
    element.textContent = line;
    lines.append(element);
  }
  panel.replaceChildren(lines);
}

function addEvent(label, kind, step, text) {
  const log = byId("events");
  log.querySelector(".empty")?.remove();
  const follow = log.scrollHeight - log.scrollTop - log.clientHeight < 48;
  const entry = document.createElement("article");
  entry.classList.add("event", kind);
  const heading = document.createElement("h3");
  heading.textContent = "Step " + step + " · " + label;
  const content = document.createElement("pre");
  content.textContent = text;
  entry.append(heading, content);
  log.append(entry);
  if (follow) log.scrollTop = log.scrollHeight;
}

function eventContent(event) {
  const fields = event.payload ?? {};
  const explorer = event.event_type.startsWith("explorer_");
  const kind = event.event_type.replace(/^explorer_/, "");
  const scope = explorer ? "Explorer · " : "";
  const tool = fields.tool ? " · " + fields.tool : "";
  if (kind === "llm_response") {
    const calls = fields.tool_calls?.map(call => call.name).filter(Boolean).join(", ");
    return [scope + "Thought", "thought", fields.content || (calls ? "工具调用 · " + calls : fields.finish_reason ?? "")];
  }
  if (kind === "action") {
    const args = JSON.stringify(fields.args ?? fields.arguments ?? {}, null, 2);
    return [scope + "Action" + tool, "action", [fields.thought, args].filter(Boolean).join("\n")];
  }
  if (kind === "observation") {
    return [scope + "Observation" + tool, fields.status === "error" ? "error" : "observation",
      [fields.status, fields.content, fields.truncated ? "输出已截断" : ""].filter(Boolean).join("\n")];
  }
  return [event.event_type, kind === "error" ? "error" : "observation",
    fields.message ?? fields.summary ?? JSON.stringify(fields, null, 2)];
}

function jobRoute(job) {
  return "solve/jobs/" + encodeURIComponent(job.id);
}

function scheduleDiff(job) {
  if (job.diffTimer || job.diffLoading) return;
  job.diffTimer = setTimeout(async () => {
    job.diffTimer = null;
    job.diffLoading = true;
    try {
      const snapshot = await jsonApi(jobRoute(job));
      if (activeJob === job) renderDiff(snapshot.patch);
    } catch {
      // The terminal snapshot will include the final patch.
    } finally {
      job.diffLoading = false;
    }
  }, 350);
}

function onSolveEvent(job, event) {
  const [label, kind, content] = eventContent(event);
  addEvent(label, kind, event.step, content);

  job.steps = Math.max(job.steps, event.step);
  job.prompt += event.usage?.prompt_tokens ?? 0;
  job.cached += event.usage?.cached_tokens ?? 0;
  job.cost += event.usage?.cost_usd ?? 0;
  renderMetrics({
    status: job.status,
    steps: job.steps,
    cache_hit_rate: job.prompt ? job.cached / job.prompt : null,
    cost_cny: job.cost * usdToCny,
  });
  if (event.event_type === "observation") scheduleDiff(job);
}

async function readEvents(job) {
  const response = await api(jobRoute(job) + "/events", { cursor: job.cursor });
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) return null;
      buffer += value;
      let boundary;
      while ((boundary = /\r?\n\r?\n/.exec(buffer))) {
        const frame = buffer.slice(0, boundary.index);
        buffer = buffer.slice(boundary.index + boundary[0].length);
        let eventName;
        let cursor;
        const lines = [];
        for (const line of frame.split(/\r?\n/)) {
          if (line.startsWith("id:")) cursor = line.slice(3).trim();
          if (line.startsWith("event:")) eventName = line.slice(6).trim();
          if (line.startsWith("data:")) lines.push(line.slice(5).replace(/^ /, ""));
        }
        if (!lines.length) continue;
        const data = JSON.parse(lines.join("\n"));
        if (eventName === "done") return data;
        onSolveEvent(job, data);
        if (cursor) job.cursor = cursor;
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

function finishJob(job, snapshot) {
  clearTimeout(job.diffTimer);
  activeJob = null;
  cancelPending = false;
  renderMetrics(snapshot);
  renderDiff(snapshot.patch);
  const results = [snapshot.summary, ...new Set(snapshot.errors ?? [])].filter(Boolean);
  message("solve-message", results.join("\n"), snapshot.status === "error");
  updateControls();
}

async function followJob(snapshot) {
  const job = {
    id: snapshot.job_id, status: snapshot.status, cursor: "0",
    steps: 0, prompt: 0, cached: 0, cost: 0,
  };
  activeJob = job;
  resetOutput();
  renderMetrics(snapshot);
  updateControls();
  let consecutiveErrors = 0;
  while (activeJob === job) {
    const cursor = job.cursor;
    try {
      const final = await readEvents(job);
      if (final) {
        finishJob(job, final);
        return;
      }
    } catch {
      // Resume from the last consumed event ID after a transport failure.
    }
    consecutiveErrors = cursor === job.cursor ? consecutiveErrors + 1 : 0;
    try {
      const latest = await jsonApi(jobRoute(job));
      if (latest.finished_at) {
        finishJob(job, latest);
        return;
      }
      job.status = latest.status;
      renderMetrics(latest);
      updateControls();
    } catch (error) {
      if (consecutiveErrors >= 3) {
        clearTimeout(job.diffTimer);
        activeJob = null;
        cancelPending = false;
        renderMetrics({ status: "error", steps: job.steps });
        message("solve-message", errorMessage(error), true);
        updateControls();
        return;
      }
    }
    message("solve-message", "事件流已断开，正在重连。");
    await wait(Math.min(3000, 250 * 2 ** consecutiveErrors));
    if (activeJob === job) message("solve-message");
  }
}

async function refreshStatus() {
  const ready = Boolean(session?.token);
  byId("connection").classList.toggle("ready", ready);
  message("connection", ready ? "Harness 已连接" : "请选择 Harness 工作区");
  updateControls();
  updateConnectionControls();
  if (!ready) return;
  try {
    const status = await jsonApi("status");
    usdToCny = status.usd_to_cny;
    message("connection", status.llm_configured ? "Harness 已连接" : "Harness 已连接 · LLM 未配置");
    byId("hub-config").value = status.default_mcp_config ?? "";
    if (status.active_job) void followJob(status.active_job);
  } catch (error) {
    byId("connection").classList.remove("ready");
    message("connection", errorMessage(error), true);
  }
}

async function changeWorkspace(directory) {
  if (!directory || pending || activeJob) return;
  pending = true;
  updateControls();
  try {
    session = await desktop.setWorkspace(directory);
    byId("workspace").value = session.workspaceDir;
    byId("hub-config").value = "";
    byId("tools").replaceChildren();
    byId("containers").replaceChildren();
    byId("client-config").textContent = "";
    byId("copy-config").disabled = true;
    byId("discover-errors").hidden = true;
    byId("gc-result").hidden = true;
    configRequest++;
    poolRequest++;
    for (const id of ["discover-message", "config-message", "pool-status", "gc-message"]) message(id);
    loadedPool = false;
    byId("events").replaceChildren();
    renderMetrics();
    renderDiff("");
    message("solve-message", "工作区已连接。");
    await refreshStatus();
  } catch (error) {
    message("solve-message", errorMessage(error), true);
  } finally {
    pending = false;
    updateControls();
  }
}

function openDashboard(force = false) {
  const frame = byId("dashboard-frame");
  const url = session?.apiBaseUrl;
  frame.hidden = !url;
  message("dashboard-message", url ? "" : "连接 Harness 工作区后即可打开 Dashboard。");
  if (url && (force || url !== dashboardOrigin)) {
    frame.src = url + "/dashboard";
    dashboardOrigin = url;
  }
}

function fillTable(id, rows, placeholders) {
  const tbody = byId(id);
  const fragment = document.createDocumentFragment();
  if (!rows.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.className = "empty";
    cell.colSpan = placeholders.columns;
    cell.textContent = placeholders.message;
    row.append(cell);
    fragment.append(row);
  }
  for (const values of rows) {
    const row = document.createElement("tr");
    for (const [index, value] of values.entries()) {
      const cell = document.createElement("td");
      if (index === 0) cell.className = "code";
      cell.textContent = value ?? "—";
      row.append(cell);
    }
    fragment.append(row);
  }
  tbody.replaceChildren(fragment);
}

async function generateConfig() {
  const generation = ++configRequest;
  const format = byId("client-format").value;
  const output = byId("client-config");
  output.textContent = "";
  byId("copy-config").disabled = true;
  if (!session?.token) {
    message("config-message", "请先连接 Harness 工作区。");
    return;
  }
  const query = new URLSearchParams({ format, allow_write: byId("client-access").value });
  message("config-message", "正在生成配置…");
  try {
    const response = await api("mcp/config-example?" + query);
    const config = format === "json" ? JSON.stringify(await response.json(), null, 2) : await response.text();
    if (generation !== configRequest) return;
    output.textContent = config;
    byId("copy-config").disabled = !config;
    message("config-message");
  } catch (error) {
    if (generation === configRequest) message("config-message", errorMessage(error), true);
  }
}

async function refreshPool() {
  const generation = ++poolRequest;
  const button = byId("refresh-pool");
  button.disabled = true;
  message("pool-status", "正在检查当前 Docker 连接…");
  try {
    const state = await jsonApi("pool/status");
    if (generation !== poolRequest) return;
    const health = state.docker_reachable ? "可连接" : "不可连接";
    const version = state.server_version ? " · Docker " + state.server_version : "";
    const counts = "运行 " + state.running + " · 退出 " + state.exited + " · 失效 " + state.dead + " · 共 " + state.total;
    message("pool-status", "当前 Docker 连接（本地或远端） · " + health + version + " · " + counts +
      (state.error ? "\n" + state.error : ""), Boolean(state.error) || !state.docker_reachable);
    const rows = state.containers.map(container => [
      container.name, container.id, container.state, container.status,
      container.created_at == null ? "—" : new Date(container.created_at * 1000).toLocaleString("zh-CN"),
    ]);
    fillTable("containers", rows, { columns: 5, message: "未返回受管容器。" });
    loadedPool = true;
  } catch (error) {
    if (generation === poolRequest) message("pool-status", errorMessage(error), true);
  } finally {
    if (generation === poolRequest) button.disabled = !session?.token;
  }
}

function selectTab(tab, focus = false) {
  activePanel = tab.dataset.panel;
  for (const item of tabs) {
    const selected = tab === item;
    item.setAttribute("aria-selected", String(selected));
    item.tabIndex = selected ? 0 : -1;
    byId(item.dataset.panel).hidden = !selected;
  }
  if (focus) tab.focus();
  if (activePanel === "dashboard") openDashboard();
  if (activePanel === "mcp") void generateConfig();
  if (activePanel === "pool" && !loadedPool) void refreshPool();
}

for (const [button, input, picker, errorTarget] of [
  ["choose-workspace", "workspace", "pickDirectory", "solve-message"],
  ["choose-solve-mcp", "solve-mcp", "pickFile", "solve-message"],
  ["choose-hub-mcp", "hub-config", "pickFile", "discover-message"],
]) {
  byId(button).addEventListener("click", async () => {
    try {
      const selected = await desktop[picker]();
      if (!selected) return;
      byId(input).value = selected;
      if (input === "workspace") await changeWorkspace(selected);
    } catch (error) {
      message(errorTarget, errorMessage(error), true);
    }
  });
}

byId("apply-workspace").addEventListener("click", () => changeWorkspace(byId("workspace").value.trim()));
byId("show-events").addEventListener("click", () => showOutput(false));
byId("show-diff").addEventListener("click", () => {
  showOutput(true);
  if (activeJob) scheduleDiff(activeJob);
});

byId("solve-form").addEventListener("submit", async event => {
  event.preventDefault();
  if (pending || activeJob) return;
  const workspace = byId("workspace").value.trim();
  if (!workspace) {
    message("solve-message", "请输入或选择仓库目录。", true);
    return;
  }
  if (workspace !== session?.workspaceDir) {
    await changeWorkspace(workspace);
    if (session?.workspaceDir !== byId("workspace").value.trim() || activeJob) return;
  }
  const task = byId("task").value.trim();
  if (!task) {
    message("solve-message", "请输入任务描述。", true);
    return;
  }

  pending = true;
  updateControls();
  message("solve-message", "正在启动 Solve…");
  const data = {
    task,
    with_repomap_tool: byId("repomap").checked,
    explorer_mode: byId("explorer").checked ? "preflight" : null,
    with_verification: byId("verification").checked,
    with_compaction: byId("compaction").checked,
    thinking: byId("thinking").value,
    mcp_strict: byId("solve-strict").checked,
  };
  if (byId("max-steps").value) data.max_steps = byId("max-steps").valueAsNumber;
  if (byId("max-cost").value) data.max_cost_usd = byId("max-cost").valueAsNumber;
  if (byId("solve-mcp").value.trim()) data.mcp_config = byId("solve-mcp").value.trim();
  try {
    const job = await jsonApi("solve/start", { data });
    showOutput(false);
    message("solve-message");
    void followJob(job);
  } catch (error) {
    message("solve-message", errorMessage(error), true);
  } finally {
    pending = false;
    updateControls();
  }
});

byId("stop").addEventListener("click", async () => {
  if (!activeJob || cancelPending) return;
  const job = activeJob;
  cancelPending = true;
  updateControls();
  try {
    const snapshot = await jsonApi(jobRoute(job) + "/cancel", { data: {} });
    if (activeJob === job) {
      job.status = snapshot.status;
      renderMetrics(snapshot);
      message("solve-message", "已请求停止，正在回收任务资源。");
    }
  } catch (error) {
    if (activeJob === job) message("solve-message", errorMessage(error), true);
  } finally {
    cancelPending = false;
    updateControls();
  }
});

byId("refresh-dashboard").addEventListener("click", () => openDashboard(true));

byId("discover-form").addEventListener("submit", async event => {
  event.preventDefault();
  const current = session;
  const button = byId("discover");
  const errors = byId("discover-errors");
  const configPath = byId("hub-config").value.trim();
  if (!configPath) {
    message("discover-message", "请选择 .mcp.json 文件。", true);
    return;
  }
  button.disabled = true;
  errors.hidden = true;
  byId("tools").replaceChildren();
  message("discover-message", "正在发现工具…");
  try {
    const result = await jsonApi("mcp/discover", {
      data: { config_path: configPath, strict: byId("hub-strict").checked },
    });
    if (current !== session) return;
    const rows = result.tools.map(item => {
      const tool = item.function ?? item;
      const properties = Object.keys(tool.parameters?.properties ?? {});
      return [tool.name, tool.description, properties.join("、") || "—"];
    });
    fillTable("tools", rows, { columns: 3, message: "未发现工具。" });
    const failures = Object.entries(result.errors ?? {});
    errors.hidden = !failures.length;
    errors.textContent = failures.map(([server, problem]) => server + " · " + problem).join("\n");
    message("discover-message", result.server_count + " 个服务器 · " + rows.length + " 个工具 · " + failures.length + " 个错误");
  } catch (error) {
    if (current === session) message("discover-message", errorMessage(error), true);
  } finally {
    if (current === session) button.disabled = !session?.token;
  }
});

for (const id of ["client-access", "client-format"]) byId(id).addEventListener("change", generateConfig);
byId("copy-config").addEventListener("click", async () => {
  try {
    await desktop.copyText(byId("client-config").textContent);
    message("config-message", "配置已复制。");
  } catch (error) {
    message("config-message", errorMessage(error), true);
  }
});

byId("refresh-pool").addEventListener("click", refreshPool);
byId("gc-form").addEventListener("submit", async event => {
  event.preventDefault();
  const current = session;
  const dryRun = event.submitter?.value !== "execute";
  const resultView = byId("gc-result");
  byId("preview-gc").disabled = true;
  byId("execute-gc").disabled = true;
  resultView.hidden = true;
  message("gc-message", dryRun ? "正在预览…" : "正在回收…");
  try {
    const report = await jsonApi("pool/gc", {
      data: { dry_run: dryRun, max_age: byId("max-age").valueAsNumber },
    });
    if (current !== session) return;
    const detail = [];
    if (report.matched.length) detail.push("匹配\n" + report.matched.join("\n"));
    if (report.removed.length) detail.push("已移除\n" + report.removed.join("\n"));
    if (report.skipped_active.length) detail.push("已跳过\n" + report.skipped_active.join("\n"));
    if (report.errors.length) detail.push("错误\n" + report.errors.join("\n"));
    resultView.textContent = detail.join("\n\n");
    resultView.hidden = !detail.length;
    message("gc-message", "扫描 " + report.scanned + " · 匹配 " + report.matched.length +
      " · 移除 " + report.removed.length + " · 错误 " + report.errors.length, Boolean(report.errors.length));
    if (!dryRun) await refreshPool();
  } catch (error) {
    if (current === session) message("gc-message", errorMessage(error), true);
  } finally {
    if (current === session) {
      byId("preview-gc").disabled = !session?.token;
      byId("execute-gc").disabled = !session?.token;
    }
  }
});

for (const tab of tabs) tab.addEventListener("click", () => selectTab(tab));
byId("tabs").addEventListener("keydown", event => {
  const index = tabs.findIndex(tab => tab.dataset.panel === activePanel);
  const next = {
    ArrowDown: (index + 1) % tabs.length, ArrowUp: (index + tabs.length - 1) % tabs.length,
    Home: 0, End: tabs.length - 1,
  }[event.key];
  if (next === undefined) return;
  event.preventDefault();
  selectTab(tabs[next], true);
});

async function initialize() {
  updateControls();
  updateConnectionControls();
  try {
    session = await desktop.getSession();
    byId("workspace").value = session.workspaceDir ?? "";
    await refreshStatus();
  } catch (error) {
    message("connection", errorMessage(error), true);
  }
}

void initialize();
