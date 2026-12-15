"use strict";

const desktop = window.harnessDesktop;
const { t, getLang, setLang, applyDomTranslations } = window.HarnessI18n;
const byId = id => document.getElementById(id);
const tabs = [...document.querySelectorAll("#tabs [role=tab]")];
const messages = new Map();
const statusKeys = {
  running: "running", cancelling: "cancelling", cancelled: "cancelled",
  success: "success", finished: "success", error: "error", budget_exceeded: "budget_exceeded",
  max_steps: "max_steps", loop_detected: "loop_detected", interrupted: "interrupted",
};
let session;
let workspaceRequests = new AbortController();
let activePanel = "solve";
const workspaceStates = new Map();
let workspace = createWorkspaceState();
let thread;
let historyClearing = false;

const composerFields = [
  "task", "thinking", "explorer", "repomap", "verification", "compaction",
  "loop-guard", "solve-strict", "max-steps", "max-cost",
];
const restrictedNotices = new Map([
  ["solve-message", "restrictedSolve"], ["terminal-message", "restrictedTerminal"],
  ["file-message", "restrictedFiles"], ["discover-message", "restrictedDiscovery"],
]);

function restrictedWorkspace() {
  return session?.trustWorkspace === false;
}

function renderRestrictedNotices() {
  for (const [id, key] of restrictedNotices) {
    const anchor = byId(id);
    const noticeId = id + "-restricted";
    let notice = byId(noticeId);
    if (!notice) {
      notice = translated("p", key, "message");
      notice.id = noticeId;
      notice.setAttribute("role", "status");
      anchor.before(notice);
    }
    notice.textContent = t(key);
    notice.hidden = !restrictedWorkspace();
  }
}

let trustBusy = false;
let trustFailed = false;

function renderRestrictedBanner() {
  const banner = byId("restricted-banner");
  const visible = Boolean(session?.activeWorkspaceId) && restrictedWorkspace() && !activeBackendStatus();
  banner.hidden = !visible;
  banner.dataset.tone = "info";
  if (!visible) trustFailed = false;
  byId("restricted-banner-title").textContent = t("workspaceRestricted");
  byId("restricted-banner-text").textContent = t("restrictedBannerText");
  const failure = byId("restricted-banner-error");
  failure.hidden = !trustFailed;
  failure.textContent = trustFailed ? t("trustWorkspaceFailed") : "";
  const button = byId("trust-workspace");
  button.disabled = trustBusy;
  button.textContent = t(trustBusy ? "trustWorkspaceConfirming" : "trustWorkspace");
}

async function trustWorkspace() {
  const id = session?.activeWorkspaceId;
  if (!id || trustBusy || !desktop?.trustWorkspace || !restrictedWorkspace()) return;
  trustBusy = true;
  trustFailed = false;
  renderRestrictedBanner();
  try {
    applySession(await desktop.trustWorkspace(id));
  } catch {
    trustFailed = true;
  } finally {
    trustBusy = false;
    renderRestrictedBanner();
  }
}

function renderRestrictedSettings() {
  const restricted = restrictedWorkspace();
  for (const { section, input } of settingsInputs.values()) {
    if (section === "sandbox") input.disabled = restricted;
  }
}

function renderTerminalWindowsNotice() {
  const unsupported = session?.platform === "win32";
  const notice = byId("terminal-windows-notice");
  notice.hidden = !unsupported;
  notice.textContent = unsupported ? t("terminalWindowsNotice") : "";
}

function createWorkspaceState() {
  return {
    requests: new AbortController(),
    jobs: [], jobsRequest: 0, historyState: "noThreads", submitting: false,
    history: null, historyArmed: false,
    pendingCancels: new Set(),
    terminal: { status: { cwd: "", running: false }, history: [], index: 0, draft: "" },
    git: null, gitRequest: 0, gitChecking: false, gitError: false,
    budget: null, approvals: [], approvalLoading: false,
  };
}

const gitBanners = {
  missing_git: { tone: "warn", title: "gitMissingTitle", text: "gitMissingText", diff: "gitDiffMissing" },
  not_a_repo: { tone: "info", title: "gitNotRepoTitle", text: "gitNotRepoText", diff: "gitDiffNotRepo" },
  permission_denied: { tone: "warn", title: "gitPermissionTitle", text: "gitPermissionText", diff: "gitDiffPermission" },
};
const gitHints = { darwin: "gitHintMac", win32: "gitHintWin" };

function gitEntry(state = workspace) {
  const status = state.git?.status;
  return typeof status === "string" && Object.hasOwn(gitBanners, status) ? gitBanners[status] : null;
}

function gitBlocked() {
  return Boolean(gitEntry());
}

function renderGitState() {
  const entry = gitEntry();
  const banner = byId("git-banner");
  banner.hidden = !entry;
  if (entry) {
    banner.dataset.tone = entry.tone;
    byId("git-banner-title").textContent = t(entry.title);
    byId("git-banner-text").textContent = t(entry.text);
  }
  const hintKey = entry && workspace.git.status === "missing_git"
    ? (Object.hasOwn(gitHints, session?.platform) ? gitHints[session.platform] : "gitHintLinux") : "";
  const hint = byId("git-banner-hint");
  hint.hidden = !hintKey;
  hint.textContent = hintKey ? t(hintKey) : "";
  const failure = byId("git-banner-error");
  failure.hidden = !workspace.gitError;
  failure.textContent = workspace.gitError ? t("gitCheckFailed") : "";
  const button = byId("git-banner-recheck");
  button.disabled = workspace.gitChecking;
  button.textContent = t(workspace.gitChecking ? "gitRechecking" : "gitRecheck");
  const notice = byId("diff-git-notice");
  notice.hidden = !entry;
  notice.textContent = entry ? t(entry.diff) : "";
  byId("copy-patch").disabled = !renderedPatch || Boolean(entry);
  renderTerminalControls();
  renderContextCapsule();
  renderWelcomeContext();
}

// Only the newest request may mutate a workspace, so replies that arrive after a
// workspace switch or a newer check are dropped instead of reviving stale state.
function applyGit(state, request, git, failed = false) {
  if (request !== state.gitRequest || state.requests.signal.aborted) return;
  if (!failed) state.git = git && typeof git === "object" ? git : null;
  state.gitError = failed;
  state.gitChecking = false;
  if (workspace === state) renderGitState();
}

async function recheckGit() {
  const state = workspace;
  const token = session?.token;
  if (!token || state.gitChecking) return;
  const request = ++state.gitRequest;
  state.gitChecking = true;
  state.gitError = false;
  renderGitState();
  try {
    applyGit(state, request, await jsonApi("git/check", { token, signal: state.requests.signal }));
  } catch {
    applyGit(state, request, null, true);
  }
}
let sideTab = null;
let sideSelection = "diff";
let workspaceListKey;
let renderedPatch;
let dashboardOrigin;
const themeStorageKey = "harness.desktop.theme";
const themes = new Set(["obsidian", "slate", "forest", "violet", "paper"]);
const defaultTheme = "obsidian";
let activeTheme;

function getTheme() {
  if (activeTheme) return activeTheme;
  try {
    const saved = localStorage.getItem(themeStorageKey);
    if (themes.has(saved)) return saved;
  } catch {
    // The theme remains available for this window when storage is blocked.
  }
  return defaultTheme;
}

function applyTheme(themeId) {
  activeTheme = themes.has(themeId) ? themeId : defaultTheme;
  try {
    localStorage.setItem(themeStorageKey, activeTheme);
  } catch {
    // Keep the selected theme for this window.
  }
  document.documentElement.dataset.theme = activeTheme;
  for (const button of document.querySelectorAll("[data-theme-choice]")) {
    button.setAttribute("aria-pressed", String(button.dataset.themeChoice === activeTheme));
  }
  syncDashboardTheme();
}

function bindThemeControls() {
  applyTheme(getTheme());
  for (const button of document.querySelectorAll("[data-theme-choice]")) {
    button.addEventListener("click", () => applyTheme(button.dataset.themeChoice));
  }
}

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

