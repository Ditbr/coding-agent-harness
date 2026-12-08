"use strict";

const desktop = window.harnessDesktop;
const { t, getLang, setLang, applyDomTranslations } = window.HarnessI18n;
const byId = id => document.getElementById(id);
const tabs = [...document.querySelectorAll("#tabs [role=tab]")];
const messages = new Map();
const statusKeys = {
  running: "running", cancelling: "cancelling", cancelled: "cancelled",
  success: "success", finished: "success", error: "error", budget_exceeded: "budget_exceeded",
  max_steps: "max_steps", loop_detected: "loop_detected",
};
let session;
let workspaceRequests = new AbortController();
let activePanel = "solve";
let jobs = [];
let jobsRequest = 0;
let historyState = "noThreads";
let runningJob;
let thread;
let busy = false;
let cancelPending = false;
let diffOpen = false;
let renderedPatch;
let dashboardOrigin;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function translated(tag, key, className) {
  const node = element(tag, t(key), className);
  node.dataset.i18n = key;
  return node;
}

function renderMessage(id) {
  const node = byId(id);
  const state = messages.get(id);
  node.textContent = state ? t(state.key, state.params) + (state.detail ? "\n" + state.detail : "") : "";
  node.hidden = !state;
  node.classList.toggle("error", Boolean(state?.error));
}

function message(id, key, { params, detail, error = false } = {}) {
  if (key) messages.set(id, { key, params, detail, error });
  else messages.delete(id);
  renderMessage(id);
}

const localizedErrors = {
  "LLM_API_KEY is not configured": "llmMissing",
  "A Solve job is already active": "jobConflict",
  "task must be nonempty": "taskRequired",
};

function problem(id, key, error) {
  const detail = error?.detail;
  const known = detail && Object.hasOwn(localizedErrors, detail);
  message(id, known ? localizedErrors[detail] : key, { error: true, detail: known ? "" : detail });
}