const markdownFence = /^\s*(`{3,}|~{3,})\s*([^\s`~]*).*$/;
const markdownHeading = /^(#{1,6})\s+(.*)$/;
const markdownRule = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/;
const markdownQuote = /^\s*>\s?/;
const markdownBullet = /^\s*[-*+]\s+(.*)$/;
const markdownOrdered = /^\s*\d+[.)]\s+(.*)$/;
const markdownDelimiter = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;
const markdownInline = /(`+)([^`]+?)\1|\*\*([^*\n]+)\*\*|\*([^*\n]+)\*|~~([^~\n]+)~~|\[([^\]\n]*)\]\(([^)\s]+)\)/g;
const markdownClosingFences = { "`": /^\s*`{3,}\s*$/, "~": /^\s*~{3,}\s*$/ };

function markdownTableStart(lines, index) {
  return lines[index].includes("|") && lines[index + 1]?.includes("|") && markdownDelimiter.test(lines[index + 1]);
}

function markdownBlockKind(lines, index) {
  const line = lines[index];
  if (!line.trim()) return "blank";
  if (markdownFence.test(line)) return "fence";
  if (markdownHeading.test(line)) return "heading";
  if (markdownRule.test(line)) return "rule";
  if (markdownQuote.test(line)) return "quote";
  if (markdownTableStart(lines, index)) return "table";
  if (markdownBullet.test(line) || markdownOrdered.test(line)) return "list";
  return "paragraph";
}

function splitMarkdownRow(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(cell => cell.trim());
}

// Only http(s) links become anchors; every other scheme stays visible as plain text.
function safeMarkdownUrl(url) {
  return /^https?:\/\/[^\s<>"']+$/i.test(url);
}

function appendMarkdownInline(parent, text) {
  let cursor = 0;
  for (const match of text.matchAll(markdownInline)) {
    if (match.index > cursor) parent.append(document.createTextNode(text.slice(cursor, match.index)));
    if (match[2] !== undefined) {
      parent.append(element("code", match[2], "md-inline-code"));
    } else if (match[3] !== undefined) {
      const strong = element("strong");
      appendMarkdownInline(strong, match[3]);
      parent.append(strong);
    } else if (match[4] !== undefined) {
      const emphasis = element("em");
      appendMarkdownInline(emphasis, match[4]);
      parent.append(emphasis);
    } else if (match[5] !== undefined) {
      const deleted = element("del");
      appendMarkdownInline(deleted, match[5]);
      parent.append(deleted);
    } else if (safeMarkdownUrl(match[7])) {
      const link = element("a", null, "md-link");
      link.setAttribute("href", match[7]);
      link.setAttribute("target", "_blank");
      link.setAttribute("rel", "noopener noreferrer");
      appendMarkdownInline(link, match[6] || match[7]);
      parent.append(link);
    } else {
      parent.append(document.createTextNode(match[0]));
    }
    cursor = match.index + match[0].length;
  }
  if (cursor < text.length) parent.append(document.createTextNode(text.slice(cursor)));
}

async function copyMarkdownCode(button, code) {
  try {
    await desktop.copyText(code);
    button.textContent = t("mdCopied");
  } catch {
    // The button keeps offering a retry when the clipboard is unavailable.
  }
}

function markdownCodeBlock(language, code) {
  const block = element("div", null, "md-code");
  const head = element("div", null, "md-code-head");
  const copy = translated("button", "mdCopy", "md-code-copy");
  copy.type = "button";
  copy.addEventListener("click", () => { void copyMarkdownCode(copy, code); });
  head.append(element("span", language || t("mdCode"), "md-code-lang"), copy);
  const pre = element("pre", null, "md-code-pre");
  pre.append(element("code", code, "md-code-text"));
  block.append(head, pre);
  return block;
}

function markdownTable(header, rows) {
  const wrap = element("div", null, "md-table-wrap");
  const table = element("table", null, "md-table");
  const head = element("thead");
  const headRow = element("tr");
  for (const cell of header) {
    const th = element("th");
    th.setAttribute("scope", "col");
    appendMarkdownInline(th, cell);
    headRow.append(th);
  }
  const body = element("tbody");
  for (const values of rows) {
    const row = element("tr");
    for (const cell of values) {
      const td = element("td");
      appendMarkdownInline(td, cell);
      row.append(td);
    }
    body.append(row);
  }
  head.append(headRow);
  table.append(head, body);
  wrap.append(table);
  return wrap;
}

function appendMarkdownBlocks(parent, lines) {
  let index = 0;
  while (index < lines.length) {
    const kind = markdownBlockKind(lines, index);
    const line = lines[index];
    if (kind === "fence") {
      const [, marker, language] = markdownFence.exec(line);
      const code = [];
      const closing = markdownClosingFences[marker[0]];
      index += 1;
      while (index < lines.length && !closing.test(lines[index])) {
        code.push(lines[index]);
        index += 1;
      }
      index += 1;
      parent.append(markdownCodeBlock(language, code.join("\n")));
    } else if (kind === "heading") {
      const [, hashes, text] = markdownHeading.exec(line);
      const heading = element("h" + hashes.length);
      appendMarkdownInline(heading, text.trim());
      parent.append(heading);
      index += 1;
    } else if (kind === "rule") {
      parent.append(element("hr"));
      index += 1;
    } else if (kind === "quote") {
      const quoted = [];
      while (index < lines.length && markdownQuote.test(lines[index])) {
        quoted.push(lines[index].replace(markdownQuote, ""));
        index += 1;
      }
      const blockquote = element("blockquote");
      appendMarkdownBlocks(blockquote, quoted);
      parent.append(blockquote);
    } else if (kind === "table") {
      const header = splitMarkdownRow(line);
      const rows = [];
      index += 2;
      while (index < lines.length && lines[index].trim() && lines[index].includes("|")) {
        rows.push(splitMarkdownRow(lines[index]));
        index += 1;
      }
      parent.append(markdownTable(header, rows));
    } else if (kind === "list") {
      const ordered = markdownOrdered.test(line);
      const pattern = ordered ? markdownOrdered : markdownBullet;
      const list = element(ordered ? "ol" : "ul");
      while (index < lines.length && pattern.test(lines[index])) {
        const item = element("li");
        appendMarkdownInline(item, pattern.exec(lines[index])[1].trim());
        list.append(item);
        index += 1;
      }
      parent.append(list);
    } else if (kind === "blank") {
      index += 1;
    } else {
      const paragraph = element("p");
      let first = true;
      while (index < lines.length && markdownBlockKind(lines, index) === "paragraph") {
        if (!first) paragraph.append(element("br"));
        appendMarkdownInline(paragraph, lines[index].trim());
        first = false;
        index += 1;
      }
      parent.append(paragraph);
    }
  }
}

function renderMarkdown(source) {
  const body = element("div", null, "md-body");
  appendMarkdownBlocks(body, String(source ?? "").replace(/\r\n?/g, "\n").split("\n"));
  return body;
}

function createMarkdownBlock(text) {
  const block = element("div", null, "md-block");
  const toolbar = element("div", null, "md-toolbar");
  const modes = element("div", null, "segmented md-toggle");
  modes.setAttribute("role", "group");
  modes.dataset.i18nAria = "mdViewMode";
  modes.setAttribute("aria-label", t("mdViewMode"));
  const preview = translated("button", "mdPreview");
  preview.type = "button";
  preview.dataset.mdView = "preview";
  const raw = translated("button", "mdRaw");
  raw.type = "button";
  raw.dataset.mdView = "raw";
  modes.append(preview, raw);
  toolbar.append(modes);
  const body = renderMarkdown(text);
  const source = element("pre", String(text ?? ""), "md-raw");
  const show = mode => {
    body.hidden = mode !== "preview";
    source.hidden = mode !== "raw";
    preview.setAttribute("aria-pressed", String(mode === "preview"));
    raw.setAttribute("aria-pressed", String(mode === "raw"));
  };
  preview.addEventListener("click", () => show("preview"));
  raw.addEventListener("click", () => show("raw"));
  show("preview");
  block.append(toolbar, body, source);
  return block;
}

const errorNotices = {
  provider_auth_failed: { text: "errorProviderAuth", action: "errorOpenSettings" },
  workspace_session_expired: { text: "errorWorkspaceSession", action: "errorReconnect" },
  provider_rate_limited: { text: "errorRateLimited" },
  provider_quota_exceeded: { text: "errorQuota", action: "errorOpenSettings" },
  provider_timeout: { text: "errorTimeout", action: "errorOpenSettings" },
  missing_git: { text: "errorMissingGit", action: "gitRecheck" },
  budget_limit_exceeded: { text: "errorBudgetLimit", action: "errorOpenSettings" },
  budget_reconciliation_required: { text: "errorBudgetReconciliation", actions: ["errorOpenDiagnostics", "errorOpenSettings"] },
};
const errorActions = {
  errorOpenSettings: () => selectTab(byId("tab-settings"), true),
  errorReconnect: () => { void reconnectWorkspace(); },
  gitRecheck: () => { void recheckGit(); },
  errorOpenDiagnostics: () => { openDiagnostics(); },
};

// A known code replaces the raw failure text with a plain sentence, a direct
// action and the desensitized code label.
function errorNoticeNodes(code) {
  if (typeof code !== "string" || !Object.hasOwn(errorNotices, code)) return null;
  const entry = errorNotices[code];
  const nodes = document.createDocumentFragment();
  nodes.append(element("span", t(entry.text), "notice-text"));
  for (const action of entry.actions ?? (entry.action ? [entry.action] : [])) {
    const button = translated("button", action);
    button.type = "button";
    button.addEventListener("click", errorActions[action]);
    nodes.append(button);
  }
  nodes.append(element("small", t("errorCodeLabel", { code }), "notice-code mono"));
  return nodes;
}

function renderNotice(node, code) {
  const notice = errorNoticeNodes(code);
  node.hidden = !notice;
  node.replaceChildren(...(notice ? [notice] : []));
}

function renderMessage(id) {
  const node = byId(id);
  const state = messages.get(id);
  const notice = state ? errorNoticeNodes(state.code) : null;
  if (notice) node.replaceChildren(notice);
  else node.textContent = state ? t(state.key, state.params) + (state.detail ? "\n" + state.detail : "") : "";
  node.hidden = !state;
  node.classList.toggle("error", Boolean(state?.error));
}

function message(id, key, { params, detail, error = false, code } = {}) {
  if (key) messages.set(id, { key, params, detail, error, code });
  else messages.delete(id);
  renderMessage(id);
}

const localizedErrors = {
  "LLM_API_KEY is not configured": "llmMissing",
  "Too many active Solve jobs": "jobLimitReached",
  "Desktop service is shutting down": "serviceShuttingDown",
  "task must be nonempty": "taskRequired",
};

function problem(id, key, error) {
  const detail = error?.detail;
  const known = detail && Object.hasOwn(localizedErrors, detail);
  message(id, known ? localizedErrors[detail] : key, { error: true, detail: known ? "" : detail, code: error?.code });
}

const uiModeStorageKey = "harness-ui-mode";
const uiModes = new Set(["standard", "developer"]);
const advancedPanels = ["dashboard", "mcp", "pool"];
let uiMode;

function getUiMode() {
  if (uiMode) return uiMode;
  try {
    const saved = localStorage.getItem(uiModeStorageKey);
    if (uiModes.has(saved)) return saved;
  } catch {
    // The mode stays available for this window when storage is blocked.
  }
  return "standard";
}

// Standard mode only hides the advanced entry points. Drafts, the selected
// thread, workspace trust and budget state stay untouched.
function applyUiMode(mode) {
  uiMode = uiModes.has(mode) ? mode : "standard";
  try {
    localStorage.setItem(uiModeStorageKey, uiMode);
  } catch {
    // Keep the selected mode for this window.
  }
  const developer = uiMode === "developer";
  for (const panel of advancedPanels) byId("tab-" + panel).hidden = !developer;
  byId("run-extras").hidden = !developer;
  for (const [id, value] of [["mode-standard", "standard"], ["mode-developer", "developer"]]) {
    byId(id).setAttribute("aria-pressed", String(value === uiMode));
  }
  if (!developer && advancedPanels.includes(activePanel)) selectTab(tabs[0]);
  renderRunOptions();
}

function bindStage4B() {
  applyUiMode(getUiMode());
  for (const [id, mode] of [["mode-standard", "standard"], ["mode-developer", "developer"]]) {
    byId(id).addEventListener("click", () => applyUiMode(mode));
  }
  byId("clear-history").addEventListener("click", () => {
    workspace.historyArmed = true;
    message("clear-history-message");
    renderHistoryClear();
  });
  byId("clear-history-confirm-button").addEventListener("click", () => { void clearHistory(); });
  byId("clear-history-cancel").addEventListener("click", () => {
    workspace.historyArmed = false;
    renderHistoryClear();
  });
}

let updateState = null;
let updateBusy = false;
let updateNoticeKey = null;
let restartBusy = false;
let restartFailed = false;
let diagnosticsPreview = null;
let diagnosticsFile = null;
let diagnosticsOpen = false;
let diagnosticsBusy = false;
let diagnosticsNote = null;

const updateStatusKeys = {
  unsupported: "updateStatusUnsupported",
  idle: "updateStatusIdle",
  checking: "updateStatusChecking",
  up_to_date: "updateStatusUpToDate",
  blocked: "updateStatusBlocked",
  downloading: "updateStatusDownloading",
  downloaded: "updateStatusDownloaded",
  installing: "updateStatusInstalling",
  error: "updateStatusError",
};
const updateBadgeKeys = {
  unsupported: "updateBadgeUnsupported",
  idle: "updateBadgeIdle",
  checking: "updateBadgeChecking",
  up_to_date: "updateBadgeUpToDate",
  blocked: "updateBadgeBlocked",
  downloading: "updateBadgeDownloading",
  downloaded: "updateBadgeDownloaded",
  installing: "updateBadgeInstalling",
  error: "updateBadgeError",
};
const updateBlockedKeys = {
  unsigned_dev: "updateBlockedUnsignedDev",
  linux_deb_manual: "updateBlockedLinuxDebManual",
  rollout_paused: "updateBlockedRolloutPaused",
  outside_rollout: "updateBlockedOutsideRollout",
  release_changed: "updateBlockedReleaseChanged",
  active_jobs: "updateBlockedActiveJobs",
  workspace_unavailable: "updateBlockedWorkspaceUnavailable",
  workspace_busy: "updateBlockedWorkspaceBusy",
  draft_confirmation_canceled: "updateBlockedDraftConfirmationCanceled",
};
const updateErrorKeys = {
  signature_invalid: "updateErrorSignatureInvalid",
  checksum_mismatch: "updateErrorChecksumMismatch",
  network_error: "updateErrorNetwork",
  update_failed: "updateErrorFailed",
};
const updateMigrationKeys = {
  signed_repair_required: "updateMigrationSignedRepairRequired",
  upgrade_backup_preserved: "updateMigrationUpgradeBackupPreserved",
  rollback_reconciliation_required: "updateMigrationRollbackReconciliation",
  migration_reconciliation_required: "updateMigrationMigrationReconciliation",
  upgrade_start_failed: "updateMigrationUpgradeStartFailed",
};

function enumKey(table, value, fallback) {
  return typeof value === "string" && Object.hasOwn(table, value) ? table[value] : fallback;
}

function updateTone(status) {
  if (["up_to_date", "downloaded"].includes(status)) return "good";
  if (["checking", "downloading", "installing"].includes(status)) return "warm";
  if (["error", "blocked"].includes(status)) return "bad";
  return "";
}

function rollbackSentence(state) {
  return typeof state.previousVersion === "string" && state.previousVersion
    ? t("updateRollbackAvailable", { version: state.previousVersion })
    : t("updateRollbackAvailableUnknown");
}

function updateSentences(state) {
  const parts = [t(enumKey(updateStatusKeys, state.status, "updateStatusIdle"))];
  if (typeof state.updateVersion === "string" && state.updateVersion) {
    parts.push(t("updateAvailableVersion", { version: state.updateVersion }));
  }
  const blocked = enumKey(updateBlockedKeys, state.blockedReason, null);
  if (blocked) parts.push(t(blocked));
  const failed = enumKey(updateErrorKeys, state.errorCode, null);
  if (failed) parts.push(t(failed));
  if (state.rolloutPaused === true) parts.push(t("updateRolloutPaused"));
  else if (Number.isInteger(state.rolloutPercent)) {
    parts.push(t("updateRolloutPercent", { percent: state.rolloutPercent }));
  }
  const migration = enumKey(updateMigrationKeys, state.migrationNotice, null);
  if (migration) parts.push(t(migration));
  if (state.rollbackAvailable === true) parts.push(rollbackSentence(state));
  return parts.join(" ");
}

function updateAttentionSentences(state) {
  const parts = [];
  const migration = enumKey(updateMigrationKeys, state.migrationNotice, null);
  if (migration) parts.push(t(migration));
  if (state.rollbackAvailable === true) parts.push(rollbackSentence(state));
  return parts.join(" ");
}

function renderVersion() {
  const version = updateState?.appVersion ?? session?.appVersion;
  if (version) byId("version").textContent = "v" + version;
}

function renderUpdateCard() {
  const state = updateState ?? {};
  const version = state.appVersion ?? session?.appVersion;
  byId("update-version").textContent = version ? "v" + version : "";
  const badge = byId("update-status-badge");
  badge.textContent = t(enumKey(updateBadgeKeys, state.status, "updateBadgeIdle"));
  badge.dataset.tone = updateTone(state.status);
  for (const [id, channel] of [["update-channel-stable", "stable"], ["update-channel-beta", "beta"]]) {
    byId(id).setAttribute("aria-pressed", String((state.channel ?? "stable") === channel));
  }
  byId("update-status-text").textContent = updateSentences(state);
  const notice = byId("update-notice");
  notice.hidden = !updateNoticeKey;
  notice.classList.toggle("error", Boolean(updateNoticeKey));
  notice.textContent = updateNoticeKey ? t(updateNoticeKey) : "";
  byId("update-check").disabled = updateBusy || ["checking", "downloading", "installing"].includes(state.status);
  const ready = state.status === "downloaded";
  const install = byId("update-install");
  install.hidden = !ready;
  install.disabled = !ready || updateBusy;
  byId("update-install-hint").hidden = !ready;
}

function renderUpdateBanner() {
  const state = updateState ?? {};
  const ready = state.status === "downloaded";
  const attention = Boolean(enumKey(updateMigrationKeys, state.migrationNotice, null))
    || state.rollbackAvailable === true;
  const banner = byId("update-banner");
  banner.hidden = !(ready || attention);
  if (banner.hidden) return;
  banner.dataset.tone = ready ? "info" : "warn";
  byId("update-banner-title").textContent = t(ready ? "updateReadyTitle" : "updateAttentionTitle");
  byId("update-banner-text").textContent = ready
    ? t("updateReadyText", { version: state.updateVersion ?? "" })
    : updateAttentionSentences(state);
  const install = byId("update-banner-install");
  install.hidden = !ready;
  install.disabled = !ready || updateBusy;
}

function applyUpdateState(next) {
  updateState = next && typeof next === "object" ? next : null;
  renderVersion();
  renderUpdateCard();
  renderUpdateBanner();
}

async function checkForUpdates() {
  if (updateBusy || !desktop?.checkForUpdates) return;
  updateBusy = true;
  updateNoticeKey = null;
  renderUpdateCard();
  try {
    applyUpdateState(await desktop.checkForUpdates());
  } catch {
    updateNoticeKey = "updateCheckFailed";
  } finally {
    updateBusy = false;
    renderUpdateCard();
    renderUpdateBanner();
  }
}

async function changeUpdateChannel(channel) {
  if (updateBusy || !desktop?.setUpdateChannel || updateState?.channel === channel) return;
  updateBusy = true;
  updateNoticeKey = null;
  renderUpdateCard();
  try {
    applyUpdateState(await desktop.setUpdateChannel(channel));
  } catch {
    updateNoticeKey = "updateChannelFailed";
  } finally {
    updateBusy = false;
    renderUpdateCard();
    renderUpdateBanner();
  }
}

async function installUpdate() {
  if (updateBusy || !desktop?.installUpdate || updateState?.status !== "downloaded") return;
  updateBusy = true;
  updateNoticeKey = null;
  renderUpdateCard();
  renderUpdateBanner();
  try {
    applyUpdateState(await desktop.installUpdate());
  } catch {
    updateNoticeKey = "updateInstallFailed";
  } finally {
    updateBusy = false;
    renderUpdateCard();
    renderUpdateBanner();
  }
}

function activeWorkspaceEntry() {
  const id = session?.activeWorkspaceId;
  return (session?.workspaces ?? []).find(entry => entry.id === id) ?? null;
}

function backendDown(entry) {
  return entry?.status === "recovering" || entry?.status === "crashed";
}

function activeBackendStatus() {
  const status = activeWorkspaceEntry()?.status ?? session?.status;
  return status === "recovering" || status === "crashed" ? status : null;
}

function recoveryExitParts(entry) {
  if (!entry) return [];
  const parts = [];
  if (Number.isSafeInteger(entry.lastExitCode)) parts.push(t("exitCode", { code: entry.lastExitCode }));
  if (typeof entry.lastExitSignal === "string" && entry.lastExitSignal) {
    parts.push(t("recoveryExitSignal", { signal: entry.lastExitSignal }));
  }
  if (entry.lastErrorCode === "backend_exited") parts.push(t("recoveryErrorBackendExited"));
  else if (entry.lastErrorCode === "backend_restart_failed") parts.push(t("recoveryErrorRestartFailed"));
  if (Number.isSafeInteger(entry.restartAttempts) && entry.restartAttempts > 0) {
    parts.push(t("recoveryAttempts", { count: entry.restartAttempts }));
  }
  return parts;
}

function renderRecoveryBanner() {
  const banner = byId("recovery-banner");
  const status = activeBackendStatus();
  banner.hidden = !status;
  if (!status) return;
  const crashed = status === "crashed";
  banner.dataset.tone = crashed ? "error" : "warn";
  byId("recovery-banner-title").textContent = t(crashed ? "recoveryCrashedTitle" : "recoveryRecoveringTitle");
  byId("recovery-banner-text").textContent = t(crashed ? "recoveryCrashedText" : "recoveryRecoveringText");
  const parts = recoveryExitParts(activeWorkspaceEntry());
  const detail = byId("recovery-banner-detail");
  detail.hidden = !parts.length;
  detail.textContent = parts.join(" · ");
  const failure = byId("recovery-banner-error");
  failure.hidden = !(crashed && restartFailed);
  failure.textContent = crashed && restartFailed ? t("recoveryFailed") : "";
  const restart = byId("recovery-restart");
  restart.disabled = !crashed || restartBusy;
  restart.textContent = t(crashed ? (restartBusy ? "recoveryRestarting" : "recoveryRestart") : "recoveryRecoveringAction");
}

async function restartBackend() {
  const id = session?.activeWorkspaceId;
  if (!id || restartBusy || activeBackendStatus() !== "crashed" || !desktop?.restartWorkspace) return;
  restartBusy = true;
  restartFailed = false;
  renderRecoveryBanner();
  try {
    applySession(await desktop.restartWorkspace(id));
  } catch {
    restartFailed = true;
  } finally {
    restartBusy = false;
    renderRecoveryBanner();
  }
}

// Approvals belong to a backend process. Once that process is gone the request
// can no longer be answered, so the stale entry must not stay on screen.
function clearStaleApprovals(next) {
  let down = false;
  for (const entry of next.workspaces ?? []) {
    if (!backendDown(entry)) continue;
    down = true;
    const state = workspaceStates.get(entry.id);
    if (state) state.approvals = [];
  }
  if (down) renderApproval();
}

function diagnosticsNoteText(note) {
  return t(note.key, note.params ?? {});
}

function renderDiagnostics() {
  const modal = byId("diagnostics-modal");
  modal.hidden = !diagnosticsOpen;
  if (!diagnosticsOpen) return;
  const preview = diagnosticsPreview;
  byId("diagnostics-generated").textContent = preview?.generatedAt
    ? t("diagnosticsGenerated", { time: new Date(preview.generatedAt).toLocaleString(getLang()) }) : "";
  const offline = byId("diagnostics-offline");
  offline.hidden = !preview?.offline;
  offline.textContent = preview?.offline ? t("diagnosticsOfflineBadge") : "";
  const note = byId("diagnostics-offline-note");
  note.hidden = !preview?.offline;
  note.textContent = preview?.offline ? t("diagnosticsOfflineNote") : "";
  const files = Array.isArray(preview?.files) ? preview.files : [];
  const selected = files.find(file => file.name === diagnosticsFile) ?? files[0] ?? null;
  if (selected) diagnosticsFile = selected.name;
  byId("diagnostics-tabs").replaceChildren(...files.map(file => {
    const button = element("button", file.name);
    button.type = "button";
    button.setAttribute("aria-pressed", String(file.name === diagnosticsFile));
    button.addEventListener("click", () => {
      diagnosticsFile = file.name;
      renderDiagnostics();
    });
    return button;
  }));
  byId("diagnostics-content").textContent = selected
    ? selected.content
    : t(diagnosticsBusy ? "diagnosticsLoading" : "diagnosticsEmpty");
  const status = byId("diagnostics-message");
  status.hidden = !diagnosticsNote;
  status.classList.toggle("error", Boolean(diagnosticsNote?.error));
  status.textContent = diagnosticsNote ? diagnosticsNoteText(diagnosticsNote) : "";
  byId("diagnostics-refresh").disabled = diagnosticsBusy;
  byId("diagnostics-save").disabled = diagnosticsBusy || !preview;
}

function openDiagnostics() {
  diagnosticsOpen = true;
  diagnosticsNote = null;
  byId("diagnostics-modal").hidden = false;
  byId("diagnostics-close").focus();
  void loadDiagnosticsPreview();
}

function closeDiagnostics() {
  diagnosticsOpen = false;
  byId("diagnostics-modal").hidden = true;
}

async function loadDiagnosticsPreview() {
  if (diagnosticsBusy || !desktop?.previewDiagnostics) return;
  diagnosticsBusy = true;
  diagnosticsNote = null;
  renderDiagnostics();
  try {
    const preview = await desktop.previewDiagnostics();
    diagnosticsPreview = preview && typeof preview === "object" ? preview : null;
    diagnosticsFile = null;
  } catch {
    diagnosticsPreview = null;
    diagnosticsNote = { key: "diagnosticsPreviewFailed", error: true };
  } finally {
    diagnosticsBusy = false;
    renderDiagnostics();
  }
}

async function saveDiagnostics() {
  if (diagnosticsBusy || !desktop?.exportDiagnostics) return;
  diagnosticsBusy = true;
  diagnosticsNote = { key: "diagnosticsSaving" };
  renderDiagnostics();
  try {
    const result = await desktop.exportDiagnostics();
    if (result?.saved) {
      diagnosticsNote = { key: "diagnosticsSaved", params: { fileName: result.fileName ?? "", bytes: result.bytes ?? 0 } };
    } else if (result?.canceled) {
      diagnosticsNote = { key: "diagnosticsCanceled" };
    } else {
      diagnosticsNote = { key: "diagnosticsSaveFailed", error: true };
    }
  } catch {
    diagnosticsNote = { key: "diagnosticsSaveFailed", error: true };
  } finally {
    diagnosticsBusy = false;
    renderDiagnostics();
  }
}

async function api(route, { data, cursor, signal = workspaceRequests.signal, token = session?.token } = {}) {
  if (!token) throw new Error(t("workspaceNeeded"));
  const headers = { "X-Harness-Token": token };
  if (cursor !== undefined) headers["Last-Event-ID"] = String(cursor);
  if (data !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch("/api/studio/" + route, {
    method: data === undefined ? "GET" : "POST", headers, signal,
    body: data === undefined ? undefined : JSON.stringify(data), cache: "no-store",
  });
  if (!response.ok) {
    const detail = await response.json().catch(() => null);
    const error = new Error(t("requestFailed", { status: response.status }));
    error.status = response.status;
    error.detail = typeof detail?.error === "string" ? detail.error : undefined;
    error.code = typeof detail?.error_code === "string" ? detail.error_code : undefined;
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
  if (["running", "cancelling", "interrupted"].includes(status)) return "warm";
  return "";
}

function active(job) {
  return ["running", "cancelling"].includes(job?.status);
}

function updateControls() {
  const currentRunning = active(thread?.snapshot);
  byId("start").hidden = currentRunning;
  byId("start").disabled = workspace.submitting || currentRunning || !session?.token || restrictedWorkspace();
  byId("stop").hidden = !currentRunning;
  byId("stop").disabled = !currentRunning || workspace.pendingCancels.has(thread.snapshot.job_id)
    || thread.snapshot.status === "cancelling";
  byId("stop").title = currentRunning ? thread.snapshot.task : "";
  byId("refresh-dashboard").disabled = !session?.apiBaseUrl;
  renderJobDuration();
}

function formatCost(value) {
  return new Intl.NumberFormat(getLang(), {
    style: "currency", currency: "CNY", currencyDisplay: "narrowSymbol",
    minimumFractionDigits: 4, maximumFractionDigits: 4,
  }).format(value ?? 0);
}

function renderMetrics(job) {
  const badge = byId("job-state");
  badge.textContent = t(job ? statusKey(job.status) : "idle");
  badge.dataset.tone = tone(job?.status);
  byId("job-steps").textContent = job?.steps ?? 0;
  byId("job-cache").textContent = job?.cache_hit_rate == null ? "—" : new Intl.NumberFormat(getLang(), {
    style: "percent", maximumFractionDigits: 1,
  }).format(job.cache_hit_rate);
  byId("job-cost").textContent = formatCost(job?.cost_cny);
}

function setPatch(patch = "", force = false) {
  if (!force && renderedPatch === patch) return;
  renderedPatch = patch;
  renderPatch();
}

function jobRoute(job) {
  return "solve/jobs/" + encodeURIComponent(job.job_id);
}

function renderHistoryNotice() {
  const history = workspace.history;
  const degraded = Boolean(history?.degraded);
  message("history-degraded", degraded ? "historyDegraded" : null, {
    detail: degraded ? (history.degraded_reason ?? "") : "",
  });
}

function renderHistoryClear() {
  const armed = Boolean(workspace.historyArmed);
  byId("clear-history").hidden = armed;
  byId("clear-history").disabled = historyClearing || restrictedWorkspace() || !session?.token;
  byId("clear-history-confirm").hidden = !armed;
  byId("clear-history-confirm-button").disabled = historyClearing;
  byId("clear-history-cancel").disabled = historyClearing;
}

async function clearHistory() {
  const state = workspace;
  const token = session?.token;
  const signal = state.requests.signal;
  if (historyClearing || restrictedWorkspace() || !token) return;
  historyClearing = true;
  message("clear-history-message", "historyClearing");
  renderHistoryClear();
  try {
    const result = await jsonApi("solve/history/clear", { data: {}, token, signal });
    if (signal.aborted) return;
    state.historyArmed = false;
    message("clear-history-message", "historyCleared", {
      params: { cleared: result?.cleared ?? 0, retained: result?.retained_active ?? 0 },
    });
    await refreshJobs(state, token);
  } catch (error) {
    if (!signal.aborted) problem("clear-history-message", "historyClearFailed", error);
  } finally {
    historyClearing = false;
    renderHistoryClear();
  }
}

function threadMatches(job, query) {
  if (threadFilter === "running" && !active(job)) return false;
  if (threadFilter === "done" && (active(job) || tone(job.status) === "bad")) return false;
  if (threadFilter === "failed" && tone(job.status) !== "bad") return false;
  return !query || String(job.task ?? "").toLowerCase().includes(query);
}

function renderHistory() {
  const list = byId("recent-jobs");
  const focused = list.contains(document.activeElement) ? document.activeElement.dataset.job : null;
  const nodes = document.createDocumentFragment();
  let restoreFocus;
  renderHistoryNotice();
  renderHistoryClear();
  const query = byId("thread-search").value.trim().toLowerCase();
  const matches = workspace.jobs.filter(job => threadMatches(job, query));
  if (!workspace.jobs.length) nodes.append(translated("li", workspace.historyState, "muted"));
  else if (!matches.length) nodes.append(translated("li", "noMatchingThreads", "muted"));
  for (const job of matches) {
    const button = element("button");
    button.type = "button";
    button.dataset.job = job.job_id;
    button.title = job.task + " · " + t(statusKey(job.status));
    button.setAttribute("aria-current", String(thread?.snapshot.job_id === job.job_id));
    const dot = element("span", null, "dot");
    dot.dataset.tone = tone(job.status);
    button.append(dot, element("span", job.task, "thread-name"));
    if (job.persisted) {
      const status = element("span", t(statusKey(job.status)), "badge thread-badge");
      status.dataset.tone = tone(job.status);
      button.append(status, element("span", t("historyRestored"), "badge thread-badge"));
    }
    button.append(element("span", t("threadMeta", { steps: job.steps ?? 0, cost: formatCost(job.cost_cny) }), "thread-meta mono"));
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
    const text = summaryText(job);
    byId("summary-text").replaceChildren(createMarkdownBlock(text));
    const errors = [...new Set(job.errors ?? [])];
    byId("summary-errors").hidden = !errors.length;
    byId("summary-errors").textContent = errors.join("\n");
  }
  renderNotice(byId("summary-notice"), complete ? job.error_code : null);
  renderRollback();
  renderSummaryActions();
  renderJobDuration();
}

function summaryText(job) {
  if (!job) return "";
  return job.summary === "Solve cancelled" ? t("runCancelled") : job.summary || t(statusKey(job.status));
}

function updateSnapshot(view, snapshot) {
  if (thread !== view || (!active(view.snapshot) && active(snapshot))) return;
  if (view.snapshot.status === "cancelling" && snapshot.status === "running") return;
  view.snapshot = { ...view.snapshot, ...snapshot };
  setPatch(view.snapshot.patch);
  renderThreadHeader();
  updateControls();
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
  if (type === "approval_required") {
    noteApproval(event.payload);
    return;
  }
  if (type === "approval_resolved") {
    resolveApproval(event.payload);
    return;
  }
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
    const category = toolCategory(kind, data, scope);
    const node = element("details", null, "event");
    node.dataset.kind = scope ? "explorer" : isTool ? "tool" : "event";
    node.dataset.toolCategory = category;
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
    const preview = element("span", eventPreview(kind, data), "event-preview mono");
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
    const icon = toolCategoryIcon(category);
    if (icon) summary.append(icon);
    summary.append(label, preview, status, hide);
    const body = element("div", null, "event-body");
    node.append(summary, body);
    card = { node, body, status };
    node.addEventListener("toggle", () => { if (thread?.cards.includes(node)) renderStepsBar(); });
    view.cards.push(node);
    log.append(node);
    if (callKey) view.calls.set(callKey, card);
  }

  if (kind === "action") {
    if (data.thought) card.body.append(createMarkdownBlock(data.thought));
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
    if (data.content) card.body.append(createMarkdownBlock(data.content));
    if (names) {
      const calls = element("p", t("toolCalls", { names }), "muted");
      calls.dataset.calls = names;
      card.body.append(calls);
    }
    if (!data.content && !names && data.finish_reason) card.body.append(element("pre", data.finish_reason));
  } else {
    const text = data.message ?? data.summary;
    card.body.append(text ? createMarkdownBlock(text) : element("pre", JSON.stringify(data, null, 2)));
  }
  if (isError) card.node.dataset.tone = "bad";
  const key = card.node.dataset.tone === "bad" ? "resultError"
    : kind === "action" ? "toolPending" : kind === "observation" ? "resultOk" : "eventRecorded";
  card.node.dataset.pending = String(key === "toolPending");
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
      view.retry = retry;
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

function selectThread(job, { preservePanel = false } = {}) {
  closeComposerMenu();
  if (!preservePanel) selectTab(tabs[0]);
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
  updateControls();
  byId("welcome").hidden = Boolean(thread);
  byId("thread").hidden = !thread;
  renderStepsBar();
  recentLog().scrollTop = 0;
}

function newThread({ preservePanel = false } = {}) {
  closeComposerMenu();
  if (!preservePanel) selectTab(tabs[0]);
  discardThread();
  byId("welcome").hidden = false;
  byId("thread").hidden = true;
  byId("events").replaceChildren();
  renderStepsBar();
  byId("solve-form").reset();
  syncComposer(false);
  setPatch();
  message("solve-message");
  message("diff-message");
  renderThreadHeader();
  renderHistory();
  updateControls();
  if (activePanel === "solve") byId("task").focus();
}

async function refreshJobs(state = workspace, token = session?.token) {
  if (!token) return;
  const request = ++state.jobsRequest;
  const signal = state.requests.signal;
  try {
    const result = await jsonApi("solve/jobs", { token, signal });
    if (signal.aborted || request !== state.jobsRequest) return;
    state.jobs = result.jobs;
    state.historyState = "noThreads";
    if (workspace === state) {
      const selected = state.jobs.find(job => job.job_id === thread?.snapshot.job_id);
      if (selected && !thread.done && (active(selected) || !thread.snapshotLoading)) {
        updateSnapshot(thread, selected);
        if (!active(selected)) scheduleSnapshot(thread, 0);
      }
      updateControls();
      renderHistory();
    }
    renderWorkspace();
  } catch {
    if (signal.aborted || request !== state.jobsRequest || state.jobs.length) return;
    state.historyState = "historyError";
    if (workspace === state) renderHistory();
  }
}

function refreshAllJobs(skip) {
  for (const entry of session?.workspaces ?? []) {
    const state = workspaceStates.get(entry.id);
    if (state && state !== skip && !state.polling && !backendDown(entry)) {
      state.polling = refreshJobs(state, entry.token).finally(() => { state.polling = null; });
    }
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
  ["budget-fields", "harness", [
    ["daily_max_cost_usd", "number", { min: 0, step: "any", nullable: true }],
    ["monthly_max_cost_usd", "number", { min: 0, step: "any", nullable: true }],
    ["require_command_approval", "checkbox"],
  ]],
];
const settingsInputs = new Map();
let settings;
let settingsBusy = false;
let settingsLoading = false;
let settingsGeneration = 0;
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
        input.required = options.required || (type === "number" && !options.nullable);
        if (options.inputMode) input.inputMode = options.inputMode;
        for (const name of ["min", "max", "step", "list"]) {
          if (options[name] !== undefined) input.setAttribute(name, options[name]);
        }
        if (options.placeholderKey) input.dataset.i18nPlaceholder = options.placeholderKey;
      }
      if (type === "checkbox") label.append(input, caption);
      else label.append(caption, input);
      byId(id).append(label);
      settingsInputs.set(section + "." + key, { section, key, input, nullable: Boolean(options.nullable) });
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

function syncComposer(preserve = true, previousSettings, draftModel) {
  const model = byId("run-model");
  const old = draftModel ?? (preserve ? model.value : "");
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
  renderRunOptions();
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
  syncComposer(Boolean(previous || workspace.view?.composer), previous);
  selectedProvider = null;
  renderProviderPresets();
  updateGateway();
}

function editSettingsControls() {
  byId("settings-fields").disabled = !settings || settingsBusy || settingsLoading;
  updateControls();
}

async function loadSettings() {
  if (!session?.token || settingsLoading || settingsBusy) return;
  const generation = settingsGeneration;
  settingsLoading = true;
  editSettingsControls();
  message("settings-message", "settingsLoading");
  try {
    const snapshot = await jsonApi("settings");
    if (generation !== settingsGeneration) return;
    applySettings(snapshot);
    message("settings-message");
    void refreshCredentialsStatus();
    maybeOpenOnboarding();
  } catch (error) {
    if (generation === settingsGeneration) problem("settings-message", "settingsFailed", error);
  } finally {
    if (generation === settingsGeneration) {
      settingsLoading = false;
      updateGateway();
      editSettingsControls();
    }
  }
}

function readSettingsUpdate() {
  const updates = {};
  for (const { section, key, input, nullable } of settingsInputs.values()) {
    const value = input.type === "checkbox" ? input.checked
      : nullable && input.value.trim() === "" ? null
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
  const notice = errorNoticeNodes(probe.error_code);
  if (notice) {
    const row = element("div", null, "notice");
    row.replaceChildren(notice);
    output.append(row);
    return;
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
  if (!settings || settingsBusy || settingsLoading) return false;
  const data = reset ? { reset: true } : readSettingsUpdate();
  const credentials = reset ? null : credentialsChange(data);
  const secure = Boolean(credentials) && Boolean(desktop?.saveCredentials);
  const generation = settingsGeneration;
  settingsBusy = true;
  editSettingsControls();
  message("settings-message", "saving");
  try {
    const snapshot = await jsonApi("settings", {
      data: secure ? stripCredentials(data) : data, signal: workspace.requests.signal,
    });
    if (generation !== settingsGeneration) return false;
    gatewayProbe = undefined;
    clearProbe();
    applySettings(snapshot);
    loadedPool = false;
    if (!secure) void refreshCredentialsStatus();
    else if (!(await applyCredentials(credentials))) return false;
    message("settings-message", reset ? "resetDone" : "saved");
    return true;
  } catch (error) {
    if (generation === settingsGeneration) problem("settings-message", "saveFailed", error);
    return false;
  } finally {
    settingsBusy = false;
    if (generation !== settingsGeneration) await loadSettings();
    editSettingsControls();
  }
}

async function testConnection() {
  if (!settings || settingsBusy || settingsLoading) return;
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
  const signal = workspaceRequests.signal;
  const installed = !testKey && !Object.hasOwn(data, "base_url") && !Object.hasOwn(data, "model");
  settingsBusy = true;
  editSettingsControls();
  message("settings-message");
  probe = { pending: true };
  renderProbe();
  try {
    const result = await jsonApi("settings/test", { data });
    if (signal.aborted) return;
    probe = result;
    if (installed) gatewayProbe = probe.ok;
  } catch (error) {
    if (!signal.aborted) probe = { ok: false, detail: error.detail, error_code: error.code };
  } finally {
    settingsBusy = false;
    if (signal.aborted) await loadSettings();
    else {
      renderProbe();
      updateGateway();
    }
    editSettingsControls();
  }
}

const onboardingStorageKey = "harness.desktop.onboarding";
const presetRateFields = ["input_cost_per_1m_cny", "cached_input_cost_per_1m_cny", "output_cost_per_1m_cny"];
let selectedProvider = null;
let credentialsStatus = null;
let rollbackBusy = false;
let approvalBusy = false;
let approvalShownId = null;
let onboardingOpen = false;
let onboardingStep = 1;
let onboardingBusy = false;
let onboardingProbe = null;
let onboardingDraft = { provider: null, base_url: "", requires_api_key: true };

function usd(value) {
  return new Intl.NumberFormat(getLang(), {
    style: "currency", currency: "USD", currencyDisplay: "narrowSymbol",
    minimumFractionDigits: 2, maximumFractionDigits: 4,
  }).format(Number.isFinite(value) ? value : 0);
}

function providerPresets() {
  return Array.isArray(settings?.provider_presets) ? settings.provider_presets : [];
}

function presetModel(preset, modelId) {
  const models = Array.isArray(preset?.models) ? preset.models : [];
  return models.find(item => item.id === modelId) ?? models[0] ?? null;
}

function applyPreset(preset, modelId) {
  if (!preset) return;
  const model = presetModel(preset, modelId);
  getSetting("llm", "base_url").value = preset.base_url ?? "";
  if (model) {
    getSetting("llm", "model").value = model.id;
    for (const field of presetRateFields) getSetting("llm", field).value = model[field] ?? "";
  }
  clearProbe();
}

function renderProviderNote() {
  const note = byId("provider-note");
  const lines = [];
  if (selectedProvider) {
    if (selectedProvider.requires_api_key === false) lines.push(t("providerNoKey"));
    const model = presetModel(selectedProvider, getSetting("llm", "model").value.trim());
    if (model) {
      lines.push(t("providerRates", {
        input: model.input_cost_per_1m_usd ?? 0,
        cached: model.cached_input_cost_per_1m_usd ?? 0,
        output: model.output_cost_per_1m_usd ?? 0,
      }));
    }
    if (selectedProvider.pricing_date) lines.push(t("providerPricing", { date: selectedProvider.pricing_date }));
  }
  note.textContent = lines.join("\n");
  note.hidden = !lines.length;
}

function renderProviderPresets() {
  const nodes = document.createDocumentFragment();
  for (const preset of providerPresets()) {
    const button = element("button", preset.label ?? preset.id);
    button.type = "button";
    button.dataset.provider = preset.id;
    button.setAttribute("aria-pressed", String(selectedProvider?.id === preset.id));
    button.addEventListener("click", () => selectProvider(preset));
    nodes.append(button);
  }
  byId("provider-presets").replaceChildren(nodes);
  const models = document.createDocumentFragment();
  for (const model of selectedProvider?.models ?? []) {
    const button = element("button", model.id);
    button.type = "button";
    button.dataset.model = model.id;
    button.addEventListener("click", () => selectProviderModel(model.id));
    models.append(button);
  }
  byId("provider-models").replaceChildren(models);
  renderProviderNote();
}

function selectProvider(preset) {
  selectedProvider = preset;
  applyPreset(preset, getSetting("llm", "model").value.trim());
  renderProviderPresets();
  void refreshCredentialsStatus();
}

function selectProviderModel(modelId) {
  applyPreset(selectedProvider, modelId);
  renderProviderPresets();
}

function credentialsBaseUrl() {
  const value = getSetting("llm", "base_url").value.trim();
  return /^https?:\/\/[^\s/?#]+/i.test(value) ? value : "";
}

async function refreshCredentialsStatus() {
  const baseUrl = desktop?.getCredentialsStatus && session?.token ? credentialsBaseUrl() : "";
  if (!baseUrl) {
    credentialsStatus = null;
    renderKeychain();
    return;
  }
  try {
    credentialsStatus = await desktop.getCredentialsStatus({ base_url: baseUrl });
  } catch {
    credentialsStatus = null;
  }
  renderKeychain();
}

function renderKeychain() {
  const storage = credentialsStatus?.storage;
  const key = !desktop?.getCredentialsStatus || !storage ? "keychainUnavailable"
    : storage === "keychain" ? "keychainEncrypted" : "keychainMemory";
  const badge = byId("keychain-badge");
  badge.textContent = t(key);
  badge.dataset.tone = key === "keychainEncrypted" ? "good" : key === "keychainMemory" ? "warm" : "";
  byId("keychain-detail").textContent = credentialsStatus
    ? t(credentialsStatus.configured ? "keychainDetail" : "keychainNone", { count: credentialsStatus.api_key_count ?? 0 })
    : "";
}

function credentialsChange(data) {
  const llm = data.llm;
  if (!llm) return null;
  const baseUrl = typeof llm.base_url === "string" ? llm.base_url : settings.llm.base_url;
  if (llm.clear_api_key || llm.clear_api_keys) return { baseUrl, clear: true };
  const apiKey = llm.api_key ?? "";
  const apiKeys = llm.api_keys ?? "";
  return apiKey || apiKeys ? { baseUrl, apiKey, apiKeys } : null;
}

function stripCredentials(data) {
  const { api_key, api_keys, clear_api_key, clear_api_keys, ...llm } = data.llm;
  return { ...data, llm };
}

async function applyCredentials(change) {
  try {
    credentialsStatus = change.clear
      ? await desktop.clearCredentials({ base_url: change.baseUrl })
      : await desktop.saveCredentials({ base_url: change.baseUrl, api_key: change.apiKey, api_keys: change.apiKeys });
    renderKeychain();
    return true;
  } catch (error) {
    problem("settings-message", "credentialsFailed", error);
    return false;
  }
}

function renderBudget() {
  const summary = byId("budget-summary");
  const budget = workspace.budget;
  summary.hidden = !budget;
  summary.replaceChildren();
  if (!budget) return;
  for (const [label, spent, reserved, limit] of [
    ["budgetDaily", budget.daily_spent_usd, budget.daily_reserved_usd, budget.daily_limit_usd],
    ["budgetMonthly", budget.monthly_spent_usd, budget.monthly_reserved_usd, budget.monthly_limit_usd],
  ]) {
    const row = element("div");
    row.append(element("dt", t(label)));
    row.append(element("dd", t("budgetUsage", {
      spent: usd(spent), reserved: usd(reserved),
      limit: limit == null ? t("budgetNoLimit") : usd(limit),
    })));
    summary.append(row);
  }
}

function approvalEntries() {
  const entries = [];
  for (const { id, token } of session?.workspaces ?? []) {
    for (const approval of workspaceStates.get(id)?.approvals ?? []) entries.push({ approval, workspaceId: id, token });
  }
  return entries;
}

function removeApproval(workspaceId, approvalId) {
  const state = workspaceStates.get(workspaceId);
  if (state) state.approvals = state.approvals.filter(item => item.id !== approvalId);
}

async function refreshApprovals(state = workspace, token = session?.token) {
  if (!token || state.approvalLoading) return;
  const signal = state.requests.signal;
  state.approvalLoading = true;
  try {
    const result = await jsonApi("approvals", { token, signal });
    if (signal.aborted) return;
    state.approvals = Array.isArray(result?.approvals) ? result.approvals : [];
    renderApproval();
  } catch {
    // Polling stays best effort so a transient failure keeps the last known approvals.
  } finally {
    state.approvalLoading = false;
  }
}

function refreshAllApprovals() {
  for (const entry of session?.workspaces ?? []) {
    const state = workspaceStates.get(entry.id);
    if (state && !backendDown(entry)) void refreshApprovals(state, entry.token);
  }
}

function noteApproval(details) {
  if (!details?.id || workspace.approvals.some(item => item.id === details.id)) return;
  workspace.approvals = [...workspace.approvals, details];
  renderApproval();
}

function resolveApproval(payload) {
  if (!payload?.id) return;
  for (const { id } of session?.workspaces ?? []) removeApproval(id, payload.id);
  renderApproval();
}

function renderApproval() {
  const modal = byId("approval");
  const entry = approvalEntries()[0];
  modal.hidden = !entry;
  if (!entry) {
    approvalShownId = null;
    renderMessage("approval-message");
    return;
  }
  const { approval } = entry;
  byId("approval-source").textContent = t(approval.source === "solve" ? "approvalSourceSolve" : "approvalSourceTerminal");
  byId("approval-reason").textContent = approval.reason ?? "";
  byId("approval-cwd").textContent = approval.cwd ?? "";
  byId("approval-command").textContent = approval.command ?? "";
  byId("approval-expires").textContent = approval.expires_at
    ? t("approvalExpires", { time: new Date(approval.expires_at).toLocaleString(getLang()) }) : "";
  for (const id of ["approval-deny", "approval-allow"]) byId(id).disabled = approvalBusy;
  if (approvalShownId !== approval.id) {
    approvalShownId = approval.id;
    byId("approval-deny").focus();
  }
  renderMessage("approval-message");
}

async function decideApproval(decision) {
  const entry = approvalEntries()[0];
  if (!entry || approvalBusy) return;
  const { approval, workspaceId, token } = entry;
  const signal = workspaceStates.get(workspaceId).requests.signal;
  approvalBusy = true;
  message("approval-message", "approvalSubmitting");
  renderApproval();
  try {
    await jsonApi("approvals/" + encodeURIComponent(approval.id) + "/decision", { data: { decision }, token, signal });
    removeApproval(workspaceId, approval.id);
    message("approval-message");
  } catch (error) {
    if (!signal.aborted) problem("approval-message", "approvalFailed", error);
  } finally {
    approvalBusy = false;
    renderApproval();
  }
}

function renderRollback() {
  const button = byId("rollback-job");
  const job = thread?.snapshot;
  const unavailable = job && !job.rollback_available ? (job.rollback_reason || t("rollbackUnavailable")) : "";
  const reason = byId("rollback-reason");
  button.hidden = !job;
  button.disabled = !job?.rollback_available || restrictedWorkspace() || rollbackBusy;
  button.title = unavailable;
  reason.textContent = unavailable;
  reason.hidden = !unavailable;
}

async function rollbackJob() {
  const job = thread?.snapshot;
  const state = workspace;
  const signal = state.requests.signal;
  const token = session?.token;
  if (!job || !token || rollbackBusy || !job.rollback_available || restrictedWorkspace()) return;
  rollbackBusy = true;
  message("rollback-message", "rollbackRunning");
  renderRollback();
  try {
    const snapshot = await jsonApi(jobRoute(job) + "/rollback", { data: {}, token, signal });
    if (signal.aborted) return;
    if (thread?.snapshot.job_id === job.job_id) updateSnapshot(thread, snapshot);
    message("rollback-message", "rollbackDone");
    void refreshJobs(state, token);
  } catch (error) {
    if (signal.aborted) return;
    if (error.status === 409) {
      message("rollback-message", "rollbackConflict", { error: true, detail: error.detail });
      if (thread?.snapshot.job_id === job.job_id) scheduleSnapshot(thread, 0);
    } else problem("rollback-message", "rollbackFailed", error);
  } finally {
    rollbackBusy = false;
    renderRollback();
  }
}

function onboardingKey() {
  return onboardingStorageKey + "." + (session?.activeWorkspaceId ?? "");
}

function onboardingMarker() {
  try {
    return localStorage.getItem(onboardingKey());
  } catch {
    return null;
  }
}

function markOnboarding(status) {
  try {
    localStorage.setItem(onboardingKey(), status);
  } catch {
    // The guide stays dismissed for this window when storage is blocked.
  }
}

function credentialsMissing() {
  const llm = settings?.llm;
  if (!llm) return false;
  return !llm.api_key_configured && !/^https?:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?(?:\/|$)/i.test(llm.base_url ?? "");
}

function maybeOpenOnboarding() {
  if (onboardingOpen || !settings || !session?.token) return;
  if (!credentialsMissing() || onboardingMarker()) return;
  openOnboarding();
}

function openOnboarding() {
  const llm = settings?.llm ?? {};
  onboardingOpen = true;
  onboardingStep = 1;
  onboardingBusy = false;
  onboardingDraft = { provider: null, base_url: llm.base_url ?? "", requires_api_key: true };
  byId("onboarding-model").value = llm.model ?? "";
  byId("onboarding-daily").value = getSetting("harness", "daily_max_cost_usd").value;
  byId("onboarding-monthly").value = getSetting("harness", "monthly_max_cost_usd").value;
  byId("onboarding-approval").checked = getSetting("harness", "require_command_approval").checked;
  byId("onboarding-key").value = "";
  message("onboarding-message");
  renderOnboardingProbe(null);
  renderOnboarding();
  byId("onboarding-skip").focus();
}

function closeOnboarding(status) {
  if (status) markOnboarding(status);
  onboardingOpen = false;
  renderOnboarding();
}

function renderOnboarding() {
  byId("onboarding").hidden = !onboardingOpen;
  for (const step of [1, 2, 3]) {
    byId("onboarding-panel-" + step).hidden = onboardingStep !== step;
    byId("onboarding-tab-" + step).dataset.current = String(onboardingStep === step);
  }
  byId("onboarding-back").hidden = onboardingStep === 1;
  byId("onboarding-next").textContent = t(onboardingStep === 3 ? "onboardingFinish" : "onboardingNext");
  byId("onboarding-next").disabled = onboardingBusy;
  byId("onboarding-key-note").textContent = onboardingDraft.requires_api_key === false
    ? t("providerNoKey") : t("onboardingKeyHint");
  const providers = document.createDocumentFragment();
  for (const preset of providerPresets()) {
    const button = element("button", preset.label ?? preset.id);
    button.type = "button";
    button.dataset.provider = preset.id;
    button.setAttribute("aria-pressed", String(onboardingDraft.provider === preset.id));
    button.addEventListener("click", () => selectOnboardingProvider(preset));
    providers.append(button);
  }
  byId("onboarding-providers").replaceChildren(providers);
  const models = document.createDocumentFragment();
  const preset = providerPresets().find(item => item.id === onboardingDraft.provider);
  for (const model of preset?.models ?? []) {
    const button = element("button", model.id);
    button.type = "button";
    button.dataset.model = model.id;
    button.addEventListener("click", () => {
      byId("onboarding-model").value = model.id;
      renderOnboarding();
    });
    models.append(button);
  }
  byId("onboarding-models").replaceChildren(models);
}

function selectOnboardingProvider(preset) {
  onboardingDraft = {
    provider: preset.id, base_url: preset.base_url ?? "", requires_api_key: preset.requires_api_key !== false,
  };
  const model = presetModel(preset, byId("onboarding-model").value.trim());
  if (model) byId("onboarding-model").value = model.id;
  renderOnboardingProbe(null);
  renderOnboarding();
}

function renderOnboardingProbe(result = onboardingProbe) {
  onboardingProbe = result ?? null;
  const output = byId("onboarding-probe");
  output.hidden = !onboardingProbe;
  output.replaceChildren();
  if (!onboardingProbe) return;
  const badge = element("span", t(onboardingProbe.ok ? "probeOk" : "probeFailed"), "badge");
  badge.dataset.tone = onboardingProbe.ok ? "good" : "bad";
  output.append(badge);
  if (onboardingProbe.status_code != null) output.append(element("span", t("probeHttp", { status: onboardingProbe.status_code })));
  if (onboardingProbe.latency_ms != null) output.append(element("span", t("probeLatency", { ms: onboardingProbe.latency_ms })));
  const notice = errorNoticeNodes(onboardingProbe.error_code);
  if (notice) {
    const row = element("div", null, "notice");
    row.replaceChildren(notice);
    output.append(row);
    return;
  }
  if (onboardingProbe.detail) {
    output.append(element("pre", onboardingProbe.detail === "Connection timed out" ? t("probeTimeout") : onboardingProbe.detail, "details"));
  }
}

function applyOnboardingDraft() {
  if (onboardingDraft.base_url) getSetting("llm", "base_url").value = onboardingDraft.base_url;
  const model = byId("onboarding-model").value.trim();
  if (model) getSetting("llm", "model").value = model;
  const rates = presetModel(providerPresets().find(item => item.id === onboardingDraft.provider), model);
  if (rates) for (const field of presetRateFields) getSetting("llm", field).value = rates[field] ?? "";
  for (const [id, key] of [["onboarding-daily", "daily_max_cost_usd"], ["onboarding-monthly", "monthly_max_cost_usd"]]) {
    getSetting("harness", key).value = byId(id).value;
  }
  getSetting("harness", "require_command_approval").checked = byId("onboarding-approval").checked;
  const key = byId("onboarding-key").value.trim();
  if (key) byId("api-key").value = key;
  clearProbe();
}

async function testOnboardingConnection() {
  if (onboardingBusy) return;
  const signal = workspace.requests.signal;
  const data = {
    base_url: getSetting("llm", "base_url").value.trim(),
    model: byId("onboarding-model").value.trim() || getSetting("llm", "model").value.trim(),
  };
  const key = byId("onboarding-key").value.trim();
  if (key) data.api_key = key;
  onboardingBusy = true;
  message("onboarding-message");
  renderOnboarding();
  try {
    const result = await jsonApi("settings/test", { data, signal });
    if (!signal.aborted) renderOnboardingProbe(result);
  } catch (error) {
    if (!signal.aborted) problem("onboarding-message", "probeFailed", error);
  } finally {
    onboardingBusy = false;
    renderOnboarding();
  }
}

async function advanceOnboarding() {
  if (onboardingBusy) return;
  if (onboardingStep === 3) {
    closeOnboarding("done");
    return;
  }
  applyOnboardingDraft();
  if (onboardingStep === 1) {
    onboardingStep = 2;
    renderOnboarding();
    return;
  }
  onboardingBusy = true;
  renderOnboarding();
  try {
    if (await saveSettings()) onboardingStep = 3;
  } finally {
    onboardingBusy = false;
    renderOnboarding();
  }
}

function bindStage2B() {
  byId("reopen-onboarding").addEventListener("click", openOnboarding);
  byId("onboarding-skip").addEventListener("click", () => closeOnboarding("skipped"));
  byId("onboarding-back").addEventListener("click", () => {
    if (onboardingStep > 1 && !onboardingBusy) {
      onboardingStep -= 1;
      renderOnboarding();
    }
  });
  byId("onboarding-next").addEventListener("click", () => { void advanceOnboarding(); });
  byId("onboarding-test").addEventListener("click", () => { void testOnboardingConnection(); });
  byId("onboarding-switch").addEventListener("click", async () => {
    closeOnboarding("done");
    await changeWorkspace();
  });
  byId("approval-deny").addEventListener("click", () => { void decideApproval("deny"); });
  byId("approval-allow").addEventListener("click", () => { void decideApproval("allow_once"); });
  byId("rollback-job").addEventListener("click", () => { void rollbackJob(); });
  getSetting("llm", "base_url").addEventListener("change", () => { void refreshCredentialsStatus(); });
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
  if (!base) {
    if (dashboardOrigin) frame.removeAttribute("src");
    dashboardOrigin = undefined;
    return;
  }
  const url = new URL("/dashboard", base);
  if (force || url.origin !== dashboardOrigin) {
    url.search = new URLSearchParams({ lang: getLang(), theme: getTheme() });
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

function syncDashboardTheme() {
  const frame = byId("dashboard-frame");
  if (dashboardOrigin && frame.src) {
    frame.contentWindow?.postMessage({ type: "harness:set-theme", theme: getTheme() }, dashboardOrigin);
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
  byId("discover").disabled = !ready || discoveryBusy || restrictedWorkspace();
  byId("refresh-pool").disabled = !ready || poolBusy;
  byId("preview-gc").disabled = !ready || gcBusy;
  byId("execute-gc").disabled = !ready || gcBusy || restrictedWorkspace();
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
  if (!session?.token || discoveryBusy || restrictedWorkspace()) return;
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
  const dryRun = event.submitter?.value !== "execute";
  if (!dryRun && restrictedWorkspace()) return;
  if (!dryRun && !window.confirm(t("gcExecuteConfirm"))) return;
  const signal = workspaceRequests.signal;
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
  if (activePanel !== "solve" && previous === "solve") syncBrowserViewport();
  for (const item of tabs) {
    const selected = item === tab;
    item.setAttribute("aria-selected", String(selected));
    item.tabIndex = selected ? 0 : -1;
    byId(item.dataset.panel).hidden = !selected;
  }
  if (activePanel === "solve" && previous !== "solve") syncBrowserViewport();
  if (focus) tab.focus();
  if (activePanel === "dashboard") openDashboard();
  if (activePanel === "mcp" && previous !== "mcp" && !byId("client-config").textContent) void generateConfig();
  if (activePanel === "pool" && !loadedPool) void refreshPool();
  if (activePanel === "settings" && !settings) void loadSettings();
}

function renderWorkspace() {
  const entries = (session?.workspaces ?? []).map(entry => ({
    ...entry, count: workspaceStates.get(entry.id).jobs.filter(active).length,
  }));
  byId("shortcut").textContent = t(session?.platform === "darwin" ? "shortcutMac" : "shortcutOther");
  renderWelcomeContext();
  const key = JSON.stringify([getLang(), session?.activeWorkspaceId, entries.map(({ id, trustWorkspace, count, status }) =>
    [id, trustWorkspace, count, status])]);
  if (workspaceListKey === key) return;
  workspaceListKey = key;
  const list = byId("workspace-list");
  const focused = list.contains(document.activeElement) ? document.activeElement.dataset : null;
  const rows = [];
  let restoreFocus;
  for (const { id, workspaceDir, trustWorkspace, count, status } of entries) {
    const name = workspaceDir.split(/[\\/]/).filter(Boolean).at(-1) ?? workspaceDir;
    const row = element("li");
    const select = element("button", null, "workspace-select");
    select.type = "button";
    select.dataset.workspace = id;
    select.title = workspaceDir + " · " + t(trustWorkspace ? "workspaceTrusted" : "workspaceRestricted");
    select.setAttribute("aria-current", String(id === session.activeWorkspaceId));
    select.addEventListener("click", () => workspaceAction(() => desktop.selectWorkspace(id)));
    const dot = element("span", null, "dot");
    dot.dataset.tone = status === "crashed" ? "bad" : count || status === "recovering" ? "warm" : "good";
    dot.setAttribute("aria-hidden", "true");
    select.append(dot, element("span", name, "workspace-name"));
    if (count) {
      const badge = element("span", String(count), "badge workspace-count");
      badge.setAttribute("aria-label", t("workspaceRunningCount", { count }));
      select.append(badge);
    }
    if (status === "recovering" || status === "crashed") {
      const badge = element("span", t(status === "crashed" ? "workspaceCrashed" : "workspaceRecovering"), "badge workspace-status");
      badge.dataset.tone = status === "crashed" ? "bad" : "warm";
      select.append(badge);
    }
    const close = element("button", "×", "workspace-close");
    close.type = "button";
    close.dataset.closeWorkspace = id;
    close.title = t("closeWorkspace", { name });
    close.setAttribute("aria-label", close.title);
    close.addEventListener("click", () => {
      const state = workspaceStates.get(id);
      if (!state) return;
      if ((state.jobs.some(active) || state.submitting) && !window.confirm(t("closeWorkspaceRunningConfirm"))) return;
      return workspaceAction(() => desktop.closeWorkspace(id));
    });
    row.append(select, close);
    rows.push(row);
    if (focused?.workspace === id) restoreFocus = select;
    if (focused?.closeWorkspace === id) restoreFocus = close;
  }
  list.replaceChildren(...rows);
  restoreFocus?.focus();
}

async function refreshWorkspace() {
  document.body.dataset.platform = session.platform ?? "";
  renderWorkspace();
  renderWorkbenchCapabilities();
  editViewControls();
  updateControls();
  openDashboard();
  if (!session.token || activeBackendStatus()) {
    updateGateway();
    return;
  }
  const signal = workspaceRequests.signal;
  const state = workspace;
  const token = session.token;
  const gitRequest = ++state.gitRequest;
  const firstVisit = !state.visited;
  state.visited = true;
  if (firstVisit && !state.jobs.length) {
    state.historyState = "historyLoading";
    renderHistory();
  }
  const status = jsonApi("status").then(result => {
    if (signal.aborted) return;
    byId("hub-config").value = result.default_mcp_config ?? "";
    applyGit(state, gitRequest, result.git);
    state.budget = result.budget ?? null;
    state.history = result.history ?? null;
    if (state === workspace) {
      renderBudget();
      renderHistoryNotice();
    }
  }).catch(() => {});
  await Promise.all([loadSettings(), refreshJobs(state, token), status]);
  if (signal.aborted) return;
  const latestActive = state.jobs.find(active);
  if (firstVisit && latestActive && !thread) selectThread(latestActive, { preservePanel: true });
  if (activePanel === "mcp") void generateConfig();
  if (activePanel === "pool") void refreshPool();
}

function saveWorkspaceView() {
  const composer = Object.fromEntries(composerFields.map(id => {
    const input = byId(id);
    return [id, input.type === "checkbox" ? input.checked : input.value];
  }));
  workspace.view = {
    composer, model: byId("run-model").value, extrasOpen: byId("run-extras").open,
    thread, eventNodes: [...byId("events").children], eventScroll: recentLog().scrollTop,
    sideTab, sideSelection, fileDirectory, fileEntries, currentFile, editingFile,
    search: byId("file-search").value, editor: byId("file-editor").value,
    terminalNodes: [...byId("terminal-output").children], terminalInput: byId("terminal-input").value,
    terminalScroll: byId("terminal-output").scrollTop,
    browserState, browserError, browserAddressDirty, browserUrl: byId("browser-url").value,
  };
}

function resetWorkspaceView() {
  workspaceRequests.abort();
  workspaceRequests = new AbortController();
  sentBrowserBounds = "";
  sideSelection = "diff";
  diffFileFilter = null;
  closeComposerMenu();
  resetSidePanel();
  discardThread();
  settings = null;
  ++settingsGeneration;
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
  for (const id of ["discover-message", "config-message", "pool-status", "gc-message", "settings-message",
    "approval-message", "rollback-message", "onboarding-message", "history-degraded",
    "clear-history-message"]) message(id);
  onboardingOpen = false;
  selectedProvider = null;
  credentialsStatus = null;
  renderOnboarding();
  renderApproval();
  renderBudget();
  clearProbe();
  editSettingsControls();
  renderDiscovery();
  renderPool();
  renderGc();
  newThread({ preservePanel: true });
  byId("run-extras").open = false;
  workspace.historyArmed = false;
  renderHistoryClear();
}

function restoreWorkspaceView() {
  const view = workspace.view;
  if (!view) return;
  for (const [id, value] of Object.entries(view.composer)) {
    const input = byId(id);
    if (input.type === "checkbox") input.checked = value;
    else input.value = value;
  }
  syncComposer(true, undefined, view.model);
  byId("run-extras").open = view.extrasOpen;
  if (workspace.pendingSelection) {
    selectThread(workspace.pendingSelection, { preservePanel: true });
    workspace.pendingSelection = null;
  } else if (view.thread) {
    thread = { ...view.thread, abort: new AbortController(), snapshotTimer: null, snapshotLoading: false };
    byId("events").replaceChildren(...view.eventNodes);
    view.thread.retry?.remove();
    byId("welcome").hidden = true;
    byId("thread").hidden = false;
    recentLog().scrollTop = view.eventScroll;
    setPatch(thread.snapshot.patch);
    renderThreadHeader();
    renderHistory();
    renderStepsBar();
    scheduleSnapshot(thread, 0);
    if (!thread.done) void followThread(thread);
  }
  ({ fileDirectory, fileEntries, currentFile, editingFile, browserState, browserError, browserAddressDirty } = view);
  byId("file-search").value = view.search;
  byId("file-editor").value = view.editor;
  renderFileBreadcrumbs();
  renderFiles();
  renderFileViewer();
  byId("terminal-output").replaceChildren(...view.terminalNodes);
  byId("terminal-output").scrollTop = view.terminalScroll;
  byId("terminal-input").value = view.terminalInput;
  renderTerminalMessage(workspace.terminal);
  byId("browser-url").value = view.browserUrl;
  renderBrowserState();
  sideSelection = view.sideSelection;
  showSidePanel(view.sideTab);
  translateWorkspaceOutput();
}

function applySession(next) {
  for (const { id } of next.workspaces) {
    if (!workspaceStates.has(id)) workspaceStates.set(id, createWorkspaceState());
  }
  const changed = !session || session.token !== next.token;
  if (changed && session?.activeWorkspaceId) saveWorkspaceView();
  session = next;
  const ids = new Set(next.workspaces.map(({ id }) => id));
  for (const [id, state] of workspaceStates) {
    if (ids.has(id)) continue;
    state.requests.abort();
    workspaceStates.delete(id);
  }
  clearStaleApprovals(next);
  if (changed) {
    workspace = workspaceStates.get(next.activeWorkspaceId) ?? createWorkspaceState();
    resetWorkspaceView();
    restoreWorkspaceView();
    void browserCommand("get-state");
    void refreshWorkspace();
  } else renderWorkspace();
  renderGitState();
  renderRecoveryBanner();
  renderRestrictedBanner();
  renderRestrictedSettings();
  renderTerminalWindowsNotice();
  editViewControls();
  renderVersion();
  refreshAllJobs(changed ? workspace : undefined);
}

async function workspaceAction(action) {
  message("workspace-message");
  try {
    applySession(await action());
  } catch (error) {
    message("workspace-message", "workspaceFailed", { error: true, detail: error.message });
    applySession(await desktop.getSession());
  }
}

async function reconnectWorkspace() {
  message("workspace-message");
  if (activeBackendStatus() === "crashed") {
    await restartBackend();
    return;
  }
  try {
    applySession(await desktop.getSession());
  } catch (error) {
    message("workspace-message", "workspaceFailed", { error: true, detail: error.message });
  }
}

async function changeWorkspace() {
  try {
    const directory = await desktop.pickDirectory();
    if (directory) await workspaceAction(() => desktop.setWorkspace(directory));
  } catch (error) {
    message("workspace-message", "workspaceFailed", { error: true, detail: error.message });
  }
}

async function startSolve(event) {
  event.preventDefault();
  const state = workspace;
  const token = session?.token;
  const signal = state.requests.signal;
  if (state.submitting || active(thread?.snapshot) || !token || restrictedWorkspace()) return;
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

  state.submitting = true;
  updateControls();
  message("solve-message", "starting");
  try {
    const job = await jsonApi("solve/start", { data, token, signal });
    if (signal.aborted) return;
    ++state.jobsRequest;
    state.jobs = [job, ...state.jobs.filter(item => item.job_id !== job.job_id)];
    renderWorkspace();
    void refreshJobs(state, token);
    if (workspace !== state) {
      state.pendingSelection = job;
      return;
    }
    if (byId("task").value.trim() === task) {
      byId("solve-form").reset();
      byId("run-extras").open = false;
      syncComposer(false);
    }
    selectThread(job);
  } catch (error) {
    if (signal.aborted) return;
    if (workspace === state) problem("solve-message", "startFailed", error);
    void refreshJobs(state, token);
  } finally {
    state.submitting = false;
    if (workspace === state) updateControls();
  }
}

async function stopSolve() {
  const state = workspace;
  const token = session?.token;
  const signal = state.requests.signal;
  const job = thread?.snapshot;
  if (job?.status !== "running" || state.pendingCancels.has(job.job_id)) return;
  state.pendingCancels.add(job.job_id);
  updateControls();
  try {
    const snapshot = await jsonApi(jobRoute(job) + "/cancel", { data: {}, token, signal });
    if (signal.aborted) return;
    if (workspace === state && thread?.snapshot.job_id === job.job_id && !thread.done) {
      updateSnapshot(thread, snapshot);
      if (thread.snapshot.status === "cancelling") message("solve-message", "stoppedRequest");
    }
    void refreshJobs(state, token);
  } catch (error) {
    if (workspace === state && thread?.snapshot.job_id === job.job_id) problem("solve-message", "cancelFailed", error);
  } finally {
    state.pendingCancels.delete(job.job_id);
    if (workspace === state) updateControls();
  }
}

const sideTabs = ["diff", "files", "terminal", "browser"];
const sideWidthKey = "harness.desktop.side-width";
let sideWidth = 480;
let fileDirectory = "";
let fileEntries = [];
let fileListRequest = 0;
let fileReadRequest = 0;
let fileSearchTimer;
let fileAction;
let currentFile;
let editingFile = false;
let fileBusy = false;
let browserState = {};
let browserError;
let sentBrowserBounds = "";
let browserAddressDirty = false;

function renderWorkbenchCapabilities() {
  setFileBusy(fileBusy);
  renderTerminalControls();
  renderTerminalWindowsNotice();
  renderRestrictedNotices();
  renderRestrictedBanner();
  renderRestrictedSettings();
  renderRollback();
}

function showSidePanel(tab) {
  const panel = byId("side-panel");
  const previous = sideTab;
  const returnFocus = !tab && panel.contains(document.activeElement);
  sideTab = tab;
  if (tab) sideSelection = tab;
  if (tab !== "browser") syncBrowserViewport();
  panel.hidden = !tab;
  for (const name of sideTabs) {
    const selected = name === sideSelection;
    const button = byId("side-tab-" + name);
    button.setAttribute("aria-selected", String(selected));
    button.tabIndex = selected ? 0 : -1;
    byId("toggle-" + name).setAttribute("aria-expanded", String(name === tab));
    byId("side-" + name).hidden = !selected;
  }
  if (returnFocus && previous) byId("toggle-" + previous).focus();
  if (tab === "diff" && active(thread?.snapshot)) scheduleSnapshot(thread, 0);
  if (tab === "files") void refreshFiles();
  if (tab === "terminal") void refreshTerminalStatus();
  if (tab === "browser") syncBrowserViewport();
}

function resizeSidePanel(width, persist = false) {
  sideWidth = Math.round(Math.min(780, Math.max(360, width)));
  byId("side-panel").style.setProperty("--side-width", sideWidth + "px");
  byId("side-resizer").setAttribute("aria-valuenow", String(sideWidth));
  if (persist) {
    try {
      localStorage.setItem(sideWidthKey, String(sideWidth));
    } catch {
      // The panel keeps its width for this window.
    }
  }
}

function fileRoute(action, path, query) {
  const params = new URLSearchParams({ path });
  if (query) params.set("query", query);
  return "files/" + action + "?" + params;
}

function renderFileBreadcrumbs() {
  const crumbs = byId("file-breadcrumbs");
  const nodes = document.createDocumentFragment();
  let path = "";
  for (const segment of ["", ...fileDirectory.split("/").filter(Boolean)]) {
    if (segment) {
      const separator = element("span", "/");
      separator.setAttribute("aria-hidden", "true");
      nodes.append(separator);
      path = [path, segment].filter(Boolean).join("/");
    }
    const target = path;
    const button = segment ? element("button", segment) : translated("button", "workspace");
    button.type = "button";
    if (target === fileDirectory) button.setAttribute("aria-current", "location");
    button.addEventListener("click", () => openDirectory(target));
    nodes.append(button);
  }
  crumbs.replaceChildren(nodes);
}

function fileIcon(directory) {
  const namespace = "http://www.w3.org/2000/svg";
  const icon = document.createElementNS(namespace, "svg");
  icon.setAttribute("viewBox", "0 0 24 24");
  icon.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(namespace, "path");
  path.setAttribute("d", directory ? "M3 7V5h7l2 2h9v12H3Z" : "M6 3h8l4 4v14H6Zm8 0v5h5");
  icon.append(path);
  return icon;
}

function formatFileSize(size) {
  if (size < 1024) return size + " B";
  if (size < 1024 * 1024) return (size / 1024).toFixed(1) + " KiB";
  return (size / (1024 * 1024)).toFixed(1) + " MiB";
}

function renderFiles() {
  const list = byId("file-list");
  const nodes = document.createDocumentFragment();
  const searching = Boolean(byId("file-search").value.trim());
  for (const entry of fileEntries) {
    const directory = entry.kind === "dir";
    const row = element("li", null, "file-row");
    row.dataset.selected = String(currentFile?.path === entry.path);
    const open = element("button", null, "file-open");
    open.type = "button";
    open.title = entry.path;
    open.append(fileIcon(directory), element("span", searching ? entry.path : entry.name, "file-name"));
    open.addEventListener("click", () => {
      if (!fileBusy) return directory ? openDirectory(entry.path) : openFile(entry.path);
    });
    row.append(open);
    if (!directory) row.append(element("span", formatFileSize(entry.size), "file-size"));
    for (const [key, action] of [["renameFile", "rename"], ["deleteFile", "delete"]]) {
      const button = translated("button", key, action === "delete" ? "remove" : undefined);
      button.type = "button";
      button.disabled = restrictedWorkspace();
      button.addEventListener("click", () => startFileAction(action, entry));
      row.append(button);
    }
    nodes.append(row);
  }
  if (!fileEntries.length) nodes.append(translated("li", "noFiles", "side-empty"));
  list.replaceChildren(nodes);
}

async function refreshFiles({ clearMessage = true } = {}) {
  clearTimeout(fileSearchTimer);
  const request = ++fileListRequest;
  const query = byId("file-search").value.trim();
  renderFileBreadcrumbs();
  if (clearMessage) message("file-message");
  if (!session?.token) {
    message("file-message", "workspaceNeeded");
    return;
  }
  try {
    const result = await jsonApi(fileRoute("list", fileDirectory, query));
    if (request !== fileListRequest) return;
    fileDirectory = result.path;
    fileEntries = result.entries.filter(({ name, path }) =>
      !dotenvName(name) && !path.split("/").some(dotenvName)).sort(
      (a, b) => Number(b.kind === "dir") - Number(a.kind === "dir") ||
        a.name.localeCompare(b.name, getLang(), { numeric: true }),
    );
    renderFileBreadcrumbs();
    renderFiles();
  } catch (error) {
    if (request === fileListRequest) problem("file-message", "fileListFailed", error);
  }
}

function openDirectory(path) {
  if (fileBusy) return;
  fileDirectory = path;
  fileEntries = [];
  renderFiles();
  byId("file-search").value = "";
  closeFileAction();
  return refreshFiles();
}

function renderFileAction() {
  if (!fileAction) return;
  const { action, entry } = fileAction;
  const key = {
    write: "fileName", mkdir: "folderName", rename: "renameFileLabel",
    delete: entry?.kind === "dir" ? "deleteFolderLabel" : "deleteFileLabel",
  }[action];
  byId("file-action-label").textContent = t(key, { name: entry?.name });
}

function startFileAction(action, entry) {
  if (fileBusy || restrictedWorkspace()) return;
  fileAction = { action, entry };
  const field = byId("file-action-name");
  byId("file-action").hidden = false;
  field.hidden = action === "delete";
  field.required = action !== "delete";
  field.value = action === "rename" ? entry.name : "";
  renderFileAction();
  message("file-message");
  if (field.hidden) byId("file-action-cancel").focus();
  else {
    field.focus();
    field.select();
  }
}

function closeFileAction() {
  fileAction = undefined;
  byId("file-action").hidden = true;
}

function dotenvName(name) {
  return name.toLowerCase().startsWith(".env");
}

function validFilename(name) {
  return name.trim() && !/[\/\\\x00-\x1f]/.test(name) &&
    !/^(?:\.{1,2}|\.git)$/i.test(name) && !dotenvName(name);
}

async function submitFileAction(event) {
  event.preventDefault();
  if (!fileAction || fileBusy || restrictedWorkspace()) return;
  const { action, entry } = fileAction;
  const name = byId("file-action-name").value;
  if (action !== "delete" && !validFilename(name)) {
    message("file-message", "fileNameInvalid", { error: true });
    return;
  }
  const parent = entry ? entry.path.split("/").slice(0, -1).join("/") : fileDirectory;
  const path = [parent, name].filter(Boolean).join("/");
  if (action === "rename" && path === entry.path) {
    closeFileAction();
    return;
  }
  const signal = workspaceRequests.signal;
  ++fileReadRequest;
  setFileBusy(true);
  try {
    if (action === "write" || action === "mkdir") {
      const { entries } = await jsonApi(fileRoute("list", parent));
      if (signal.aborted) return;
      if (entries.some(item => item.name === name)) {
        message("file-message", "fileExists", { error: true });
        return;
      }
    }
    let result;
    if (action === "write") {
      // The write API replaces existing files. Publish a new file via exclusive rename.
      const temporary = [parent, ".harness-workbench-" + crypto.randomUUID()].filter(Boolean).join("/");
      await jsonApi("files/write", { data: { path: temporary, content: "" } });
      if (signal.aborted) return;
      try {
        result = await jsonApi("files/rename", { data: { path: temporary, new_path: path } });
      } catch (error) {
        if (!signal.aborted) await jsonApi("files/delete", { data: { path: temporary } }).catch(() => {});
        throw error;
      }
    } else {
      const data = action === "rename" ? { path: entry.path, new_path: path }
        : { path: action === "delete" ? entry.path : path };
      result = await jsonApi("files/" + action, { data });
    }
    if (signal.aborted) return;
    closeFileAction();
    if (entry && currentFile && (currentFile.path === entry.path || currentFile.path.startsWith(entry.path + "/"))) {
      if (action === "rename") {
        currentFile.path = result.path + currentFile.path.slice(entry.path.length);
        renderFileViewer();
      } else {
        currentFile = undefined;
        editingFile = false;
        renderFileViewer();
      }
    }
    await refreshFiles();
    if (!signal.aborted && action === "write" && !editingFile) await openFile(result.path);
  } catch (error) {
    if (!signal.aborted) problem("file-message", "fileActionFailed", error);
  } finally {
    if (!signal.aborted) setFileBusy(false);
  }
}

function setFileBusy(busy) {
  fileBusy = busy;
  for (const id of ["file-new", "folder-new", "file-action-name", "file-action-submit", "file-action-cancel", "file-edit", "file-save", "file-editor"]) {
    byId(id).disabled = busy || restrictedWorkspace();
  }
  updateControls();
}

function unavailableFile(file) {
  if (file?.is_binary) return "fileBinary";
  if (file?.truncated) return "fileTruncated";
  if (file?.content?.includes("[redacted]")) return "fileRedacted";
  return null;
}

function markdownFile(file) {
  return /\.(?:md|markdown)$/i.test(file?.path ?? "");
}

function renderFileViewer() {
  const file = currentFile;
  const notice = unavailableFile(file);
  byId("file-empty").hidden = Boolean(file);
  byId("file-view-toolbar").hidden = !file;
  byId("file-current").textContent = file?.path ?? "";
  byId("file-current").title = file?.path ?? "";
  byId("file-edit").hidden = !file || Boolean(notice);
  byId("file-edit").dataset.i18n = editingFile ? "cancelAction" : "editFile";
  byId("file-edit").textContent = t(byId("file-edit").dataset.i18n);
  byId("file-save").hidden = !editingFile;
  byId("file-editor").hidden = !editingFile;
  const view = byId("file-code");
  view.hidden = !file || file.is_binary || editingFile;
  view.replaceChildren();
  if (!view.hidden) {
    if (markdownFile(file)) {
      view.append(createMarkdownBlock(file.content));
    } else {
      const lines = file.content.split("\n");
      const numbers = element("pre", lines.map((_, index) => index + 1).join("\n"), "line-number");
      numbers.setAttribute("aria-hidden", "true");
      view.append(numbers, element("pre", file.content + "\n", "code-text"));
    }
  }
  message("file-notice", notice);
}

async function openFile(path) {
  if (editingFile && currentFile?.path === path) return;
  if (editingFile) {
    message("file-message", "fileFinishEdit", { error: true });
    return;
  }
  const request = ++fileReadRequest;
  message("file-message");
  try {
    const file = await jsonApi(fileRoute("read", path));
    if (request !== fileReadRequest) return;
    currentFile = file;
    renderFileViewer();
    renderFiles();
  } catch (error) {
    if (request !== fileReadRequest) return;
    currentFile = undefined;
    renderFileViewer();
    renderFiles();
    if (error.detail === "File exceeds 512 KiB") message("file-message", "fileTooLarge", { error: true });
    else problem("file-message", "fileReadFailed", error);
  }
}

function toggleFileEditor() {
  if (!currentFile || unavailableFile(currentFile) || fileBusy || restrictedWorkspace()) return;
  editingFile = !editingFile;
  ++fileReadRequest;
  const editor = byId("file-editor");
  if (editingFile) editor.value = currentFile.content;
  renderFileViewer();
  if (editingFile) editor.focus();
  else editor.value = "";
}

async function saveFile() {
  if (!editingFile || fileBusy || !currentFile || restrictedWorkspace()) return;
  const file = currentFile;
  const signal = workspaceRequests.signal;
  let content = byId("file-editor").value;
  if (file.content.replace(/\r\n?/g, "\n") === content) content = file.content;
  else if (file.content.includes("\r\n") && !/[^\r]\n|^\n/.test(file.content)) content = content.replace(/\n/g, "\r\n");
  setFileBusy(true);
  try {
    const latest = await jsonApi(fileRoute("read", file.path));
    if (signal.aborted) return;
    if (latest.content !== file.content || latest.mtime !== file.mtime || unavailableFile(latest)) {
      message("file-message", "fileChanged", { error: true });
      return;
    }
    const saved = await jsonApi("files/write", { data: { path: file.path, content } });
    if (signal.aborted) return;
    currentFile = { ...file, ...saved, content };
    editingFile = false;
    byId("file-editor").value = "";
    renderFileViewer();
    message("file-message", "fileSaved");
    await refreshFiles({ clearMessage: false });
  } catch (error) {
    if (!signal.aborted) problem("file-message", "fileActionFailed", error);
  } finally {
    if (!signal.aborted) {
      setFileBusy(false);
      if (!editingFile && sideTab === "files" && activePanel === "solve") byId("file-edit").focus();
    }
  }
}

function renderTerminalControls() {
  const { terminal } = workspace;
  const unsupported = session?.platform === "win32";
  const running = terminal.status.running || Boolean(terminal.run);
  byId("terminal-cwd").textContent = terminal.status.cwd || ".";
  byId("terminal-run").hidden = running;
  byId("terminal-stop").hidden = !running;
  byId("terminal-stop").disabled = unsupported || terminal.stopping;
  byId("terminal-clear").disabled = unsupported;
  const executionDisabled = unsupported || restrictedWorkspace();
  for (const id of ["terminal-input", "terminal-run"]) byId(id).disabled = executionDisabled;
  const gitDisabled = gitBlocked();
  for (const button of document.querySelectorAll("[data-terminal-command]")) {
    button.disabled = executionDisabled || running
      || (gitDisabled && button.dataset.terminalCommand.startsWith("git"));
  }
}

async function refreshTerminalStatus({ quiet = false } = {}) {
  if (session?.platform === "win32") return;
  if (!session?.token) {
    message("terminal-message", "workspaceNeeded");
    return;
  }
  const { terminal, requests } = workspace;
  const signal = requests.signal;
  const token = session?.token;
  const run = terminal.run;
  try {
    const status = await jsonApi("terminal/status", { token, signal });
    if (signal.aborted || run !== terminal.run) return;
    terminal.status = status;
    if (terminal === workspace.terminal) renderTerminalControls();
  } catch (error) {
    if (!signal.aborted && !quiet && terminal === workspace.terminal) problem("terminal-message", "terminalStatusFailed", error);
  }
}

function clearTerminal() {
  byId("terminal-output").replaceChildren(translated("p", "terminalEmpty", "side-empty"));
}

function scrollTerminal() {
  const log = byId("terminal-output");
  log.scrollTop = log.scrollHeight;
}

async function runTerminal(command) {
  command = command.trim();
  const { terminal, requests } = workspace;
  const signal = requests.signal;
  const token = session?.token;
  if (!command || terminal.run || terminal.status.running || !token || session.platform === "win32" || restrictedWorkspace()) return;
  const input = byId("terminal-input");
  input.value = "";
  if (terminal.history.at(-1) !== command) {
    terminal.history.push(command);
    if (terminal.history.length > 100) terminal.history.shift();
  }
  terminal.index = terminal.history.length;
  terminal.draft = "";
  terminal.error = null;
  renderTerminalMessage(terminal);

  const log = byId("terminal-output");
  if (log.firstElementChild?.className === "side-empty") log.replaceChildren();
  const entry = element("article", null, "terminal-entry");
  const header = element("header");
  const commandNode = element("code", "$ " + command);
  const badge = translated("span", "terminalRunning", "badge");
  badge.dataset.tone = "warm";
  header.append(commandNode, badge);
  entry.append(header);
  log.append(entry);
  terminal.run = entry;
  renderTerminalControls();
  scrollTerminal();
  try {
    const result = await jsonApi("terminal/exec", { data: { command }, token, signal });
    if (signal.aborted) return;
    terminal.status = { cwd: result.cwd, running: false };
    commandNode.textContent = "$ " + result.command;
    delete badge.dataset.i18n;
    badge.dataset.exitCode = result.exit_code;
    badge.textContent = t("exitCode", { code: result.exit_code });
    badge.dataset.tone = result.exit_code === 0 ? "good" : "bad";
    header.append(element("span", result.duration_ms + " ms", "muted"));
    for (const [flag, key] of [["truncated", "terminalTruncated"], ["timed_out", "terminalTimedOut"], ["cancelled", "cancelled"]]) {
      if (result[flag]) header.append(translated("span", key, "badge"));
    }
    if (result.output) entry.append(element("pre", result.output));
  } catch (error) {
    if (signal.aborted) return;
    badge.dataset.i18n = "error";
    badge.dataset.tone = "bad";
    badge.textContent = t("error");
    terminal.error = error;
    if (terminal === workspace.terminal) renderTerminalMessage(terminal);
  } finally {
    if (!signal.aborted) {
      terminal.run = undefined;
      if (terminal === workspace.terminal) {
        renderTerminalControls();
        scrollTerminal();
        void refreshTerminalStatus({ quiet: true });
      }
    }
  }
}

async function stopTerminal() {
  const { terminal, requests } = workspace;
  if (session?.platform === "win32" || terminal.stopping || (!terminal.run && !terminal.status.running)) return;
  const signal = requests.signal;
  const token = session?.token;
  const run = terminal.run;
  terminal.stopping = true;
  renderTerminalControls();
  try {
    // A stop immediately after Run can reach the server before it has registered the command.
    for (let attempt = 0; attempt < 5; attempt++) {
      const result = await jsonApi("terminal/cancel", { data: {}, token, signal });
      if (signal.aborted || result.cancelled || !run || run !== terminal.run) break;
      await new Promise(resolve => setTimeout(resolve, 50));
      if (signal.aborted || run !== terminal.run) break;
    }
    if (!signal.aborted && terminal === workspace.terminal) await refreshTerminalStatus({ quiet: true });
  } catch (error) {
    if (!signal.aborted && terminal === workspace.terminal) problem("terminal-message", "terminalStopFailed", error);
  } finally {
    if (!signal.aborted) {
      terminal.stopping = false;
      if (terminal === workspace.terminal) renderTerminalControls();
    }
  }
}

function renderTerminalMessage(terminal) {
  if (terminal.error) problem("terminal-message", "terminalRunFailed", terminal.error);
  else message("terminal-message");
}

function browseTerminalHistory(event) {
  const { terminal } = workspace;
  if (event.isComposing || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
  if (!terminal.history.length) return;
  event.preventDefault();
  const input = byId("terminal-input");
  if (terminal.index === terminal.history.length) terminal.draft = input.value;
  terminal.index = Math.min(terminal.history.length, Math.max(0,
    terminal.index + (event.key === "ArrowUp" ? -1 : 1)));
  input.value = terminal.history[terminal.index] ?? terminal.draft;
  input.setSelectionRange(input.value.length, input.value.length);
}

function normalizeBrowserUrl(value) {
  value = value.trim();
  if (!value || value.includes("\\")) return null;
  const loopback = /^(?:localhost|127(?:\.\d{1,3}){3}|\[::1\])(?=[:/?#]|$)/i.test(value);
  const hostWithPort = /^(?:localhost|[\w-]+(?:\.[\w-]+)+|\[[\da-f:]+\]):\d+(?=[/?#]|$)/i.test(value);
  const hasScheme = /^[a-z][a-z0-9+.-]*:/i.test(value) && !hostWithPort;
  try {
    const url = new URL(hasScheme ? value : (loopback ? "http://" : "https://") + value);
    return ["http:", "https:"].includes(url.protocol) ? url.href : null;
  } catch {
    return null;
  }
}

function renderBrowserState() {
  const { url, title, loading, canGoBack, canGoForward, error } = browserState;
  const problem = browserError ?? error;
  const status = byId("browser-status");
  status.textContent = problem ? t(problem) : loading ? t("browserLoading") : title || url || "";
  status.title = status.textContent;
  status.classList.toggle("error", Boolean(problem));
  byId("browser-back").disabled = !canGoBack;
  byId("browser-forward").disabled = !canGoForward;
  byId("browser-reload").disabled = !url;
  byId("browser-reload").hidden = Boolean(loading);
  byId("browser-stop").hidden = !loading;
  if (!browserAddressDirty) byId("browser-url").value = url ?? "";
}

async function browserCommand(action, fields) {
  if (!desktop?.browser || !session?.token) return;
  const workspaceId = session.activeWorkspaceId;
  try {
    const state = await desktop.browser({ action, workspaceId, ...fields });
    if (action === "get-state" && workspaceId === session.activeWorkspaceId && state?.workspaceId === workspaceId) {
      browserState = state;
      renderBrowserState();
    }
  } catch {
    if (workspaceId === session.activeWorkspaceId && activePanel === "solve" && sideTab === "browser" && action !== "hide") {
      browserError = "browserLoadFailed";
      renderBrowserState();
    }
  }
}

function syncBrowserViewport() {
  if (activePanel !== "solve" || sideTab !== "browser" || paletteOpen) {
    if (sentBrowserBounds) {
      sentBrowserBounds = "";
      void browserCommand("hide");
    }
    return;
  }
  const { x, y, width, height } = byId("browser-viewport").getBoundingClientRect();
  if (!width || !height) {
    if (sentBrowserBounds) {
      sentBrowserBounds = "";
      void browserCommand("hide");
    }
    return;
  }
  const key = [x, y, width, height, window.devicePixelRatio].join(",");
  if (key === sentBrowserBounds) return;
  sentBrowserBounds = key;
  void browserCommand("bounds", { x, y, width, height });
}

function navigateBrowser(value) {
  const url = normalizeBrowserUrl(value);
  if (!url) {
    browserError = "browserInvalidUrl";
    renderBrowserState();
    return;
  }
  browserError = undefined;
  browserAddressDirty = false;
  syncBrowserViewport();
  return browserCommand("navigate", { url });
}

function resetSidePanel() {
  showSidePanel(null);
  ++fileListRequest;
  ++fileReadRequest;
  clearTimeout(fileSearchTimer);
  fileDirectory = "";
  fileEntries = [];
  currentFile = undefined;
  editingFile = false;
  closeFileAction();
  setFileBusy(false);
  byId("file-search").value = byId("file-editor").value = "";
  renderFileBreadcrumbs();
  renderFiles();
  renderFileViewer();
  byId("terminal-input").value = "";
  clearTerminal();
  renderTerminalControls();
  browserState = {};
  browserError = undefined;
  browserAddressDirty = false;
  renderBrowserState();
  message("file-message");
  message("terminal-message");
}

function bindSidePanel() {
  for (const name of sideTabs) {
    byId("toggle-" + name).addEventListener("click", () => showSidePanel(sideTab === name ? null : name));
    byId("side-tab-" + name).addEventListener("click", () => showSidePanel(name));
  }
  byId("side-tabs").addEventListener("keydown", event => {
    const index = sideTabs.indexOf(sideTab);
    const next = {
      ArrowLeft: (index + sideTabs.length - 1) % sideTabs.length,
      ArrowRight: (index + 1) % sideTabs.length,
      Home: 0, End: sideTabs.length - 1,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    showSidePanel(sideTabs[next]);
    byId("side-tab-" + sideTabs[next]).focus();
  });
  byId("close-side").addEventListener("click", () => showSidePanel(null));

  const resizer = byId("side-resizer");
  try {
    const saved = Number(localStorage.getItem(sideWidthKey));
    if (saved >= 360 && saved <= 780) resizeSidePanel(saved);
  } catch {
    // Use the default width when storage is unavailable.
  }
  let start;
  resizer.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    start = { x: event.clientX, width: byId("side-panel").getBoundingClientRect().width };
    resizer.setPointerCapture(event.pointerId);
  });
  resizer.addEventListener("pointermove", event => {
    if (!start || !resizer.hasPointerCapture(event.pointerId)) return;
    if (event.clientX === start.x) return;
    resizeSidePanel(start.width + start.x - event.clientX);
    syncBrowserViewport();
  });
  resizer.addEventListener("lostpointercapture", () => {
    start = undefined;
    resizeSidePanel(sideWidth, true);
  });
  resizer.addEventListener("keydown", event => {
    const width = {
      ArrowLeft: sideWidth + 16, ArrowRight: sideWidth - 16, Home: 360, End: 780,
    }[event.key];
    if (width === undefined) return;
    event.preventDefault();
    resizeSidePanel(width, true);
    syncBrowserViewport();
  });

  byId("file-search").addEventListener("input", () => {
    clearTimeout(fileSearchTimer);
    ++fileListRequest;
    fileSearchTimer = setTimeout(refreshFiles, 160);
  });
  byId("file-refresh").addEventListener("click", () => refreshFiles());
  byId("file-new").addEventListener("click", () => startFileAction("write"));
  byId("folder-new").addEventListener("click", () => startFileAction("mkdir"));
  byId("file-action").addEventListener("submit", submitFileAction);
  byId("file-action-cancel").addEventListener("click", closeFileAction);
  byId("file-edit").addEventListener("click", toggleFileEditor);
  byId("file-save").addEventListener("click", saveFile);
  byId("side-files").addEventListener("keydown", event => {
    if (event.isComposing || !(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== "s" || !editingFile) return;
    event.preventDefault();
    void saveFile();
  });
  byId("file-copy").addEventListener("click", async () => {
    if (!currentFile) return;
    try {
      await desktop.copyText(currentFile.path);
      message("file-message", "copiedPath");
    } catch (error) {
      problem("file-message", "copyFailed", error);
    }
  });

  byId("terminal-form").addEventListener("submit", event => {
    event.preventDefault();
    return runTerminal(byId("terminal-input").value);
  });
  byId("terminal-input").addEventListener("keydown", browseTerminalHistory);
  byId("terminal-stop").addEventListener("click", stopTerminal);
  byId("terminal-clear").addEventListener("click", clearTerminal);
  for (const button of document.querySelectorAll("[data-terminal-command]")) {
    button.addEventListener("click", () => runTerminal(button.dataset.terminalCommand));
  }

  byId("browser-form").addEventListener("submit", event => {
    event.preventDefault();
    return navigateBrowser(byId("browser-url").value);
  });
  byId("browser-url").addEventListener("input", () => { browserAddressDirty = true; });
  for (const action of ["back", "forward", "reload", "stop"]) {
    byId("browser-" + action).addEventListener("click", () => {
      browserAddressDirty = false;
      browserError = undefined;
      renderBrowserState();
      return browserCommand(action);
    });
  }
  for (const button of document.querySelectorAll("[data-browser-url]")) {
    button.addEventListener("click", () => navigateBrowser(button.dataset.browserUrl));
  }
  byId("browser-dashboard").addEventListener("click", () => {
    if (session?.apiBaseUrl) {
      const url = new URL("/dashboard", session.apiBaseUrl);
      url.search = new URLSearchParams({ lang: getLang(), theme: getTheme() });
      return navigateBrowser(url.href);
    }
    browserError = "workspaceNeeded";
    renderBrowserState();
  });
  const unsubscribe = desktop?.onBrowserState(state => {
    if (state.workspaceId !== session?.activeWorkspaceId) return;
    browserState = state;
    browserError = undefined;
    renderBrowserState();
  });
  const observer = new ResizeObserver(syncBrowserViewport);
  observer.observe(byId("browser-viewport"));
  observer.observe(byId("side-panel"));
  window.addEventListener("resize", syncBrowserViewport);
  window.addEventListener("pagehide", () => {
    observer.disconnect();
    unsubscribe?.();
    void browserCommand("hide");
  }, { once: true });
}

function changeLanguage(lang) {
  setLang(lang);
  applyDomTranslations();
  renderStepsBar();
  syncDashboardLanguage();
  renderFileAction();
  renderFileBreadcrumbs();
  renderFiles();
  if (!renderedPatch) setPatch("", true);
  renderDiffFiles();
  renderSummaryActions();
  renderContextCapsule();
  renderWelcomeContext();
  applySidebar(document.body.dataset.sidebar === "collapsed");
  if (paletteOpen) renderPalette();
  if (composerMenu?.kind === "slash") onComposerInput();
  renderRestrictedNotices();
  renderRestrictedBanner();
  renderRestrictedSettings();
  renderTerminalWindowsNotice();
  editViewControls();
  renderGitState();
  renderBrowserState();
  byId("lang-zh").setAttribute("aria-pressed", String(getLang() === "zh-CN"));
  byId("lang-en").setAttribute("aria-pressed", String(getLang() === "en"));
  renderWorkspace();
  renderThreadHeader();
  renderHistory();
  renderKeyHints();
  renderProbe();
  renderOnboardingProbe();
  updateGateway();
  syncComposer();
  renderPool();
  renderGc();
  renderProviderPresets();
  renderKeychain();
  renderBudget();
  renderApproval();
  renderOnboarding();
  renderRecoveryBanner();
  renderVersion();
  renderUpdateCard();
  renderUpdateBanner();
  renderDiagnostics();
  for (const id of messages.keys()) renderMessage(id);
  translateWorkspaceOutput();
}

function translateWorkspaceOutput() {
  const log = byId("events");
  applyDomTranslations(log);
  applyDomTranslations(byId("terminal-output"));
  for (const node of log.querySelectorAll("[data-step]")) node.textContent = t("stepNumber", { step: node.dataset.step });
  for (const node of log.querySelectorAll("[data-calls]")) node.textContent = t("toolCalls", { names: node.dataset.calls });
  for (const node of document.querySelectorAll("[data-exit-code]")) node.textContent = t("exitCode", { code: node.dataset.exitCode });
}

const sidebarStorageKey = "harness.desktop.sidebar";
const runOptionIds = ["explorer", "repomap", "verification", "compaction", "loop-guard"];
const threadFilterButtons = [
  ["thread-filter-all", "all"], ["thread-filter-running", "running"],
  ["thread-filter-done", "done"], ["thread-filter-failed", "failed"],
];
const themeLabelKeys = {
  obsidian: "themeObsidian", slate: "themeSlate", forest: "themeForest",
  violet: "themeViolet", paper: "themePaper",
};
const toolCategoryIcons = {
  read: "M6 3h8l4 4v14H6Zm8 0v5h5M9 13h6M9 17h4",
  edit: "M4 20h4L19 9l-4-4L4 16Zm10-14 4 4",
  shell: "M4 5h16v14H4Zm3 4 3 3-3 3m5 0h5",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14Zm5.5 12.5L21 21",
  mcp: "m12 3 8 4.5v9L12 21l-8-4.5v-9Zm0 9 8-4.5M12 12 4 7.5m8 4.5v9",
  think: "M12 4a6 6 0 0 0-3.5 10.9V17h7v-2.1A6 6 0 0 0 12 4ZM9.5 20h5",
  explorer: "M4 5h7v6H4Zm9 0h7v6h-7ZM4 13h7v6H4Zm9 0h7v6h-7Z",
  error: "M12 8.5v4.5m0 3.5h.01M10.3 4.3 2.8 17.3a2 2 0 0 0 1.7 3h15a2 2 0 0 0 1.7-3L13.7 4.3a2 2 0 0 0-3.4 0Z",
};
let diffFiles = [];
let diffFileFilter = null;
let threadFilter = "all";
let composerMenu = null;
let composerSearchTimer = null;
let composerSearchRequest = 0;
let paletteOpen = false;
let paletteItems = [];
let paletteIndex = 0;
let durationTimer = null;
let durationStartedAt = 0;
let durationJobId = null;

function shortcutHint(key) {
  return (session?.platform === "darwin" ? "⌘" : "Ctrl+") + key;
}

// Collapsing the sidebar widens the conversation, Diff and Files panels without
// unmounting any state, so the preference only toggles a body dataset flag.
function applySidebar(collapsed) {
  document.body.dataset.sidebar = collapsed ? "collapsed" : "expanded";
  for (const id of ["toggle-sidebar", "toggle-sidebar-inner"]) {
    const button = byId(id);
    button.setAttribute("aria-expanded", String(!collapsed));
    button.title = t(collapsed ? "expandSidebar" : "toggleSidebar");
    button.setAttribute("aria-label", button.title);
  }
}

function toggleSidebar() {
  const collapsed = document.body.dataset.sidebar !== "collapsed";
  try {
    localStorage.setItem(sidebarStorageKey, collapsed ? "collapsed" : "expanded");
  } catch {
    // The collapsed state stays available for this window.
  }
  applySidebar(collapsed);
}

function restoreSidebar() {
  let collapsed = false;
  try {
    collapsed = localStorage.getItem(sidebarStorageKey) === "collapsed";
  } catch {
    // Storage is optional; the sidebar starts expanded.
  }
  applySidebar(collapsed);
}

function formatDuration(ms) {
  const total = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(total / 60);
  const seconds = String(total % 60).padStart(2, "0");
  return minutes ? minutes + "m " + seconds + "s" : total + "s";
}

function renderJobDuration() {
  const node = byId("job-duration");
  const running = Boolean(thread && active(thread.snapshot));
  node.hidden = !running;
  if (!running) {
    if (durationTimer != null) {
      if (typeof clearInterval === "function") clearInterval(durationTimer);
      durationTimer = null;
    }
    durationJobId = null;
    return;
  }
  const jobId = thread.snapshot.job_id;
  if (durationJobId !== jobId) {
    durationJobId = jobId;
    const created = Date.parse(thread.snapshot.created_at);
    durationStartedAt = Number.isFinite(created) && created <= Date.now() ? created : Date.now();
  }
  if (durationTimer == null) durationTimer = setInterval(renderJobDuration, 1000);
  node.textContent = formatDuration(Date.now() - durationStartedAt);
}

function workspaceLabel(entry = activeWorkspaceEntry()) {
  const dir = entry?.workspaceDir ?? "";
  return dir.split(/[\\/]/).filter(Boolean).at(-1) ?? dir;
}

function renderContextCapsule() {
  const entry = activeWorkspaceEntry();
  const name = byId("workspace-name");
  name.textContent = workspaceLabel(entry) || t("welcomeNoWorkspace");
  name.title = entry?.workspaceDir ?? "";
  const branch = workspace.git?.branch;
  const chip = byId("workspace-branch");
  chip.hidden = typeof branch !== "string" || !branch;
  byId("workspace-branch-name").textContent = typeof branch === "string" ? branch : "";
  byId("command-palette-hint").textContent = shortcutHint("K");
  renderJobDuration();
}

function renderWelcomeContext() {
  const node = byId("welcome-context");
  const entry = activeWorkspaceEntry();
  if (!entry) {
    node.hidden = true;
    node.replaceChildren();
    return;
  }
  const parts = [];
  const item = (labelKey, value) => {
    const row = element("span", null, "welcome-context-item");
    row.append(translated("span", labelKey, "welcome-context-label"), element("span", value, "welcome-context-value"));
    parts.push(row);
  };
  item("welcomeRepo", workspaceLabel(entry));
  const branch = workspace.git?.branch;
  if (typeof branch === "string" && branch) item("welcomeBranch", branch);
  item("welcomeModel", settings?.llm?.model || t("noModel"));
  const trust = element("span", t(restrictedWorkspace() ? "workspaceRestricted" : "workspaceTrusted"), "badge");
  trust.dataset.tone = restrictedWorkspace() ? "warm" : "good";
  parts.push(trust);
  node.replaceChildren(...parts);
  node.hidden = false;
}

function runOptionEnabled(id) {
  const input = byId(id);
  return input.type === "checkbox" ? Boolean(input.checked) : Boolean(input.value);
}

function approvalEnabled() {
  const input = settingsInputs.get("harness.require_command_approval")?.input;
  if (input) return Boolean(input.checked);
  return Boolean(settings?.harness?.require_command_approval);
}

function renderRunOptions() {
  const count = runOptionIds.filter(runOptionEnabled).length;
  const badge = byId("run-options-count");
  badge.textContent = t("runOptionsCount", { count });
  badge.hidden = count === 0;
  const enabled = approvalEnabled();
  byId("composer-approval-pill").dataset.tone = enabled ? "warm" : "";
  byId("composer-approval-text").textContent = t(enabled ? "approvalEnabled" : "approvalDisabled");
}

function applyThreadFilter(filter) {
  threadFilter = filter;
  for (const [id, value] of threadFilterButtons) byId(id).setAttribute("aria-pressed", String(value === filter));
  renderHistory();
}

function patchStats(lines) {
  let added = 0;
  let removed = 0;
  let inHunk = false;
  for (const line of lines) {
    if (line.startsWith("diff --git ")) inHunk = false;
    if (line.startsWith("@@")) inHunk = true;
    else if (inHunk && line.startsWith("+")) added++;
    else if (inHunk && line.startsWith("-")) removed++;
  }
  return { added, removed };
}

function patchSections(lines) {
  const sections = [];
  let inHunk = false;
  for (const line of lines) {
    const header = /^diff --git a\/(.+?) b\/(.+)$/.exec(line);
    if (header) {
      sections.push({ path: header[2], added: 0, removed: 0, lines: [line] });
      inHunk = false;
      continue;
    }
    const section = sections.at(-1);
    if (line.startsWith("@@")) inHunk = true;
    else if (inHunk && line.startsWith("+")) { if (section) section.added++; }
    else if (inHunk && line.startsWith("-")) { if (section) section.removed++; }
    if (section) section.lines.push(line);
  }
  return sections;
}

function renderPatch() {
  const patch = renderedPatch ?? "";
  const lines = patch ? patch.replace(/\r?\n$/, "").split(/\r?\n/) : [];
  diffFiles = patchSections(lines);
  if (diffFileFilter && !diffFiles.some(file => file.path === diffFileFilter)) diffFileFilter = null;
  const selected = diffFileFilter ? diffFiles.find(file => file.path === diffFileFilter) : null;
  const visible = selected ? selected.lines : lines;
  const { added, removed } = patchStats(lines);
  const nodes = document.createDocumentFragment();
  let inHunk = false;
  for (const line of visible) {
    const node = element("span", line || " ", "diff-line");
    if (line.startsWith("diff --git ")) inHunk = false;
    if (line.startsWith("@@")) {
      inHunk = true;
      node.classList.add("hunk");
    } else if (!inHunk && /^(?:diff --git |index |--- |\+\+\+ )/.test(line)) {
      node.classList.add("file");
    } else if (inHunk && line.startsWith("+")) {
      node.classList.add("add");
    } else if (inHunk && line.startsWith("-")) {
      node.classList.add("remove");
    }
    nodes.append(node);
  }
  if (!lines.length) nodes.append(translated("span", "noPatch", "empty"));
  byId("diff").replaceChildren(nodes);
  byId("diff-add").textContent = "+" + added;
  byId("diff-remove").textContent = "−" + removed;
  byId("copy-patch").disabled = !patch || gitBlocked();
  if (diffFileFilter) byId("diff").scrollTop = 0;
  renderDiffFiles();
  renderSummaryActions();
}

function renderDiffFiles() {
  const nav = byId("diff-files");
  nav.hidden = diffFiles.length === 0;
  if (!diffFiles.length) {
    nav.replaceChildren();
    return;
  }
  const nodes = document.createDocumentFragment();
  const bar = element("div", null, "diff-files-bar");
  bar.append(element("span", t("diffFilesSummary", { count: diffFiles.length }), "diff-files-summary"));
  const all = element("button", t("diffShowAll"), "diff-files-all");
  all.type = "button";
  all.id = "diff-show-all";
  all.setAttribute("aria-pressed", String(!diffFileFilter));
  all.addEventListener("click", () => {
    diffFileFilter = null;
    renderPatch();
  });
  bar.append(all);
  nodes.append(bar);
  const list = element("ul", null, "diff-files-list");
  for (const file of diffFiles) {
    const row = element("li");
    const select = element("button", null, "diff-file");
    select.type = "button";
    select.dataset.file = file.path;
    select.setAttribute("aria-pressed", String(diffFileFilter === file.path));
    select.append(
      element("span", file.path, "diff-file-path"),
      element("span", "+" + file.added, "diff-count add"),
      element("span", "−" + file.removed, "diff-count remove"),
    );
    select.addEventListener("click", () => {
      diffFileFilter = diffFileFilter === file.path ? null : file.path;
      renderPatch();
    });
    const open = element("button", t("diffOpenInFiles"), "diff-file-open");
    open.type = "button";
    open.addEventListener("click", () => {
      showSidePanel("files");
      void openFile(file.path);
    });
    row.append(select, open);
    list.append(row);
  }
  nodes.append(list);
  nav.replaceChildren(nodes);
}

function renderSummaryActions() {
  const button = byId("open-summary-diff");
  const patch = thread?.snapshot?.patch ?? renderedPatch ?? "";
  button.hidden = !patch;
  if (!patch) return;
  const { added, removed } = patchStats(patch.replace(/\r?\n$/, "").split(/\r?\n/));
  button.textContent = t("openSummaryDiff", { added, removed });
}

async function copySummary() {
  const text = summaryText(thread?.snapshot);
  if (!text) return;
  const button = byId("copy-summary");
  try {
    await desktop.copyText(text);
    button.textContent = t("summaryCopied");
    setTimeout(() => { button.textContent = t("copySummary"); }, 1400);
  } catch (error) {
    problem("rollback-message", "copyFailed", error);
  }
}

function followupJob() {
  const input = byId("task");
  input.value = t("followupPrompt", { task: thread?.snapshot?.task ?? "" });
  input.focus();
}

function previewClip(value, limit = 72) {
  const text = String(value ?? "").replace(/\s+/g, " ").trim();
  return text.length > limit ? text.slice(0, limit) + "…" : text;
}

function eventArgs(data) {
  const args = data.args ?? data.arguments;
  return args && typeof args === "object" ? args : {};
}

function eventPreview(kind, data) {
  const args = eventArgs(data);
  const tool = String(data.tool ?? "").toLowerCase();
  const first = (...keys) => {
    for (const key of keys) {
      const value = args[key];
      if (typeof value === "string" && value.trim()) return value;
      if (typeof value === "number") return String(value);
    }
    return "";
  };
  if (kind === "action" || kind === "observation") {
    if (/bash|shell|command|exec|terminal/.test(tool)) return previewClip(first("command", "cmd", "script", "code"));
    if (/read|edit|write|create|delete|remove|patch|append|rename|move|file/.test(tool)) {
      return previewClip(first("path", "file_path", "file", "filename", "target"));
    }
    if (/search|grep|rg|glob|find/.test(tool)) return previewClip(first("query", "pattern", "regex", "glob"));
    return previewClip(first("command", "path", "file_path", "query", "pattern", "url"));
  }
  if (kind === "llm_response") return previewClip(String(data.content ?? "").split(/\r?\n/, 1)[0]);
  return previewClip(data.message ?? data.summary ?? "");
}

function toolCategory(kind, data, scope) {
  if (kind === "error" || data.status === "error") return "error";
  if (scope) return "explorer";
  const tool = String(data.tool ?? "").toLowerCase();
  if (kind === "llm_response" || kind === "compaction" || kind === "checkpoint") return "think";
  if (/mcp/.test(tool)) return "mcp";
  if (/read|cat|view|open|list|ls|stat/.test(tool)) return "read";
  if (/edit|write|create|delete|remove|patch|apply|append|replace|rename|move/.test(tool)) return "edit";
  if (/search|grep|rg|glob|find/.test(tool)) return "search";
  if (/bash|shell|command|exec|run|terminal/.test(tool)) return "shell";
  return "read";
}

function toolCategoryIcon(category) {
  if (typeof document.createElementNS !== "function") return null;
  const namespace = "http://www.w3.org/2000/svg";
  const icon = document.createElementNS(namespace, "svg");
  icon.setAttribute("viewBox", "0 0 24 24");
  icon.setAttribute("aria-hidden", "true");
  icon.setAttribute("class", "event-icon");
  const path = document.createElementNS(namespace, "path");
  path.setAttribute("d", toolCategoryIcons[category] ?? toolCategoryIcons.read);
  icon.append(path);
  return icon;
}

function fillTask(key) {
  const input = byId("task");
  input.value = t(key);
  input.focus();
}

function clearTaskSlash() {
  const input = byId("task");
  const rest = input.value.split(/\r?\n/).slice(1).join("\n");
  input.value = rest;
}

function focusSolveTab() {
  if (activePanel !== "solve" && tabs.length) selectTab(tabs[0]);
}

const slashCommands = [
  { key: "slashReview", help: "slashReviewHelp", terms: "review 审查 diff", run: () => fillTask("reviewPrompt") },
  { key: "slashTest", help: "slashTestHelp", terms: "test 测试 fix", run: () => fillTask("testsPrompt") },
  { key: "slashExplore", help: "slashExploreHelp", terms: "explore 架构 architecture", run: () => fillTask("architecturePrompt") },
  { key: "slashRefactor", help: "slashRefactorHelp", terms: "refactor 重构 simplify", run: () => fillTask("refactorPrompt") },
  { key: "slashDiff", help: "slashDiffHelp", terms: "diff 差异 patch", run: () => { clearTaskSlash(); focusSolveTab(); showSidePanel("diff"); } },
  { key: "slashFiles", help: "slashFilesHelp", terms: "files 文件 explorer", run: () => { clearTaskSlash(); focusSolveTab(); showSidePanel("files"); } },
  { key: "slashTerminal", help: "slashTerminalHelp", terms: "terminal 终端 shell", run: () => { clearTaskSlash(); focusSolveTab(); showSidePanel("terminal"); } },
  { key: "slashNew", help: "slashNewHelp", terms: "new 新建 thread", run: () => { clearTaskSlash(); newThread(); } },
  { key: "slashCompact", help: "slashCompactHelp", terms: "compact 压缩 context", run: () => {
    clearTaskSlash();
    const box = byId("compaction");
    box.checked = !box.checked;
    renderRunOptions();
  } },
  { key: "slashSettings", help: "slashSettingsHelp", terms: "settings 设置", run: () => { clearTaskSlash(); selectTab(byId("tab-settings"), true); } },
];

function composerTokenAt() {
  const input = byId("task");
  const value = input.value;
  const caret = typeof input.selectionStart === "number" ? input.selectionStart : value.length;
  const reference = /(?:^|\s)@([^\s@]*)$/.exec(value.slice(0, caret));
  if (reference) {
    return { kind: "file", query: reference[1], start: caret - reference[1].length - 1, end: caret };
  }
  const first = value.split(/\r?\n/, 1)[0];
  if (/^\/\S*$/.test(first)) return { kind: "slash", query: first.slice(1), start: 0, end: first.length };
  return null;
}

function renderComposerMenu() {
  const menu = byId("composer-menu");
  if (!composerMenu) {
    menu.hidden = true;
    menu.replaceChildren();
    return;
  }
  const nodes = document.createDocumentFragment();
  if (composerMenu.loading) {
    nodes.append(translated("p", "composerLoading", "composer-menu-hint"));
  } else if (!composerMenu.items.length) {
    nodes.append(translated("p", "composerNoMatches", "composer-menu-hint"));
  } else {
    nodes.append(translated("p", composerMenu.heading, "composer-menu-heading"));
    composerMenu.items.forEach((item, index) => {
      const button = element("button", null, "composer-menu-item");
      button.type = "button";
      if (index === composerMenu.index) {
        button.setAttribute("aria-current", "true");
        button.dataset.active = "true";
      }
      button.append(element("span", item.label, "composer-menu-label"));
      if (item.detail) button.append(element("span", item.detail, "composer-menu-detail"));
      button.addEventListener("click", () => applyComposerItem(index));
      nodes.append(button);
    });
  }
  menu.replaceChildren(nodes);
  menu.hidden = false;
}

function closeComposerMenu() {
  composerMenu = null;
  clearTimeout(composerSearchTimer);
  renderComposerMenu();
}

function moveComposerMenu(step) {
  const total = composerMenu?.items.length ?? 0;
  if (!total) return;
  composerMenu.index = (composerMenu.index + step + total) % total;
  renderComposerMenu();
}

function applyComposerItem(index) {
  const state = composerMenu;
  const item = state?.items[index];
  if (!item) return;
  closeComposerMenu();
  if (state.kind !== "file") {
    item.run();
    return;
  }
  const input = byId("task");
  const insert = "@" + item.value + " ";
  input.value = input.value.slice(0, state.start) + insert + input.value.slice(state.end);
  const caret = state.start + insert.length;
  input.focus();
  input.setSelectionRange?.(caret, caret);
}

async function loadComposerFiles(token, request) {
  try {
    const result = await jsonApi(fileRoute("list", "", token.query));
    if (request !== composerSearchRequest || composerMenu?.kind !== "file") return;
    const entries = Array.isArray(result?.entries) ? result.entries : [];
    composerMenu.items = entries
      .filter(entry => entry.kind !== "dir" && !dotenvName(entry.name ?? "") &&
        !String(entry.path ?? "").split("/").some(dotenvName))
      .slice(0, 12)
      .map(entry => ({ label: entry.name, detail: entry.path, value: entry.path }));
  } catch {
    if (request !== composerSearchRequest || composerMenu?.kind !== "file") return;
    composerMenu.items = [];
  }
  composerMenu.loading = false;
  composerMenu.index = 0;
  renderComposerMenu();
}

function onComposerInput() {
  const token = composerTokenAt();
  if (!token) {
    closeComposerMenu();
    return;
  }
  if (token.kind === "slash") {
    const query = token.query.toLowerCase();
    composerMenu = {
      ...token, index: 0, loading: false, heading: "composerCommands",
      items: slashCommands
        .filter(command => !query || command.key.toLowerCase().includes(query) || command.terms.includes(query))
        .map(command => ({ label: t(command.key), detail: t(command.help), run: command.run })),
    };
    renderComposerMenu();
    return;
  }
  composerMenu = { ...token, index: 0, items: [], loading: true, heading: "composerFiles" };
  renderComposerMenu();
  clearTimeout(composerSearchTimer);
  const request = ++composerSearchRequest;
  composerSearchTimer = setTimeout(() => { void loadComposerFiles(token, request); }, 120);
}

function insertComposerTrigger(text) {
  const input = byId("task");
  const caret = typeof input.selectionStart === "number" ? input.selectionStart : input.value.length;
  const before = input.value.slice(0, caret);
  const insert = (before && !/\s$/.test(before) ? " " : "") + text;
  input.value = before + insert + input.value.slice(caret);
  const next = caret + insert.length;
  input.focus();
  input.setSelectionRange?.(next, next);
  onComposerInput();
}

function paletteCommands() {
  const commands = [
    { label: t("cmdNewThread"), terms: "new thread 新建 会话", hint: shortcutHint("N"), run: () => newThread() },
    { label: t("cmdToggleSidebar"), terms: "sidebar 侧边栏 toggle", hint: shortcutHint("B"), run: toggleSidebar },
    { label: t("cmdOpenDiff"), terms: "diff 差异 patch", run: () => { focusSolveTab(); showSidePanel("diff"); } },
    { label: t("cmdOpenFiles"), terms: "files 文件", run: () => { focusSolveTab(); showSidePanel("files"); } },
    { label: t("cmdOpenTerminal"), terms: "terminal 终端 shell", run: () => { focusSolveTab(); showSidePanel("terminal"); } },
    { label: t("cmdOpenBrowser"), terms: "browser 浏览器", run: () => { focusSolveTab(); showSidePanel("browser"); } },
    { label: t("cmdCloseSidePanel"), terms: "close 关闭 panel", run: () => showSidePanel(null) },
    { label: t("cmdModeStandard"), terms: "standard 标准 mode", run: () => applyUiMode("standard") },
    { label: t("cmdModeDeveloper"), terms: "developer 开发者 mode", run: () => applyUiMode("developer") },
    { label: t("cmdLanguage"), terms: "language 语言 中英 zh en", run: () => changeLanguage(getLang() === "zh-CN" ? "en" : "zh-CN") },
    { label: t("cmdSettings"), terms: "settings 设置", hint: shortcutHint(","), run: () => selectTab(byId("tab-settings"), true) },
    { label: t("cmdGitRecheck"), terms: "git 重新检测 recheck", run: () => { void recheckGit(); } },
    { label: t("cmdDiagnostics"), terms: "diagnostics 诊断 preview", run: openDiagnostics },
  ];
  for (const id of themes) {
    commands.push({
      label: t("cmdTheme", { name: t(themeLabelKeys[id]) }),
      terms: "theme 主题 " + id,
      run: () => applyTheme(id),
    });
  }
  for (const entry of session?.workspaces ?? []) {
    const name = workspaceLabel(entry);
    commands.push({
      label: t("cmdSwitchWorkspace", { name }),
      terms: "workspace 工作区 switch " + name,
      run: () => workspaceAction(() => desktop.selectWorkspace(entry.id)),
    });
  }
  for (const job of workspace.jobs.slice(0, 8)) {
    const name = String(job.task ?? "").split(/\r?\n/, 1)[0];
    commands.push({
      label: t("cmdOpenThread", { name }),
      terms: "thread 会话 open " + name,
      run: () => selectThread(job),
    });
  }
  return commands;
}

function renderPalette() {
  const query = byId("command-palette-input").value.trim().toLowerCase();
  paletteItems = paletteCommands().filter(item => !query
    || item.label.toLowerCase().includes(query) || item.terms.toLowerCase().includes(query));
  if (paletteIndex >= paletteItems.length) paletteIndex = 0;
  const nodes = document.createDocumentFragment();
  paletteItems.forEach((item, index) => {
    const row = element("li");
    const button = element("button", null, "palette-item");
    button.type = "button";
    if (index === paletteIndex) {
      button.setAttribute("aria-current", "true");
      button.dataset.active = "true";
    }
    button.append(element("span", item.label, "palette-label"));
    if (item.hint) button.append(element("kbd", item.hint, "mono"));
    button.addEventListener("click", () => runPaletteItem(index));
    row.append(button);
    nodes.append(row);
  });
  byId("command-palette-list").replaceChildren(nodes);
  byId("command-palette-empty").hidden = paletteItems.length > 0;
}

function openPalette() {
  paletteOpen = true;
  byId("command-palette").hidden = false;
  const input = byId("command-palette-input");
  input.value = "";
  paletteIndex = 0;
  renderPalette();
  input.focus();
  syncBrowserViewport();
}

function closePalette() {
  if (!paletteOpen) return;
  paletteOpen = false;
  byId("command-palette").hidden = true;
  byId("command-palette-list").replaceChildren();
  paletteItems = [];
  syncBrowserViewport();
}

function runPaletteItem(index) {
  const item = paletteItems[index];
  closePalette();
  item?.run();
}

function bindWorkbenchChrome() {
  restoreSidebar();
  for (const id of ["toggle-sidebar", "toggle-sidebar-inner"]) byId(id).addEventListener("click", toggleSidebar);
  byId("open-command-palette").addEventListener("click", openPalette);
  byId("command-palette").addEventListener("click", event => {
    if (event.target === byId("command-palette")) closePalette();
  });
  byId("command-palette-input").addEventListener("input", () => {
    paletteIndex = 0;
    renderPalette();
  });
  byId("command-palette-input").addEventListener("keydown", event => {
    const total = paletteItems.length;
    if (event.key === "ArrowDown" && total) {
      event.preventDefault();
      paletteIndex = (paletteIndex + 1) % total;
      renderPalette();
    } else if (event.key === "ArrowUp" && total) {
      event.preventDefault();
      paletteIndex = (paletteIndex + total - 1) % total;
      renderPalette();
    } else if (event.key === "Enter") {
      event.preventDefault();
      runPaletteItem(paletteIndex);
    } else if (event.key === "Escape") {
      event.preventDefault();
      closePalette();
    }
  });

  byId("task").addEventListener("input", onComposerInput);
  byId("composer-at-trigger").addEventListener("click", () => insertComposerTrigger("@"));
  byId("composer-slash-trigger").addEventListener("click", () => {
    const input = byId("task");
    if (input.value.startsWith("/")) {
      input.focus();
      onComposerInput();
      return;
    }
    input.value = input.value ? "/\n" + input.value : "/";
    input.focus();
    input.setSelectionRange?.(1, 1);
    onComposerInput();
  });
  byId("composer-approval-pill").addEventListener("click", () => {
    selectTab(byId("tab-settings"), true);
    byId("budget-fields")?.scrollIntoView?.({ block: "center" });
  });
  for (const id of runOptionIds) byId(id).addEventListener("change", renderRunOptions);

  byId("thread-search").addEventListener("input", renderHistory);
  for (const [id, filter] of threadFilterButtons) {
    byId(id).addEventListener("click", () => applyThreadFilter(filter));
  }

  byId("copy-summary").addEventListener("click", () => { void copySummary(); });
  byId("followup-job").addEventListener("click", followupJob);
  byId("open-summary-diff").addEventListener("click", () => { focusSolveTab(); showSidePanel("diff"); });
  byId("approval-copy").addEventListener("click", async () => {
    const button = byId("approval-copy");
    try {
      await desktop.copyText(byId("approval-command").textContent);
      button.textContent = t("approvalCopied");
      setTimeout(() => { button.textContent = t("approvalCopy"); }, 1400);
    } catch (error) {
      problem("approval-message", "copyFailed", error);
    }
  });
}

buildSettings();
bindThemeControls();
setPatch();
renderDiscovery();
renderPool();
changeLanguage(getLang());
bindSidePanel();
bindStage2B();
bindStage4B();

byId("lang-zh").addEventListener("click", () => changeLanguage("zh-CN"));
byId("lang-en").addEventListener("click", () => changeLanguage("en"));
byId("gateway").addEventListener("click", () => selectTab(byId("tab-settings"), true));
byId("choose-workspace").addEventListener("click", changeWorkspace);
byId("git-banner-recheck").addEventListener("click", () => { void recheckGit(); });
byId("trust-workspace").addEventListener("click", () => { void trustWorkspace(); });
byId("new-thread").addEventListener("click", newThread);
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
  if (composerMenu) {
    if (event.key === "Escape") {
      event.preventDefault();
      closeComposerMenu();
      return;
    }
    if (composerMenu.items.length && ["ArrowDown", "ArrowUp", "Enter", "Tab"].includes(event.key)) {
      event.preventDefault();
      if (event.key === "ArrowDown") moveComposerMenu(1);
      else if (event.key === "ArrowUp") moveComposerMenu(-1);
      else applyComposerItem(composerMenu.index);
      return;
    }
  }
  if (event.key !== "Enter" || (!event.metaKey && !event.ctrlKey) || event.isComposing) return;
  event.preventDefault();
  if (!byId("start").disabled && !byId("start").hidden) byId("solve-form").requestSubmit(byId("start"));
});
byId("solve-form").addEventListener("invalid", event => {
  if (!event.target.closest?.("#run-extras")) return;
  byId("run-options").open = true;
  byId("run-extras").open = true;
}, true);
byId("solve-form").addEventListener("submit", startSolve);
byId("stop").addEventListener("click", stopSolve);
bindWorkbenchChrome();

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
byId("dashboard-frame").addEventListener("load", () => {
  syncDashboardLanguage();
  syncDashboardTheme();
});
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
  const visible = tabs.filter(tab => !tab.hidden);
  if (!visible.length) return;
  const index = visible.findIndex(tab => tab.dataset.panel === activePanel);
  const next = {
    ArrowDown: (index + 1) % visible.length, ArrowUp: (index + visible.length - 1) % visible.length,
    Home: 0, End: visible.length - 1,
  }[event.key];
  if (next === undefined) return;
  event.preventDefault();
  selectTab(visible[next], true);
});

byId("recovery-restart").addEventListener("click", () => { void restartBackend(); });
byId("recovery-diagnostics").addEventListener("click", openDiagnostics);
byId("update-banner-install").addEventListener("click", () => { void installUpdate(); });
byId("update-banner-settings").addEventListener("click", () => selectTab(byId("tab-settings"), true));
byId("update-banner-diagnostics").addEventListener("click", openDiagnostics);
byId("update-check").addEventListener("click", () => { void checkForUpdates(); });
byId("update-install").addEventListener("click", () => { void installUpdate(); });
byId("update-diagnostics").addEventListener("click", openDiagnostics);
byId("update-channel-stable").addEventListener("click", () => { void changeUpdateChannel("stable"); });
byId("update-channel-beta").addEventListener("click", () => { void changeUpdateChannel("beta"); });
byId("diagnostics-refresh").addEventListener("click", () => { void loadDiagnosticsPreview(); });
byId("diagnostics-save").addEventListener("click", () => { void saveDiagnostics(); });
for (const id of ["diagnostics-close", "diagnostics-close-top"]) {
  byId(id).addEventListener("click", closeDiagnostics);
}
document.addEventListener("keydown", event => {
  if (event.defaultPrevented || event.isComposing) return;
  if (event.key === "Escape") {
    if (paletteOpen) closePalette();
    else if (diagnosticsOpen) closeDiagnostics();
    else if (composerMenu) closeComposerMenu();
    else if (!byId("approval").hidden) void decideApproval("deny");
    return;
  }
  if (!(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey) return;
  const key = String(event.key ?? "").toLowerCase();
  if (key === "k") {
    event.preventDefault();
    if (paletteOpen) closePalette();
    else openPalette();
  } else if (key === "b") {
    event.preventDefault();
    toggleSidebar();
  } else if (key === ",") {
    event.preventDefault();
    selectTab(byId("tab-settings"), true);
  } else if (key === "n" && !paletteOpen && !diagnosticsOpen && byId("approval").hidden) {
    const target = document.activeElement;
    const editing = Boolean(target) && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName);
    if (editing) return;
    event.preventDefault();
    newThread();
  }
});

const unsubscribeSession = desktop?.onSessionChanged?.(applySession);
const unsubscribeUpdate = desktop?.onUpdateState?.(applyUpdateState);
window.addEventListener("pagehide", () => {
  unsubscribeSession?.();
  unsubscribeUpdate?.();
}, { once: true });

async function initialize() {
  try {
    applySession(await desktop.getSession());
  } catch (error) {
    message("solve-message", "backendUnavailable", { error: true });
    byId("connection").textContent = t("backendUnavailable");
  }
  try {
    applyUpdateState(await desktop.getUpdateState());
  } catch {
    // The update card keeps its defaults when the bridge cannot answer.
  }
}

void initialize();
setInterval(() => {
  refreshAllJobs();
  refreshAllApprovals();
  if (activePanel === "solve" && sideTab === "terminal" && !workspace.terminal.run && !activeBackendStatus()) {
    void refreshTerminalStatus({ quiet: true });
  }
}, 3000);