async function api(route, { data, cursor, signal = workspaceRequests.signal } = {}) {
  if (!session?.token) throw new Error(t("workspaceNeeded"));
  const headers = { "X-Harness-Token": session.token };
  if (cursor !== undefined) headers["Last-Event-ID"] = String(cursor);
  if (data !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch("/api/studio/" + route, {
    method: data === undefined ? "GET" : "POST", headers, signal,
    body: data === undefined ? undefined : JSON.stringify(data), cache: "no-store",
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => null);
    const error = new Error(t("requestFailed", { status: response.status }));
    error.detail = typeof detail?.error === "string" ? detail.error : undefined;
    throw error;
  }
  return response;
}

async function jsonApi(route, options) {
  return (await api(route, options)).json();
}

function statusKey(status) {
  return Object.hasOwn(statusKeys, status) ? statusKeys[status] : "unknownState";
}

function tone(status) {
  if (["success", "finished"].includes(status)) return "good";
  if (["error", "budget_exceeded", "max_steps", "loop_detected"].includes(status)) return "bad";
  if (["running", "cancelling"].includes(status)) return "warm";
  return "";
}

function active(job) {
  return job && ["running", "cancelling"].includes(job.status);
}

function updateControls() {
  const working = Boolean(runningJob);
  byId("choose-workspace").disabled = busy || working || settingsBusy;
  byId("start").hidden = working;
  byId("start").disabled = busy || working || !session?.token;
  byId("stop").hidden = !working;
  byId("stop").disabled = !working || cancelPending || runningJob.status === "cancelling";
  byId("stop").title = working ? runningJob.task : "";
  byId("refresh-dashboard").disabled = !session?.apiBaseUrl;
}

function renderMetrics(job) {
  const badge = byId("job-state");
  badge.textContent = t(job ? statusKey(job.status) : "idle");
  badge.dataset.tone = tone(job?.status);
  byId("job-steps").textContent = job?.steps ?? 0;
  byId("job-cache").textContent = job?.cache_hit_rate == null ? "—" : new Intl.NumberFormat(getLang(), {
    style: "percent", maximumFractionDigits: 1,
  }).format(job.cache_hit_rate);
  byId("job-cost").textContent = new Intl.NumberFormat(getLang(), {
    style: "currency", currency: "CNY", currencyDisplay: "narrowSymbol",
    minimumFractionDigits: 4, maximumFractionDigits: 4,
  }).format(job?.cost_cny ?? 0);
}

function setPatch(patch = "") {
  if (renderedPatch === patch) return;
  renderedPatch = patch;
  const lines = patch ? patch.replace(/\r?\n$/, "").split(/\r?\n/) : [];
  const nodes = document.createDocumentFragment();
  let added = 0;
  let removed = 0;
  let inHunk = false;
  for (const line of lines) {
    const node = element("span", line || " ", "diff-line");
    if (line.startsWith("diff --git ")) inHunk = false;
    if (line.startsWith("@@")) {
      inHunk = true;
      node.classList.add("hunk");
    } else if (!inHunk && /^(?:diff --git |index |--- |\+\+\+ )/.test(line)) {
      node.classList.add("file");
    } else if (inHunk && line.startsWith("+")) {
      node.classList.add("add");
      added++;
    } else if (inHunk && line.startsWith("-")) {
      node.classList.add("remove");
      removed++;
    }
    nodes.append(node);
  }
  if (!lines.length) nodes.append(translated("span", "noPatch", "empty"));
  byId("diff").replaceChildren(nodes);
  byId("diff-add").textContent = "+" + added;
  byId("diff-remove").textContent = "−" + removed;
  byId("copy-patch").disabled = !patch;
}

function showDiff(open) {
  diffOpen = open;
  byId("diff-drawer").hidden = !open;
  byId("toggle-diff").setAttribute("aria-expanded", String(open));
  if (open && active(thread?.snapshot)) scheduleSnapshot(thread, 0);
  if (!open && byId("diff-drawer").contains(document.activeElement)) byId("toggle-diff").focus();
}

function jobRoute(job) {
  return "solve/jobs/" + encodeURIComponent(job.job_id);
}

function renderHistory() {
  const list = byId("recent-jobs");
  const focused = list.contains(document.activeElement) ? document.activeElement.dataset.job : null;
  const nodes = document.createDocumentFragment();
  let restoreFocus;
  if (!jobs.length) nodes.append(translated("li", historyState, "muted"));
  for (const job of jobs) {
    const button = element("button");
    button.type = "button";
    button.dataset.job = job.job_id;
    button.title = job.task + " · " + t(statusKey(job.status));
    button.setAttribute("aria-current", String(thread?.snapshot.job_id === job.job_id));
    const dot = element("span", null, "dot");
    dot.dataset.tone = tone(job.status);
    button.append(dot, element("span", job.task, "thread-name"));
    button.addEventListener("click", () => selectThread(job));
    const row = element("li");
    row.append(button);
    nodes.append(row);
    if (focused === job.job_id) restoreFocus = button;
  }
  list.replaceChildren(nodes);
  restoreFocus?.focus();
}

function renderThreadHeader() {
  const job = thread?.snapshot;
  const title = byId("thread-title");
  title.textContent = job ? job.task.trim().split(/\r?\n/, 1)[0] : t("newThread");
  title.title = job?.task ?? "";
  byId("thread-task").textContent = job?.task ?? "";
  renderMetrics(job);
  const summary = byId("thread-summary");
  const complete = Boolean(job && !active(job));
  summary.hidden = !complete;
  if (complete) {
    byId("summary-text").textContent = job.summary === "Solve cancelled"
      ? t("runCancelled") : job.summary || t(statusKey(job.status));
    const errors = [...new Set(job.errors ?? [])];
    byId("summary-errors").hidden = !errors.length;
    byId("summary-errors").textContent = errors.join("\n");
  }
}

function updateSnapshot(view, snapshot) {
  if (thread !== view || (!active(view.snapshot) && active(snapshot))) return;
  view.snapshot = { ...view.snapshot, ...snapshot };
  setPatch(view.snapshot.patch);
  renderThreadHeader();
}

function scheduleSnapshot(view, delay = 350) {
  if (view.snapshotTimer || view.snapshotLoading || view.done) return;
  view.snapshotTimer = setTimeout(async () => {
    view.snapshotTimer = null;
    view.snapshotLoading = true;
    try {
      const snapshot = await jsonApi(jobRoute(view.snapshot), { signal: view.abort.signal });
      if (!view.done) updateSnapshot(view, snapshot);
    } catch {
      // The event stream and jobs polling also provide snapshots.
    } finally {
      view.snapshotLoading = false;
    }
  }, delay);
}

const eventKeys = {
  llm_response: "thinkingEvent", action: "actionEvent", observation: "observationEvent",
  compaction: "compactionEvent", checkpoint: "checkpointEvent", error: "errorEvent",
  explorer_started: "explorerStarted", explorer_finished: "explorerFinished",
};
const recentLog = () => byId("thread-scroll");
const nearBottom = node => node.scrollHeight - node.scrollTop - node.clientHeight < 55;
const followBottom = node => { node.scrollTop = node.scrollHeight; };

function renderStepsBar() {
  const cards = thread?.cards ?? [];
  const hidden = cards.filter(card => card.hidden).length;
  const collapsed = Boolean(thread?.processHidden);
  byId("events").hidden = collapsed;
  byId("steps-count").textContent = t("stepsCount", { count: cards.length });
  byId("hidden-steps-count").textContent = t("hiddenStepsCount", { count: hidden });
  byId("hidden-steps-count").hidden = hidden === 0;
  byId("restore-hidden-steps").hidden = hidden === 0;
  const visibility = byId("toggle-steps-visibility");
  visibility.textContent = t(collapsed ? "showProcess" : "hideProcess");
  visibility.setAttribute("aria-expanded", String(!collapsed));
  const expand = byId("toggle-steps-expand");
  expand.disabled = collapsed || cards.length === hidden;
  expand.textContent = t(cards.some(card => !card.hidden && card.open) ? "collapseAllSteps" : "expandAllSteps");
}

function bindStepControls() {
  byId("toggle-steps-visibility").addEventListener("click", () => {
    if (!thread) return;
    thread.processHidden = !thread.processHidden;
    renderStepsBar();
  });
  byId("toggle-steps-expand").addEventListener("click", () => {
    if (!thread) return;
    const visible = thread.cards.filter(card => !card.hidden);
    const open = !visible.some(card => card.open);
    for (const card of visible) card.open = open;
    renderStepsBar();
  });
  byId("restore-hidden-steps").addEventListener("click", () => {
    if (!thread) return;
    const firstHidden = thread.cards.find(card => card.hidden);
    for (const card of thread.cards) card.hidden = false;
    thread.processHidden = false;
    renderStepsBar();
    firstHidden?.querySelector("summary").focus();
  });
}

function appendEvent(view, event) {
  const type = event.event_type;
  if (thread !== view || type === "task_started" || type === "task_finished") return;
  const scope = type.startsWith("explorer_");
  const kind = type.replace(/^explorer_(?=llm_response|action|observation)/, "");
  const data = event.payload ?? {};
  const isTool = kind === "action" || kind === "observation";
  const isError = kind === "error" || data.status === "error";
  const callKey = isTool && data.call_id ? (scope ? "explorer:" : "solve:") + data.call_id : null;
  const log = byId("events");
  const scroll = recentLog();
  const follow = nearBottom(scroll);
  log.querySelector(".empty")?.remove();

  let card = callKey && view.calls.get(callKey);
  if (!card) {
    const node = element("details", null, "event");
    node.dataset.kind = scope ? "explorer" : isTool ? "tool" : "event";
    const summary = element("summary");
    const step = element("span", t("stepNumber", { step: event.step }), "event-step");
    step.dataset.step = event.step;
    const label = element("span", null, "event-label");
    label.append(step);
    if (scope && ["action", "observation", "llm_response"].includes(kind)) {
      label.append(translated("span", "explorer"), document.createTextNode(" · "));
    }
    label.append(translated("span", Object.hasOwn(eventKeys, kind) ? eventKeys[kind] : "eventOther"));
    if (data.tool) label.append(document.createTextNode(" · "), element("strong", data.tool));
    const status = element("span", null, "badge");
    const hide = translated("button", "hideStep", "hide-step");
    hide.type = "button";
    hide.dataset.i18nAria = "hideStep";
    hide.dataset.i18nTitle = "hideStep";
    hide.setAttribute("aria-label", t("hideStep"));
    hide.title = t("hideStep");
    hide.addEventListener("click", event => {
      event.preventDefault();
      event.stopPropagation();
      node.hidden = true;
      renderStepsBar();
      byId("restore-hidden-steps").focus();
    });
    summary.append(label, status, hide);
    const body = element("div", null, "event-body");
    node.append(summary, body);
    card = { node, body, status };
    node.addEventListener("toggle", () => { if (thread === view) renderStepsBar(); });
    view.cards.push(node);
    log.append(node);
    if (callKey) view.calls.set(callKey, card);
  }

  if (kind === "action") {
    if (data.thought) card.body.append(element("pre", data.thought));
    card.body.append(translated("h3", "toolArgs"), element("pre", JSON.stringify(data.args ?? data.arguments ?? {}, null, 2)));
  } else if (kind === "observation") {
    const status = translated("h3", "toolOutput");
    card.body.append(status, translated("span", isError ? "resultError" : "resultOk", "badge"));
    if (data.content) card.body.append(element("pre", data.content));
    if (data.truncated) card.body.append(translated("p", "outputTruncated", "muted"));
    if (data.exit_code != null) {
      const exit = element("p", t("exitCode", { code: data.exit_code }), "muted");
      exit.dataset.exitCode = data.exit_code;
      card.body.append(exit);
    }
  } else if (kind === "llm_response") {
    const names = data.tool_calls?.map(call => call.name).filter(Boolean).join(", ");
    if (data.content) card.body.append(element("pre", data.content));
    if (names) {
      const calls = element("p", t("toolCalls", { names }), "muted");
      calls.dataset.calls = names;
      card.body.append(calls);
    }
    if (!data.content && !names && data.finish_reason) card.body.append(element("pre", data.finish_reason));
  } else {
    card.body.append(element("pre", data.message ?? data.summary ?? JSON.stringify(data, null, 2)));
  }
  if (isError) card.node.dataset.tone = "bad";
  const key = card.node.dataset.tone === "bad" ? "resultError"
    : kind === "action" ? "toolPending" : kind === "observation" ? "resultOk" : "eventRecorded";
  card.status.dataset.i18n = key;
  card.status.dataset.tone = { resultError: "bad", resultOk: "good", toolPending: "warm" }[key] ?? "";
  card.status.textContent = t(key);
  renderStepsBar();
  if (follow) followBottom(scroll);
  if (active(view.snapshot)) scheduleSnapshot(view);
}

async function readEvents(view) {
  const response = await api(jobRoute(view.snapshot) + "/events", {
    cursor: view.cursor, signal: view.abort.signal,
  });
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (thread === view) {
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
        appendEvent(view, data);
        if (cursor) view.cursor = cursor;
      }
    }
    return null;
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

async function followThread(view) {
  let retries = 0;
  while (thread === view) {
    const cursor = view.cursor;
    try {
      const final = await readEvents(view);
      if (thread !== view) return;
      if (final) {
        const follow = nearBottom(recentLog());
        if (["eventReconnect", "eventUnavailable"].includes(messages.get("solve-message")?.key)) message("solve-message");
        view.done = true;
        clearTimeout(view.snapshotTimer);
        updateSnapshot(view, final);
        if (!view.cards.length) byId("events").replaceChildren(translated("p", "noEvents", "empty"));
        if (runningJob?.job_id === final.job_id) runningJob = null;
        updateControls();
        if (follow) followBottom(recentLog());
        void refreshJobs();
        return;
      }
    } catch {
      if (thread !== view) return;
    }
    retries = cursor === view.cursor ? retries + 1 : 0;
    scheduleSnapshot(view, 0);
    if (retries >= 4) {
      const retry = translated("button", "retryEvents");
      retry.type = "button";
      retry.addEventListener("click", () => {
        retry.remove();
        void followThread(view);
      });
      byId("events").append(retry);
      message("solve-message", "eventUnavailable", { error: true });
      return;
    }
    message("solve-message", "eventReconnect");
    await new Promise(resolve => setTimeout(resolve, 300 * 2 ** retries));
    if (thread === view) message("solve-message");
  }
}

function discardThread() {
  if (thread) {
    thread.abort.abort();
    clearTimeout(thread.snapshotTimer);
  }
  thread = null;
}

function selectThread(job) {
  selectTab(tabs[0]);
  if (thread?.snapshot.job_id === job.job_id) return;
  discardThread();
  message("solve-message");
  message("diff-message");
  setPatch(job.patch);
  if (job) {
    thread = { snapshot: job, abort: new AbortController(), calls: new Map(), cards: [], cursor: "0" };
    byId("events").replaceChildren(translated("p", "waitingEvents", "empty"));
    scheduleSnapshot(thread, 0);
    void followThread(thread);
  }
  renderThreadHeader();
  renderHistory();
  byId("welcome").hidden = Boolean(thread);
  byId("thread").hidden = !thread;
  renderStepsBar();
  recentLog().scrollTop = 0;
}

function newThread({ preservePanel = false } = {}) {
  if (!preservePanel) selectTab(tabs[0]);
  discardThread();
  byId("welcome").hidden = false;
  byId("thread").hidden = true;
  byId("events").replaceChildren();
  renderStepsBar();
  byId("solve-form").reset();
  syncComposer(false);
  setPatch();
  showDiff(false);
  message("solve-message");
  message("diff-message");
  renderThreadHeader();
  renderHistory();
  if (activePanel === "solve") byId("task").focus();
}

async function refreshJobs() {
  if (!session?.token) return;
  const request = ++jobsRequest;
  const signal = workspaceRequests.signal;
  try {
    const result = await jsonApi("solve/jobs");
    if (signal.aborted || request !== jobsRequest) return;
    jobs = result.jobs;
    runningJob = jobs.find(active) ?? null;
    historyState = "noThreads";
    const selected = jobs.find(job => job.job_id === thread?.snapshot.job_id);
    if (selected && !thread.done && (active(selected) || !thread.snapshotLoading)) {
      updateSnapshot(thread, selected);
      if (!active(selected)) scheduleSnapshot(thread, 0);
    }
    updateControls();
    renderHistory();
  } catch {
    if (signal.aborted || request !== jobsRequest || jobs.length) return;
    historyState = "historyError";
    renderHistory();
  }
}

const settingsGroups = [
  ["gateway-fields", "llm", [
    ["base_url", "text", { required: true, inputMode: "url", placeholderKey: "baseUrlPlaceholder" }],
    ["model", "text", { required: true, list: "model-suggestions" }],
  ]],
  ["sampling-fields", "llm", [
    ["thinking", "select", { choices: [["", "default"], ["enabled", "on"], ["disabled", "off"]] }],
    ["temperature", "number", { min: 0, max: 2, step: "any" }],
    ["max_tokens", "number", { min: 64, max: 200000 }],
    ["timeout_seconds", "number", { min: 5, max: 600 }],
  ]],
  ["billing-fields", "llm", [
    ["usd_to_cny", "number", { min: Number.MIN_VALUE, step: "any" }],
    ["input_cost_per_1m_cny", "number", { min: 0, step: "any" }],
    ["cached_input_cost_per_1m_cny", "number", { min: 0, step: "any" }],
    ["output_cost_per_1m_cny", "number", { min: 0, step: "any" }],
  ]],
  ["harness-fields", "harness", [
    ["max_steps", "number", { min: 1, max: 100 }],
    ["max_cost_usd", "number", { min: Number.MIN_VALUE, step: "any" }],
    ["max_consecutive_duplicates", "number", { min: 1 }],
    ["recover_tool_loops", "checkbox"],
  ]],
  ["context-fields", "context", [
    ["keep_recent_observations", "number", { min: 0 }],
    ["mask_threshold_chars", "number", { min: 0 }],
    ["compaction_trigger_tokens", "number", { min: 1000 }],
    ["repo_map_max_tokens", "number", { min: 100, max: 20000 }],
    ["auto_compact", "checkbox"],
  ]],
  ["sandbox-fields", "sandbox", [
    ["backend", "select", { choices: [["local", "local"], ["docker", "docker"]] }],
    ["docker_image", "text", { required: true }],
    ["memory_limit", "text", { required: true }],
    ["cpu_cores", "number", { min: Number.MIN_VALUE, step: "any" }],
    ["pids_limit", "number", { min: 1 }],
    ["cmd_timeout_seconds", "number", { min: 1 }],
    ["max_output_chars", "number", { min: 1 }],
    ["pipefail", "checkbox"],
    ["docker_context", "text", { placeholderKey: "dockerContextPlaceholder" }],
  ]],
];
const settingsInputs = new Map();
let settings;
let settingsBusy = false;
let settingsLoading = false;
let probe;
let gatewayProbe;

function buildSettings() {
  for (const [id, section, fields] of settingsGroups) {
    for (const [key, type, options = {}] of fields) {
      const label = element("label", null, type === "checkbox" ? "check" : "field");
      const caption = translated("span", key);
      const input = element(type === "select" ? "select" : "input");
      input.id = "setting-" + section + "-" + key;
      if (type === "select") {
        for (const [value, translation] of options.choices) {
          const option = translated("option", translation);
          option.value = value;
          input.append(option);
        }
      } else {
        input.type = type;
        input.spellcheck = false;
        input.required = options.required || type === "number";
        if (options.inputMode) input.inputMode = options.inputMode;
        for (const name of ["min", "max", "step", "list"]) {
          if (options[name] !== undefined) input.setAttribute(name, options[name]);
        }
        if (options.placeholderKey) input.dataset.i18nPlaceholder = options.placeholderKey;
      }
      if (type === "checkbox") label.append(input, caption);
      else label.append(caption, input);
      byId(id).append(label);
      settingsInputs.set(section + "." + key, { section, key, input });
    }
  }
}

function getSetting(section, key) {
  return settingsInputs.get(section + "." + key).input;
}

function updateGateway() {
  const llm = settings?.llm;
  byId("current-model").textContent = llm?.model || t("noModel");
  const state = gatewayProbe === true ? "gatewayReachable"
    : gatewayProbe === false ? "gatewayFailed"
    : llm ? (llm.api_key_configured ? "gatewayConfigured" : "gatewayUnconfigured")
    : settingsLoading || !session ? "connecting"
    : session.token ? "backendUnavailable" : "workspaceNeeded";
  byId("connection").textContent = t(state);
  byId("gateway-dot").dataset.tone = state === "gatewayReachable" || state === "gatewayConfigured" ? "good" : "warm";
}

function renderKeyHints() {
  const llm = settings?.llm;
  const hint = llm?.api_key_hint;
  const hasHint = hint?.startsWith("...");
  const clearKey = byId("clear-key").getAttribute("aria-pressed") === "true";
  const clearKeys = byId("clear-keys").getAttribute("aria-pressed") === "true";
  byId("key-hint").textContent = t(clearKey ? "clearOnSave"
    : llm?.api_key_configured ? (hasHint ? "keyStored" : "keyConfigured") : "keyMissing", { hint });
  byId("pool-hint").textContent = t(clearKeys ? "clearOnSave" : "keysStored", { count: llm?.api_key_count ?? 0 });
  byId("clear-key").textContent = t(clearKey ? "undoClear" : "clearKey");
  byId("clear-keys").textContent = t(clearKeys ? "undoClear" : "clearKeys");
}

function setClear(button, input, clear) {
  byId(button).setAttribute("aria-pressed", String(clear));
  byId(input).disabled = clear;
  if (clear) byId(input).value = "";
  renderKeyHints();
}

function syncComposer(preserve = true, previousSettings) {
  const model = byId("run-model");
  const old = preserve ? model.value : "";
  const effective = settings?.llm.model;
  const label = effective ? t("defaultModel", { model: effective }) : t("default");
  const defaultOption = element("option", label);
  defaultOption.value = "";
  model.replaceChildren(defaultOption);
  for (const name of new Set([effective, ...(settings?.model_presets ?? []), old].filter(Boolean))) {
    const option = element("option", name);
    option.value = name;
    model.append(option);
  }
  model.value = old;
  for (const [id, section, field] of [
    ["compaction", "context", "auto_compact"], ["loop-guard", "harness", "recover_tool_loops"],
  ]) {
    const input = byId(id);
    const previous = previousSettings?.[section][field];
    const value = settings?.[section][field] ?? false;
    if (!preserve || (previousSettings !== undefined && previous === input.checked)) input.checked = value;
  }
}

function applySettings(snapshot) {
  const previous = settings;
  settings = snapshot;
  for (const { section, key, input } of settingsInputs.values()) {
    const value = snapshot[section][key];
    if (input.type === "checkbox") input.checked = Boolean(value);
    else input.value = value ?? "";
  }
  const suggestions = byId("model-suggestions");
  const presets = byId("model-presets");
  suggestions.replaceChildren();
  presets.replaceChildren();
  for (const name of snapshot.model_presets) {
    const option = element("option");
    option.value = name;
    suggestions.append(option);
    const button = element("button", name);
    button.type = "button";
    button.addEventListener("click", () => {
      getSetting("llm", "model").value = name;
      clearProbe();
    });
    presets.append(button);
  }
  byId("api-key").value = "";
  byId("api-keys").value = "";
  setClear("clear-key", "api-key", false);
  setClear("clear-keys", "api-keys", false);
  syncComposer(Boolean(previous), previous);
  updateGateway();
}

function editSettingsControls() {
  byId("settings-fields").disabled = !settings || settingsBusy;
  updateControls();
}

async function loadSettings() {
  if (!session?.token || settingsLoading || settingsBusy) return;
  const signal = workspaceRequests.signal;
  settingsLoading = true;
  message("settings-message", "settingsLoading");
  try {
    const snapshot = await jsonApi("settings");
    if (signal.aborted) return;
    applySettings(snapshot);
    message("settings-message");
  } catch (error) {
    if (!signal.aborted) problem("settings-message", "settingsFailed", error);
  } finally {
    if (!signal.aborted) {
      settingsLoading = false;
      updateGateway();
      editSettingsControls();
    }
  }
}

function readSettingsUpdate() {
  const updates = {};
  for (const { section, key, input } of settingsInputs.values()) {
    const value = input.type === "checkbox" ? input.checked
      : input.type === "number" ? input.valueAsNumber : input.value.trim();
    if (value !== settings[section][key]) (updates[section] ??= {})[key] = value;
  }
  for (const [button, input, key] of [
    ["clear-key", "api-key", "api_key"], ["clear-keys", "api-keys", "api_keys"],
  ]) {
    if (byId(button).getAttribute("aria-pressed") === "true") (updates.llm ??= {})["clear_" + key] = true;
    else if (byId(input).value.trim()) (updates.llm ??= {})[key] = byId(input).value.trim();
  }
  return updates;
}

function renderProbe() {
  const output = byId("probe-result");
  byId("test-connection").textContent = t(probe?.pending ? "testingConnection" : "testConnection");
  output.hidden = !probe || Boolean(probe.pending);
  output.replaceChildren();
  if (!probe || probe.pending) return;
  const badge = element("span", t(probe.ok ? "probeOk" : "probeFailed"), "badge");
  badge.dataset.tone = probe.ok ? "good" : "bad";
  output.append(badge);
  if (probe.status_code != null) output.append(element("span", t("probeHttp", { status: probe.status_code })));
  if (probe.latency_ms != null) output.append(element("span", t("probeLatency", { ms: probe.latency_ms })));
  if (probe.model != null) {
    const key = probe.model_found == null ? "probeUnknown" : probe.model_found ? "probeFound" : "probeMissing";
    output.append(element("span", t(key, { model: probe.model })));
  }
  if (probe.detail) {
    const detail = probe.detail === "Connection timed out" ? t("probeTimeout") : probe.detail;
    output.append(element("pre", detail, "details"));
  }
}

function clearProbe() {
  probe = null;
  renderProbe();
}

async function saveSettings(reset = false) {
  if (!settings || settingsBusy) return;
  const data = reset ? { reset: true } : readSettingsUpdate();
  settingsBusy = true;
  editSettingsControls();
  message("settings-message", "saving");
  try {
    const snapshot = await jsonApi("settings", { data });
    gatewayProbe = undefined;
    clearProbe();
    applySettings(snapshot);
    loadedPool = false;
    message("settings-message", reset ? "resetDone" : "saved");
  } catch (error) {
    problem("settings-message", "saveFailed", error);
  } finally {
    settingsBusy = false;
    editSettingsControls();
  }
}

async function testConnection() {
  if (!settings || settingsBusy) return;
  const fields = ["base_url", "model", "timeout_seconds"].map(key => getSetting("llm", key));
  if (fields.some(input => !input.reportValidity())) return;
  if (["clear-key", "clear-keys"].some(id => byId(id).getAttribute("aria-pressed") === "true")) {
    message("settings-message", "probeClearHint");
    return;
  }
  const [url, model, timeout] = fields;
  // Effective URLs can contain redacted query parameters. Let the backend use its
  // original value when the URL is untouched.
  const candidate = { base_url: url.value.trim(), model: model.value.trim(), timeout_seconds: timeout.valueAsNumber };
  const data = Object.fromEntries(Object.entries(candidate).filter(([key, value]) => value !== settings.llm[key]));
  const key = byId("api-key").value.trim();
  const pool = byId("api-keys").value.trim();
  const testKey = key || pool.split(/[,\r\n]/).map(value => value.trim()).find(Boolean);
  if (testKey) data.api_key = testKey;
  const installed = !testKey && !Object.hasOwn(data, "base_url") && !Object.hasOwn(data, "model");
  settingsBusy = true;
  editSettingsControls();
  message("settings-message");
  probe = { pending: true };
  renderProbe();
  try {
    probe = await jsonApi("settings/test", { data });
    if (installed) gatewayProbe = probe.ok;
  } catch (error) {
    probe = { ok: false, detail: error.detail };
  } finally {
    settingsBusy = false;
    editSettingsControls();
    renderProbe();
    updateGateway();
  }
}

let discovered;
let poolState;
let gcReport;
let loadedPool = false;
let discoveryBusy = false;
let poolBusy = false;
let gcBusy = false;
let configRequest = 0;

function openDashboard(force = false) {
  const frame = byId("dashboard-frame");
  const base = session?.apiBaseUrl;
  frame.hidden = !base;
  message("dashboard-message", base ? null : "workspaceNeeded");
  if (!base) return;
  const url = new URL("/dashboard", base);
  if (force || url.origin !== dashboardOrigin) {
    url.search = new URLSearchParams({ lang: getLang(), theme: "dark" });
    dashboardOrigin = url.origin;
    frame.src = url.href;
  }
}

function syncDashboardLanguage() {
  const frame = byId("dashboard-frame");
  if (dashboardOrigin && frame.src) {
    frame.contentWindow?.postMessage({ type: "harness:set-lang", lang: getLang() }, dashboardOrigin);
  }
}

function fillTable(id, rows, columns, emptyKey) {
  const fragment = document.createDocumentFragment();
  if (!rows.length) {
    const row = element("tr");
    const cell = translated("td", emptyKey, "empty");
    cell.colSpan = columns;
    row.append(cell);
    fragment.append(row);
  }
  for (const values of rows) {
    const row = element("tr");
    for (const value of values) row.append(element("td", value ?? "—"));
    fragment.append(row);
  }
  byId(id).replaceChildren(fragment);
}

function editViewControls() {
  const ready = Boolean(session?.token);
  byId("discover").disabled = !ready || discoveryBusy;
  byId("refresh-pool").disabled = !ready || poolBusy;
  byId("preview-gc").disabled = !ready || gcBusy;
  byId("execute-gc").disabled = !ready || gcBusy;
}

function renderDiscovery() {
  const rows = (discovered?.tools ?? []).map(item => {
    const tool = item.function ?? item;
    return [tool.name, tool.description, Object.keys(tool.parameters?.properties ?? {}).join(", ") || "—"];
  });
  fillTable("tools", rows, 3, "noTools");
  const failures = Object.entries(discovered?.errors ?? {});
  const errorView = byId("discover-errors");
  errorView.textContent = failures.map(([server, error]) => server + " · " + error).join("\n");
  errorView.hidden = !failures.length;
  if (discovered) message("discover-message", "discoverResult", {
    params: { servers: discovered.server_count, tools: rows.length, errors: failures.length },
    error: Boolean(failures.length),
  });
}

async function discover(event) {
  event.preventDefault();
  if (!session?.token || discoveryBusy) return;
  const signal = workspaceRequests.signal;
  const data = { config_path: byId("hub-config").value.trim(), strict: byId("hub-strict").checked };
  if (!data.config_path) return;
  discoveryBusy = true;
  discovered = null;
  editViewControls();
  renderDiscovery();
  message("discover-message", "discovering");
  try {
    const result = await jsonApi("mcp/discover", { data });
    if (!signal.aborted) {
      discovered = result;
      renderDiscovery();
    }
  } catch (error) {
    if (!signal.aborted) problem("discover-message", "discoverFailed", error);
  } finally {
    if (!signal.aborted) {
      discoveryBusy = false;
      editViewControls();
    }
  }
}

async function generateConfig() {
  const request = ++configRequest;
  const signal = workspaceRequests.signal;
  const format = byId("client-format").value;
  const output = byId("client-config");
  output.textContent = "";
  byId("copy-config").disabled = true;
  if (!session?.token) {
    message("config-message", "workspaceNeeded");
    return;
  }
  const query = new URLSearchParams({ format, allow_write: byId("client-access").value });
  message("config-message", "generating");
  try {
    const response = await api("mcp/config-example?" + query);
    const config = format === "json" ? JSON.stringify(await response.json(), null, 2) : await response.text();
    if (signal.aborted || request !== configRequest) return;
    output.textContent = config;
    byId("copy-config").disabled = !config;
    message("config-message");
  } catch (error) {
    if (!signal.aborted && request === configRequest) problem("config-message", "configFailed", error);
  }
}

const dockerStates = {
  healthy: "dockerHealthy", degraded: "dockerDegraded", down: "dockerDown", recovering: "dockerRecovering",
  created: "dockerCreated", running: "running", exited: "dockerExited", dead: "dockerDead",
  paused: "dockerPaused", restarting: "dockerRestarting", removing: "dockerRemoving",
};

function dockerState(state) {
  const key = state?.toLowerCase();
  return t(Object.hasOwn(dockerStates, key) ? dockerStates[key] : "unknownState");
}

function renderPool() {
  const state = poolState;
  if (state && !poolBusy) {
    const health = t(state.docker_reachable ? "dockerReachable" : "dockerUnreachable");
    const version = state.server_version ? " · Docker " + state.server_version : "";
    message("pool-status", "dockerCounts", {
      params: { ...state, health: health + " / " + dockerState(state.state), version },
      detail: state.error, error: Boolean(state.error) || !state.docker_reachable,
    });
  }
  const rows = (state?.containers ?? []).map(container => [
    container.name, container.id, dockerState(container.state), container.status,
    container.created_at == null ? "—" : new Date(container.created_at * 1000).toLocaleString(getLang()),
  ]);
  fillTable("containers", rows, 5, "noContainers");
}

async function refreshPool() {
  if (!session?.token || poolBusy) return;
  const signal = workspaceRequests.signal;
  poolBusy = true;
  editViewControls();
  message("pool-status", "checkingDocker");
  try {
    const state = await jsonApi("pool/status");
    if (signal.aborted) return;
    poolState = state;
    loadedPool = true;
  } catch (error) {
    if (!signal.aborted) {
      poolState = null;
      problem("pool-status", "dockerFailed", error);
    }
  } finally {
    if (!signal.aborted) {
      poolBusy = false;
      renderPool();
      editViewControls();
    }
  }
}

function renderGc() {
  const view = byId("gc-result");
  view.hidden = true;
  if (!gcReport) return;
  const detail = [
    ["matched", "gcMatched"], ["removed", "gcRemoved"], ["skipped_active", "gcSkipped"], ["errors", "gcErrors"],
  ].filter(([key]) => gcReport[key].length)
    .map(([key, label]) => t(label) + "\n" + gcReport[key].join("\n"));
  view.textContent = detail.join("\n\n");
  view.hidden = !detail.length;
  message("gc-message", "gcCounts", {
    params: { scanned: gcReport.scanned, matched: gcReport.matched.length, removed: gcReport.removed.length, errors: gcReport.errors.length },
    error: Boolean(gcReport.errors.length),
  });
}

async function collectGarbage(event) {
  event.preventDefault();
  if (!session?.token || gcBusy) return;
  const signal = workspaceRequests.signal;
  const dryRun = event.submitter?.value !== "execute";
  gcBusy = true;
  gcReport = null;
  editViewControls();
  renderGc();
  message("gc-message", dryRun ? "gcPreviewing" : "gcRunning");
  try {
    const result = await jsonApi("pool/gc", { data: { dry_run: dryRun, max_age: byId("max-age").valueAsNumber } });
    if (signal.aborted) return;
    gcReport = result;
    renderGc();
    if (!dryRun) await refreshPool();
  } catch (error) {
    if (!signal.aborted) problem("gc-message", "gcFailed", error);
  } finally {
    if (!signal.aborted) {
      gcBusy = false;
      editViewControls();
    }
  }
}

function selectTab(tab, focus = false) {
  const previous = activePanel;
  activePanel = tab.dataset.panel;
  for (const item of tabs) {
    const selected = item === tab;
    item.setAttribute("aria-selected", String(selected));
    item.tabIndex = selected ? 0 : -1;
    byId(item.dataset.panel).hidden = !selected;
  }
  if (focus) tab.focus();
  if (activePanel === "dashboard") openDashboard();
  if (activePanel === "mcp" && previous !== "mcp" && !byId("client-config").textContent) void generateConfig();
  if (activePanel === "pool" && !loadedPool) void refreshPool();
  if (activePanel === "settings" && !settings) void loadSettings();
}

function renderWorkspace() {
  const directory = session?.workspaceDir;
  const name = directory?.split(/[\\/]/).filter(Boolean).at(-1);
  byId("workspace-name").textContent = name ?? directory ?? t("chooseWorkspace");
  byId("choose-workspace").title = directory ?? t("chooseWorkspace");
  byId("shortcut").textContent = t(session?.platform === "darwin" ? "shortcutMac" : "shortcutOther");
}

async function refreshWorkspace() {
  document.body.dataset.platform = session.platform ?? "";
  renderWorkspace();
  editViewControls();
  updateControls();
  if (!session.token) {
    updateGateway();
    return;
  }
  const signal = workspaceRequests.signal;
  historyState = "historyLoading";
  renderHistory();
  const status = jsonApi("status").then(result => {
    if (signal.aborted) return;
    byId("hub-config").value = result.default_mcp_config ?? "";
  }).catch(() => {});
  await Promise.all([loadSettings(), refreshJobs(), status]);
  if (signal.aborted) return;
  if (runningJob && !thread) selectThread(runningJob);
  if (activePanel === "dashboard") openDashboard();
  if (activePanel === "mcp") void generateConfig();
  if (activePanel === "pool") void refreshPool();
}

function resetWorkspaceView() {
  workspaceRequests.abort();
  workspaceRequests = new AbortController();
  discardThread();
  jobs = [];
  runningJob = null;
  settings = null;
  settingsLoading = false;
  gatewayProbe = undefined;
  discoveryBusy = false;
  poolBusy = false;
  loadedPool = false;
  gcBusy = false;
  discovered = null;
  poolState = null;
  gcReport = null;
  byId("client-config").textContent = "";
  byId("copy-config").disabled = true;
  byId("hub-config").value = "";
  byId("api-key").value = "";
  byId("api-keys").value = "";
  setClear("clear-key", "api-key", false);
  setClear("clear-keys", "api-keys", false);
  for (const id of ["discover-message", "config-message", "pool-status", "gc-message", "settings-message"]) message(id);
  clearProbe();
  editSettingsControls();
  renderDiscovery();
  renderPool();
  renderGc();
  newThread({ preservePanel: true });
}

async function changeWorkspace() {
  if (busy || runningJob || settingsBusy) return;
  busy = true;
  updateControls();
  try {
    const directory = await desktop.pickDirectory();
    if (!directory) return;
    const next = await desktop.setWorkspace(directory);
    if (next.token === session?.token && next.workspaceDir === session?.workspaceDir) return;
    session = next;
    resetWorkspaceView();
    await refreshWorkspace();
    if (activePanel === "solve") message("solve-message", "workspaceChanged");
  } catch (error) {
    if (activePanel !== "solve") selectTab(tabs[0]);
    problem("solve-message", "workspaceFailed", error);
  } finally {
    busy = false;
    updateControls();
  }
}

async function startSolve(event) {
  event.preventDefault();
  if (busy || runningJob || !session?.token) return;
  const task = byId("task").value.trim();
  if (!task) {
    message("solve-message", "taskRequired", { error: true });
    return;
  }
  if (byId("max-cost").value && byId("max-cost").valueAsNumber <= 0) {
    byId("run-extras").open = true;
    byId("max-cost").focus();
    message("solve-message", "positiveNumber", { error: true });
    return;
  }

  const data = {
    task,
    with_repomap_tool: byId("repomap").checked,
    explorer_mode: byId("explorer").value || null,
    with_verification: byId("verification").checked,
    mcp_strict: byId("solve-strict").checked,
  };
  if (byId("run-model").value) data.model = byId("run-model").value;
  if (byId("thinking").value) data.thinking = byId("thinking").value;
  for (const [id, section, key, override] of [
    ["compaction", "context", "auto_compact", "with_compaction"],
    ["loop-guard", "harness", "recover_tool_loops", "with_loop_recovery"],
  ]) {
    const enabled = byId(id).checked;
    if (settings ? enabled !== settings[section][key] : enabled) data[override] = enabled;
  }
  if (byId("max-steps").value) data.max_steps = byId("max-steps").valueAsNumber;
  if (byId("max-cost").value) data.max_cost_usd = byId("max-cost").valueAsNumber;
  if (byId("solve-mcp").value.trim()) data.mcp_config = byId("solve-mcp").value.trim();

  busy = true;
  updateControls();
  message("solve-message", "starting");
  try {
    const job = await jsonApi("solve/start", { data });
    if (active(job)) runningJob = job;
    jobs = [job, ...jobs.filter(item => item.job_id !== job.job_id)];
    if (byId("task").value.trim() === task) {
      byId("solve-form").reset();
      byId("run-extras").open = false;
      syncComposer(false);
    }
    selectThread(job);
    void refreshJobs();
  } catch (error) {
    problem("solve-message", "startFailed", error);
    void refreshJobs();
  } finally {
    busy = false;
    updateControls();
  }
}

async function stopSolve() {
  if (!runningJob || cancelPending) return;
  const job = runningJob;
  cancelPending = true;
  updateControls();
  try {
    const snapshot = await jsonApi(jobRoute(job) + "/cancel", { data: {} });
    if (runningJob?.job_id === job.job_id) runningJob = active(snapshot) ? snapshot : null;
    if (thread?.snapshot.job_id === job.job_id && !thread.done) updateSnapshot(thread, snapshot);
    if (active(snapshot)) message("solve-message", "stoppedRequest");
    void refreshJobs();
  } catch (error) {
    problem("solve-message", "cancelFailed", error);
  } finally {
    cancelPending = false;
    updateControls();
  }
}

function changeLanguage(lang) {
  setLang(lang);
  applyDomTranslations();
  renderStepsBar();
  syncDashboardLanguage();
  byId("lang-zh").setAttribute("aria-pressed", String(getLang() === "zh-CN"));
  byId("lang-en").setAttribute("aria-pressed", String(getLang() === "en"));
  renderWorkspace();
  renderThreadHeader();
  renderHistory();
  renderKeyHints();
  renderProbe();
  updateGateway();
  syncComposer();
  renderPool();
  renderGc();
  for (const id of messages.keys()) renderMessage(id);
  const log = byId("events");
  for (const node of log.querySelectorAll("[data-step]")) node.textContent = t("stepNumber", { step: node.dataset.step });
  for (const node of log.querySelectorAll("[data-calls]")) node.textContent = t("toolCalls", { names: node.dataset.calls });
  for (const node of log.querySelectorAll("[data-exit-code]")) node.textContent = t("exitCode", { code: node.dataset.exitCode });
}

buildSettings();
setPatch();
renderDiscovery();
renderPool();
changeLanguage(getLang());

byId("lang-zh").addEventListener("click", () => changeLanguage("zh-CN"));
byId("lang-en").addEventListener("click", () => changeLanguage("en"));
byId("gateway").addEventListener("click", () => selectTab(byId("tab-settings"), true));
byId("choose-workspace").addEventListener("click", changeWorkspace);
byId("new-thread").addEventListener("click", newThread);
byId("toggle-diff").addEventListener("click", () => showDiff(!diffOpen));
byId("close-diff").addEventListener("click", () => showDiff(false));
byId("copy-patch").addEventListener("click", async () => {
  try {
    await desktop.copyText(renderedPatch);
    message("diff-message", "copiedPatch");
  } catch (error) {
    problem("diff-message", "copyFailed", error);
  }
});
for (const button of document.querySelectorAll("[data-example]")) {
  button.addEventListener("click", () => {
    byId("task").value = t(button.dataset.example);
    byId("task").focus();
  });
}
byId("task").addEventListener("keydown", event => {
  if (event.key !== "Enter" || (!event.metaKey && !event.ctrlKey) || event.isComposing) return;
  event.preventDefault();
  if (!byId("start").disabled && !byId("start").hidden) byId("solve-form").requestSubmit(byId("start"));
});
byId("solve-form").addEventListener("invalid", event => {
  if (event.target.closest("#run-extras")) byId("run-extras").open = true;
}, true);
byId("solve-form").addEventListener("submit", startSolve);
byId("stop").addEventListener("click", stopSolve);

for (const [button, input, target] of [
  ["choose-solve-mcp", "solve-mcp", "solve-message"],
  ["choose-hub-mcp", "hub-config", "discover-message"],
]) {
  byId(button).addEventListener("click", async () => {
    try {
      const selected = await desktop.pickFile();
      if (selected) byId(input).value = selected;
    } catch (error) {
      problem(target, "filePickerFailed", error);
    }
  });
}
bindStepControls();
byId("dashboard-frame").addEventListener("load", syncDashboardLanguage);
byId("refresh-dashboard").addEventListener("click", () => openDashboard(true));
byId("discover-form").addEventListener("submit", discover);
for (const id of ["client-access", "client-format"]) byId(id).addEventListener("change", generateConfig);
byId("copy-config").addEventListener("click", async () => {
  try {
    await desktop.copyText(byId("client-config").textContent);
    message("config-message", "copiedConfig");
  } catch (error) {
    problem("config-message", "copyFailed", error);
  }
});
byId("refresh-pool").addEventListener("click", refreshPool);
byId("gc-form").addEventListener("submit", collectGarbage);

for (const [button, input] of [["clear-key", "api-key"], ["clear-keys", "api-keys"]]) {
  byId(button).addEventListener("click", () => {
    setClear(button, input, byId(button).getAttribute("aria-pressed") !== "true");
    clearProbe();
  });
}
for (const input of [
  getSetting("llm", "base_url"), getSetting("llm", "model"), getSetting("llm", "timeout_seconds"),
  byId("api-key"), byId("api-keys"),
]) input.addEventListener("input", clearProbe);

byId("test-connection").addEventListener("click", testConnection);
byId("reset-settings").addEventListener("click", () => {
  if (window.confirm(t("resetConfirm"))) void saveSettings(true);
});
byId("settings-form").addEventListener("submit", event => {
  event.preventDefault();
  void saveSettings();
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
  try {
    session = await desktop.getSession();
    await refreshWorkspace();
  } catch (error) {
    message("solve-message", "backendUnavailable", { error: true });
    byId("connection").textContent = t("backendUnavailable");
  }
}

void initialize();
setInterval(refreshJobs, 3000);
