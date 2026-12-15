"use strict";

const { app, autoUpdater: nativeUpdater, BrowserWindow, WebContentsView, clipboard, dialog, ipcMain, protocol, safeStorage, session } = require("electron");
const { execFile, spawn } = require("node:child_process");
const crypto = require("node:crypto");
const { constants } = require("node:fs");
const fs = require("node:fs/promises");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const { Readable } = require("node:stream");
const { setInterval: interval, clearInterval: clearMonitor } = require("node:timers");
const { setTimeout: delay } = require("node:timers/promises");
const { parseEnv } = require("node:util");
const semver = require("semver");
const { createElectronAdapter, createUpdater, unsupportedReason, updatePreferences } = require("./updater.js");
const { makePreview, writeDiagnostics } = require("./diagnostics.js");

const scheme = "harness-studio";
const studioOrigin = scheme + "://workbench";
const studioUrl = studioOrigin + "/index.html";
const windows = process.platform === "win32";
const cliName = windows ? "coding-harness.exe" : "coding-harness";
const bundledBackendError = "内置 Harness 后端缺失或已损坏，请重新安装应用。 / The bundled Harness backend is missing or damaged. Please reinstall the app.";
const developmentRepo = !app.isPackaged ? path.resolve(__dirname, "..") : null;
const files = new Map([
  ["/index.html", "text/html; charset=utf-8"],
  ["/styles.css", "text/css; charset=utf-8"],
  ["/i18n.js", "text/javascript; charset=utf-8"],
  ["/app.js", "text/javascript; charset=utf-8"],
]);
const studioRoute = /^\/api\/studio\/(?:status|diagnostics|git\/check|settings(?:\/test)?|approvals(?:\/[a-f0-9]{32}\/decision)?|solve\/(?:start|history\/clear|jobs(?:\/[a-f0-9]{32}(?:\/(?:events|cancel|rollback))?)?)|files\/(?:list|read|write|mkdir|rename|delete)|terminal\/(?:status|exec|cancel)|mcp\/(?:discover|config-example)|pool\/(?:status|gc))$/;
protocol.registerSchemesAsPrivileged([{
  scheme,
  privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true },
}]);

let window;
const MAX_WORKSPACES = 6;
const AUTO_RESTART_MAX = 1;
const BACKEND_STABLE_MS = 60_000;
const appVersion = app.getVersion?.() ?? require("./package.json").version;
const workspaces = new Map();
const previews = new Map();
const closingWorkspaces = new Set();
const workspaceCleanups = new Map();
let workspaceCommit;
const configuredPreviewSessions = new WeakSet();
let activeWorkspaceId = null;
let workspaceSettings;
let settingsWrites = Promise.resolve();
let backendSettings = Promise.resolve();
const memoryCredentials = new Map();
const clearedCredentials = new Set();
const defaultLlmBaseUrl = "https://api.openai.com/v1";
const credentialsError = "无法读取或保存模型凭据。 / Model credentials could not be read or saved.";
const credentialsRoute = studioOrigin + "/api/studio/credentials";

function withBackendSettings(operation) {
  const result = backendSettings.then(operation);
  backendSettings = result.catch(() => {});
  return result;
}
let changingWorkspace = false;
let quitting = false;
let shutdownComplete = false;
const launched = new Set();
const studioWrites = new Set();
const stageTimings = [];
let processMonitor;
let processSample;
let installingUpdate = false;
let updateController;
let diagnosticsPreview;
let workspaceStartupComplete = false;
const reconciliationMarker = "budget.sqlite.reconciliation-required";

function stageTiming(stage, started, statusCode, ok) {
  stageTimings.push({ stage, duration_ms: Math.max(0, Date.now() - started), status_code: statusCode,
    ok, timestamp: new Date().toISOString() });
  if (stageTimings.length > 30) stageTimings.shift();
}

function sendMain(channel, value) {
  const contents = window?.webContents;
  if (contents && !contents.isDestroyed() && contents.mainFrame?.url === studioUrl) contents.send(channel, value);
}

function settingsFile() {
  return path.join(app.getPath("userData"), "settings.json");
}

function harnessConfigFile() {
  return path.join(app.getPath("userData"), "harness-config.json");
}

function credentialFile() {
  return path.join(app.getPath("userData"), "credentials.enc.json");
}

async function readJson(file) {
  try {
    const value = JSON.parse(await fs.readFile(file, "utf8"));
    if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error(credentialsError);
    return value;
  } catch (error) {
    if (error.code === "ENOENT") return {};
    throw new Error(credentialsError);
  }
}

async function writePrivateJson(file, value) {
  const temp = file + "." + crypto.randomUUID() + ".tmp";
  await fs.mkdir(path.dirname(file), { recursive: true });
  try {
    const handle = await fs.open(temp, "wx", 0o600);
    try {
      await handle.writeFile(JSON.stringify(value) + "\n");
      await handle.sync();
    } finally {
      await handle.close();
    }
    await fs.rename(temp, file);
    await syncDirectory(path.dirname(file));
  } finally {
    await fs.unlink(temp).catch(() => {});
  }
}

async function syncDirectory(directory) {
  if (windows) return;
  const handle = await fs.open(directory, "r");
  try {
    await handle.sync().catch(error => {
      if (!["EINVAL", "ENOTSUP"].includes(error.code)) throw error;
    });
  } finally {
    await handle.close();
  }
}

function normalizeBaseUrl(value) {
  if (typeof value !== "string") throw new Error(credentialsError);
  const raw = value.trim();
  const match = /^(https?):\/\/([^/?#]+)([^?#]*)(\?[^#]*)?$/i.exec(raw);
  if (!match || /[\s\\]|%(?![a-f\d]{2})/i.test(raw)) throw new Error(credentialsError);
  const url = new URL(raw);
  if (url.username || url.password || match[2].includes("@") || url.port === "0") throw new Error(credentialsError);
  const authority = /^(\[[^\]]+\]|[^:]+)(?::([0-9]+))?$/.exec(match[2]);
  if (!authority) throw new Error(credentialsError);
  const host = /^[\x00-\x7f]+$/.test(authority[1]) ? authority[1].toLowerCase() : url.hostname;
  const port = url.port ? ":" + Number(url.port) : "";
  return url.protocol + "//" + host + port + match[3].replace(/\/+$/, "") + (match[4] === "?" ? "" : match[4] ?? "");
}

function parseCredentials({ api_key = "", api_keys = [] }) {
  const values = typeof api_keys === "string" ? api_keys.split(/[,;\n]/) : api_keys;
  const valid = key => typeof key === "string" && (/^ *[!-~]+ *$/.test(key) || !key.trim());
  if (!valid(api_key) || !Array.isArray(values) || !values.every(valid)) {
    throw new Error(credentialsError);
  }
  return { api_key: api_key.trim(), api_keys: [...new Set(values.map(key => key.trim()).filter(Boolean))] };
}

function keyCount(entry) {
  return entry ? new Set([entry.api_key, ...entry.api_keys].filter(Boolean)).size : 0;
}

function keychainAvailable() {
  try {
    return Boolean(safeStorage?.isEncryptionAvailable()) &&
      (process.platform !== "linux" || safeStorage.getSelectedStorageBackend?.() !== "basic_text");
  } catch {
    return false;
  }
}

function credentialId(url) {
  return crypto.createHash("sha256").update(url).digest("hex");
}

async function encryptedCredentials() {
  const file = credentialFile();
  const info = await fs.lstat(file).catch(error => {
    if (error.code === "ENOENT") return null;
    throw error;
  });
  if (!info) return {};
  if (!info.isFile() || info.nlink !== 1 || (!windows && (info.mode & 0o777) !== 0o600)) {
    throw new Error(credentialsError);
  }
  const data = await readJson(file);
  if (data.version !== 1 || !data.entries || typeof data.entries !== "object" || Array.isArray(data.entries) ||
      Object.entries(data.entries).some(([id, value]) => !/^[a-f0-9]{64}$/.test(id) ||
        typeof value !== "string" || !/^[A-Za-z0-9+/]+={0,2}$/.test(value))) {
    throw new Error(credentialsError);
  }
  return data.entries;
}

async function loadCredentials(url) {
  if (memoryCredentials.has(url)) return memoryCredentials.get(url);
  if (!keychainAvailable()) return null;
  const cipher = (await encryptedCredentials())[credentialId(url)];
  if (!cipher) return null;
  try {
    return parseCredentials(JSON.parse(safeStorage.decryptString(Buffer.from(cipher, "base64"))));
  } catch {
    return null; // A locked keychain can still use credentials entered for this session.
  }
}

async function storeCredentials(url, entry) {
  let cipher;
  if (keyCount(entry) && keychainAvailable()) {
    try {
      const plaintext = JSON.stringify(entry);
      const encrypted = safeStorage.encryptString(plaintext);
      if (safeStorage.decryptString(encrypted) === plaintext) cipher = encrypted.toString("base64");
    } catch {
      // Encryption can fail after the availability check if the keychain locks.
    }
  }
  if (keyCount(entry) && !cipher) {
    memoryCredentials.set(url, entry);
    return false;
  }
  const id = credentialId(url);
  const entries = await encryptedCredentials();
  if (cipher || Object.hasOwn(entries, id)) {
    if (cipher) entries[id] = cipher;
    else delete entries[id];
    await writePrivateJson(credentialFile(), { version: 1, entries });
  }
  if (cipher) {
    const readback = (await encryptedCredentials())[id];
    const verified = safeStorage.decryptString(Buffer.from(readback, "base64"));
    if (verified !== JSON.stringify(entry)) throw new Error(credentialsError);
  }
  memoryCredentials.delete(url);
  if (cipher) clearedCredentials.delete(url);
  else clearedCredentials.add(url);
  return true;
}

async function migrateCredentials(fallbackUrl) {
  const info = await fs.lstat(harnessConfigFile()).catch(error => {
    if (error.code === "ENOENT") return null;
    throw error;
  });
  if (info && (!info.isFile() || info.nlink !== 1)) throw new Error(credentialsError);
  const config = await readJson(harnessConfigFile());
  const llm = config.llm;
  const url = normalizeBaseUrl(llm?.base_url ?? fallbackUrl);
  if (!llm || (!Object.hasOwn(llm, "api_key") && !Object.hasOwn(llm, "api_keys"))) return { config, url };
  const legacy = parseCredentials(llm);
  if (keyCount(legacy)) {
    if (!keychainAvailable() && memoryCredentials.has(url)) return { config, url };
    const existing = await loadCredentials(url) ?? parseCredentials({});
    const entry = parseCredentials({
      api_key: legacy.api_key || existing.api_key,
      api_keys: [...legacy.api_keys, ...existing.api_keys,
        ...(existing.api_key && existing.api_key !== legacy.api_key && legacy.api_key ? [existing.api_key] : [])],
    });
    if (!await storeCredentials(url, entry)) return { config, url };
  }
  await removeLegacyCredentials(config);
  return { config, url };
}

async function removeLegacyCredentials(config) {
  delete config.llm.api_key;
  delete config.llm.api_keys;
  if (!Object.keys(config.llm).length) delete config.llm;
  await writePrivateJson(harnessConfigFile(), config);
}

async function sendCredentials(instance, url, entry) {
  const body = Buffer.from(JSON.stringify({ base_url: url, ...(entry ?? {}) }));
  const response = await forwardStudio(instance, new URL(credentialsRoute), "POST", {
    "X-Harness-Token": instance.token, "Content-Type": "application/json", "Content-Length": String(body.length),
  }, body, AbortSignal.timeout(10_000));
  await response.body?.cancel();
  if (!response.ok) throw new Error(credentialsError);
}

async function syncCredentials(instance) {
  const url = instance.modelBaseUrl;
  const previous = instance.credentialUrl;
  if (previous && previous !== url) {
    await sendCredentials(instance, previous, null);
    instance.credentialUrl = null;
  }
  const entry = await loadCredentials(url) ??
    (!clearedCredentials.has(url) && instance.envBaseUrl === url ? instance.envCredentials : null);
  if (entry || instance.credentialUrl) {
    await sendCredentials(instance, url, entry);
    instance.credentialUrl = entry ? url : null;
  }
}

async function syncActiveCredentials() {
  const results = await Promise.all([...workspaces.values()].map(async instance => {
    if (instance.status !== "running") return true;
    try {
      await syncCredentials(instance);
      return true;
    } catch {
      return workspaces.get(instance.id) !== instance;
    }
  }));
  if (results.includes(false)) throw new Error(credentialsError);
}

function credentialsOperation(action, payload = {}) {
  return withBackendSettings(async () => {
    if (quitting || installingUpdate) throw new Error(credentialsError);
    try {
      const active = workspaces.get(activeWorkspaceId);
      const { config, url: savedUrl } = await migrateCredentials(active?.envBaseUrl ?? defaultLlmBaseUrl);
      const url = normalizeBaseUrl(
        (typeof payload === "string" ? payload : payload.base_url ?? payload.baseUrl) ?? savedUrl,
      );
      if (action === "save") {
        const entry = parseCredentials({
          api_key: payload.api_key ?? payload.apiKey, api_keys: payload.api_keys ?? payload.apiKeys,
        });
        if (!keyCount(entry)) throw new Error(credentialsError);
        await storeCredentials(url, entry);
      } else if (action === "clear") {
        await storeCredentials(url, null);
        if (url === savedUrl && config.llm &&
            (Object.hasOwn(config.llm, "api_key") || Object.hasOwn(config.llm, "api_keys"))) {
          await removeLegacyCredentials(config);
        }
      }
      if (action !== "status") await syncActiveCredentials();
      const apiKeyCount = keyCount(await loadCredentials(url) ??
        (!clearedCredentials.has(url) && active?.envBaseUrl === url ? active.envCredentials : null));
      return {
        base_url: url, configured: apiKeyCount > 0, api_key_count: apiKeyCount,
        storage: keychainAvailable() && !memoryCredentials.has(url) ? "keychain" : "memory",
      };
    } catch {
      throw new Error(credentialsError);
    }
  });
}

async function readSettings() {
  try {
    return JSON.parse(await fs.readFile(settingsFile(), "utf8")) ?? {};
  } catch {
    return {};
  }
}

function persistWorkspaces(selectedId = activeWorkspaceId) {
  const snapshot = {
    openWorkspaces: [...workspaces.values()].map(instance => instance.workspaceDir),
    activeWorkspaceDir: workspaces.get(selectedId)?.workspaceDir ?? null,
    executable: workspaceSettings.executable,
    trustedWorkspaces: [...workspaceSettings.trustedWorkspaces],
  };
  return persistDesktopSettings(snapshot);
}

function persistDesktopSettings(patch, { durable = false } = {}) {
  const write = settingsWrites.then(async () => {
    const settings = { ...await readSettings(), ...patch };
    if (durable) await writePrivateJson(settingsFile(), settings);
    else await saveWorkspaceSettings(settings);
  });
  settingsWrites = write.catch(() => {});
  return write;
}

async function saveWorkspaceSettings(snapshot) {
  const file = settingsFile();
  const temporary = file + "." + crypto.randomUUID() + ".tmp";
  await fs.mkdir(path.dirname(file), { recursive: true });
  try {
    await fs.writeFile(temporary, JSON.stringify(snapshot, null, 2) + "\n", {
      mode: 0o600, flag: "wx",
    });
    await fs.rename(temporary, file);
  } finally {
    await fs.unlink(temporary).catch(() => {});
  }
}

async function resolveDirectory(value) {
  if (typeof value !== "string" || !value.trim() || value.includes("\0")) {
    throw new Error("请选择有效的工作区目录。");
  }
  try {
    const resolved = await fs.realpath(path.resolve(value.trim()));
    if ((await fs.stat(resolved)).isDirectory()) return resolved;
  } catch {
    // Keep filesystem paths out of errors sent to the renderer.
  }
  throw new Error("工作区目录不存在或无法访问。");
}

function workspaceLauncher(workspaceDir) {
  return path.join(workspaceDir, ".venv", windows ? "Scripts" : "bin", cliName);
}

function insideDirectory(directory, file) {
  const relative = path.relative(directory, file);
  return relative === "" || (!path.isAbsolute(relative) && relative !== ".." && !relative.startsWith(".." + path.sep));
}

async function isExecutable(file) {
  try {
    if (!(await fs.stat(file)).isFile()) return false;
    await fs.access(file, constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

async function bundledBackendExecutable() {
  if (!process.resourcesPath) return null;
  const directory = path.join(process.resourcesPath, "backend");
  try {
    const resources = await fs.realpath(process.resourcesPath);
    const backend = await fs.realpath(directory);
    if (backend !== path.join(resources, "backend")) return null;
    const executable = await fs.realpath(path.join(directory, cliName));
    if (!insideDirectory(backend, executable) || !(await isExecutable(executable))) return null;

    const manifestPath = path.join(directory, "manifest.json");
    const manifestInfo = await fs.lstat(manifestPath).catch(error => {
      if (error.code === "ENOENT") return null;
      throw error;
    });
    if (manifestInfo) {
      const manifestFile = await fs.realpath(manifestPath);
      if (!insideDirectory(backend, manifestFile) || !(await fs.stat(manifestFile)).isFile()) return null;
      const manifest = JSON.parse(await fs.readFile(manifestFile, "utf8"));
      if (manifest?.executable !== cliName ||
          (Object.hasOwn(manifest, "platform") && manifest.platform !== process.platform)) return null;
    }
    return executable;
  } catch {
    return null;
  }
}

async function findExecutable(workspaceDir, previousExecutable, { allowWorkspaceVenv }) {
  if (app.isPackaged) return bundledBackendExecutable();
  const pathEntries = (process.env.PATH ?? "").split(path.delimiter).filter(entry => path.isAbsolute(entry));
  const explicit = process.env.HARNESS_BIN?.trim();
  const pathKeys = explicit && path.basename(explicit) === explicit
    ? pathEntries.map(directory => path.join(directory, explicit))
    : [];
  const candidates = [
    explicit, ...pathKeys,
    previousExecutable,
    ...pathEntries.map(directory => path.join(directory, cliName)),
    ...(allowWorkspaceVenv ? [workspaceLauncher(workspaceDir)] : []),
  ];
  const venv = path.join(workspaceDir, ".venv");
  const realVenv = allowWorkspaceVenv ? null : await fs.realpath(venv).catch(() => null);
  for (const candidate of candidates) {
    if (typeof candidate !== "string" || !candidate) continue;
    const absolute = path.resolve(candidate);
    if (!(await isExecutable(absolute))) continue;
    if (!allowWorkspaceVenv) {
      if (insideDirectory(venv, absolute)) continue;
      const resolved = await fs.realpath(absolute).catch(() => null);
      if (!resolved || insideDirectory(venv, resolved) || (realVenv && insideDirectory(realVenv, resolved))) continue;
    }
    // Keep the launcher path so Python retains its virtual environment.
    return absolute;
  }
  return null;
}

async function backendEnvironment(workspaceDir, token, { trustWorkspace }) {
  const env = { ...process.env };
  if (trustWorkspace) {
    const inherited = new Set(Object.keys(env).map(key => windows ? key.toUpperCase() : key));
    try {
      const parsed = parseEnv(await fs.readFile(path.join(workspaceDir, ".env"), "utf8"));
      for (const [key, value] of Object.entries(parsed)) {
        if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(key) || value.includes("\0")) continue;
        if (/^(?:PATH$|PATHEXT$|SYSTEMROOT$|COMSPEC$|NODE_|ELECTRON_|LD_|DYLD_|PYTHON|HARNESS_BIN$|HARNESS_REPO$|HARNESS_DESKTOP_TOKEN$)/i.test(key)) continue;
        // Shell configuration takes precedence, as with dotenv's default behavior.
        if (!inherited.has(windows ? key.toUpperCase() : key)) env[key] = value;
      }
    } catch (error) {
      if (error.code !== "ENOENT") throw new Error("无法读取工作区的 .env 配置。");
    }
  }
  for (const key of Object.keys(env)) {
    if (key.toUpperCase() === "HARNESS_DESKTOP_TOKEN") delete env[key];
  }
  const workspaceId = crypto.createHash("sha256").update(workspaceDir).digest("hex");
  env.HARNESS_TRAJECTORIES_DIR ??= path.join(app.getPath("userData"), "trajectories", workspaceId);
  env.HARNESS_DESKTOP_TOKEN = token;
  return env;
}

function handshake(child) {
  return new Promise((resolve, reject) => {
    let buffer = "";
    const timer = setTimeout(() => finish(null), 10_000);
    const failed = () => finish(null);
    function finish(ready) {
      clearTimeout(timer);
      child.stdout.off("data", receive);
      child.off("error", failed);
      child.off("exit", failed);
      child.stdout.resume();
      if (ready) resolve(ready);
      else reject(new Error("Harness 后端启动失败或未返回有效的握手。"));
    }
    function receive(chunk) {
      buffer += chunk;
      const end = buffer.indexOf("\n");
      if (end < 0 && buffer.length <= 4096) return;
      if (end < 0 || end > 4096) return finish(null);
      try {
        const ready = JSON.parse(buffer.slice(0, end));
        // Windows virtualenv launchers can start Python under a separate PID.
        if (ready.host === "127.0.0.1" && Number.isInteger(ready.port) &&
            ready.port > 0 && ready.port <= 65535 &&
            Number.isSafeInteger(ready.pid) && ready.pid > 0 && (windows || ready.pid === child.pid) &&
            ready.url === "http://127.0.0.1:" + ready.port) {
          return finish(ready);
        }
      } catch {
        // The launcher must emit a single JSON line before any other output.
      }
      finish(null);
    }
    child.stdout.setEncoding("utf8").on("data", receive);
    child.once("error", failed);
    child.once("exit", failed);
  });
}

async function launchBackend(workspaceDir, executable, { trustWorkspace, verify = false }) {
  const started = Date.now();
  const token = crypto.randomBytes(32).toString("hex");
  const loadWorkspaceDotenv = trustWorkspace && !app.commandLine.hasSwitch("no-workspace-dotenv");
  const env = await backendEnvironment(workspaceDir, token, { trustWorkspace: loadWorkspaceDotenv });
  let envBaseUrl;
  let envCredentials;
  let modelBaseUrl;
  try {
    envBaseUrl = normalizeBaseUrl(env.LLM_BASE_URL ?? defaultLlmBaseUrl);
    const envEntry = parseCredentials({ api_key: env.LLM_API_KEY, api_keys: env.LLM_API_KEYS });
    envCredentials = keyCount(envEntry) ? envEntry : null;
    ({ url: modelBaseUrl } = await migrateCredentials(envBaseUrl));
  } catch {
    throw new Error(credentialsError);
  }
  env.HARNESS_DESKTOP_NO_PERSIST_SECRETS = "1";
  for (const key of Object.keys(env)) {
    if (/^LLM_API_KEYS?$/i.test(key)) delete env[key];
  }
  if (quitting || installingUpdate) throw new Error("工作台正在退出。");
  const child = spawn(executable, [
    "desktop", "serve", "--host", "127.0.0.1", "--port", "0",
    "--runs-dir", path.join(workspaceDir, "runs"), "--repo", workspaceDir,
    "--settings-file", path.join(app.getPath("userData"), "harness-config.json"),
    "--token-env", "HARNESS_DESKTOP_TOKEN", "--print-ready-json", "--parent-watch-stdin",
    ...(loadWorkspaceDotenv ? [] : ["--no-workspace-dotenv"]),
    ...(trustWorkspace ? [] : ["--restricted"]),
  ], { cwd: workspaceDir, env, detached: true, windowsHide: true, stdio: ["pipe", "pipe", "ignore"] });
  const instance = {
    child, token, workspaceDir, executable, trustWorkspace, envBaseUrl, envCredentials, modelBaseUrl,
    id: workspaceId(workspaceDir), status: "running", restartAttempts: 0,
    lastExitCode: null, lastExitSignal: null, lastErrorCode: null,
  };
  launched.add(instance);
  child.on("error", () => {});
  child.stdin?.on("error", () => {});
  child.stdout.on("error", () => {});
  instance.exited = new Promise(resolve => child.once("close", (code, signal) => resolve({ code, signal })));
  let exitHandled = false;
  const exited = (code, signal) => {
    if (exitHandled || detachedBackendRunning(instance)) return;
    exitHandled = true;
    void backendExited(instance, code, signal).catch(() => {});
  };
  child.once("exit", exited);
  void instance.exited.then(({ code, signal }) => {
    if (instance.stopping || !detachedBackendRunning(instance)) {
      exited(code, signal);
      return;
    }
    instance.detachedMonitor = interval(() => {
      if (detachedBackendRunning(instance)) return;
      clearMonitor(instance.detachedMonitor);
      exited(null, null);
    }, 250).unref();
  });
  try {
    const ready = await handshake(child);
    instance.apiBaseUrl = ready.url;
    instance.backendPid = ready.pid;
    try {
      await syncCredentials(instance);
    } catch {
      throw new Error(credentialsError);
    }
    if (verify && (await studioStatus(instance)).restricted !== !trustWorkspace) {
      throw new Error("Harness backend reported an unexpected workspace trust state");
    }
    if (exitHandled) throw new Error("Harness 后端已退出。 / Harness backend exited.");
    instance.runningSince = Date.now();
    if (!windows) trackBackendChildren(instance);
    stageTiming("backend_start", started, verify ? 200 : null, true);
    return instance;
  } catch (error) {
    stageTiming("backend_start", started, null, false);
    await stopBackend(instance);
    throw error;
  }
}

async function backendExited(instance, code, signal) {
  const { id } = instance;
  if (instance.stopping || closingWorkspaces.has(id) || quitting) return;
  if (workspaces.get(id) !== instance) {
    await stopBackend(instance);
    return;
  }
  instance.token = null;
  instance.apiBaseUrl = null;
  instance.status = "recovering";
  instance.lastExitCode = code ?? instance.child.exitCode ?? null;
  instance.lastExitSignal = signal ?? instance.child.signalCode ?? null;
  instance.lastErrorCode = "backend_exited";
  if (Date.now() - instance.runningSince >= BACKEND_STABLE_MS) instance.restartAttempts = 0;
  sendMain("harness:session-changed", currentSession());
  await recoverWorkspace(instance, false);
}

function recoverWorkspace(instance, manual) {
  if (instance.recovery) return instance.recovery;
  const { id } = instance;
  const started = Date.now();
  const stillOpen = () => workspaces.get(id) === instance && !closingWorkspaces.has(id) && !quitting;
  instance.recovery = Promise.resolve().then(async () => {
    try {
      await stopBackend(instance);
      if (!stillOpen() || (!manual && (instance.restartAttempts >= AUTO_RESTART_MAX || installingUpdate))) return;
      instance.restartAttempts++;
      const next = await withBackendSettings(() => stillOpen() && !installingUpdate
        ? launchBackend(instance.workspaceDir, instance.executable, { trustWorkspace: instance.trustWorkspace, verify: true })
        : null);
      if (!next) return;
      if (!stillOpen()) {
        await stopBackend(next);
        return;
      }
      Object.assign(next, {
        restartAttempts: manual ? 0 : instance.restartAttempts,
        lastExitCode: instance.lastExitCode, lastExitSignal: instance.lastExitSignal,
        lastErrorCode: instance.lastErrorCode,
      });
      workspaces.set(id, next);
      stageTiming("backend_recovery", started, 200, true);
      sendMain("harness:session-changed", currentSession());
    } catch {
      instance.lastErrorCode = "backend_restart_failed";
    } finally {
      if (stillOpen()) {
        instance.status = "crashed";
        stageTiming("backend_recovery", started, null, false);
        sendMain("harness:session-changed", currentSession());
      }
      instance.recovery = undefined;
    }
  }).then(currentSession);
  return instance.recovery;
}

function restartWorkspace(id) {
  const instance = workspaces.get(id);
  if (!instance || quitting || installingUpdate) throw new Error("工作区不可重启。 / Workspace cannot be restarted.");
  if (instance.status === "recovering") return instance.recovery ?? currentSession();
  if (instance.status !== "crashed") return currentSession();
  instance.status = "recovering";
  sendMain("harness:session-changed", currentSession());
  return recoverWorkspace(instance, true);
}

function runProcessCommand(command, args, options = {}) {
  return new Promise(resolve => {
    execFile(command, args, { windowsHide: true, timeout: 500, ...options },
      (error, output) => resolve(error ? "" : output));
  });
}

async function processRows() {
  const output = await runProcessCommand("ps", ["-ax", "-o", "pid=,ppid=,pgid="], { timeout: 2000 });
  return output.trim().split("\n").filter(Boolean)
    .map(line => line.trim().split(/\s+/).map(Number));
}

function descendantGroups(pid, rows) {
  const tree = new Set([pid]);
  for (let size = 0; size !== tree.size;) {
    size = tree.size;
    for (const [child, parent] of rows) {
      if (tree.has(parent)) tree.add(child);
    }
  }
  // Local tools and MCP servers can start their own POSIX groups.
  return rows.filter(([child, , group]) => child !== pid && tree.has(child) && group === child)
    .map(([child]) => -child);
}

async function descendants(pid) {
  return descendantGroups(pid, await processRows());
}

function trackBackendChildren(instance) {
  instance.trackedGroups = new Set();
  if (processMonitor) return;
  processMonitor = interval(() => {
    if (processSample) return;
    const backends = [...launched].filter(peer => peer.trackedGroups && !peer.stopping);
    if (!backends.length) return;
    processSample = processRows().then(rows => {
      for (const peer of backends) {
        for (const group of peer.trackedGroups) {
          if (!signalGroup(group, 0)) peer.trackedGroups.delete(group);
        }
        for (const group of descendantGroups(peer.child.pid, rows)) peer.trackedGroups.add(group);
      }
    }).catch(() => {}).finally(() => { processSample = undefined; });
  }, 500).unref();
}

function signalGroup(group, signal) {
  try {
    process.kill(group, signal);
    return true;
  } catch (error) {
    return error.code !== "ESRCH";
  }
}

async function stopPosix(child, { graceful = false, exited, trackedGroups }) {
  const group = -child.pid;
  const separateGroups = [...new Set([...trackedGroups, ...await descendants(child.pid)])];
  if (graceful) {
    const result = await Promise.race([exited, delay(12_000, null, { ref: false })]);
    if (result?.code !== 0 || [group, ...separateGroups].some(id => signalGroup(id, 0))) {
      throw new Error("Harness backend did not shut down cleanly");
    }
    return;
  }
  const deadline = Date.now() + 2000;
  for (const id of [group, ...separateGroups]) signalGroup(id, "SIGTERM");
  do {
    await delay(40);
    if (![group, ...separateGroups].some(id => signalGroup(id, 0))) return;
  } while (Date.now() < deadline);
  const remaining = new Set([group, ...separateGroups, ...await descendants(child.pid)]);
  for (const id of remaining) signalGroup(id, "SIGKILL");
  const killDeadline = Date.now() + 2000;
  while ([...remaining].some(id => signalGroup(id, 0))) {
    if (Date.now() >= killDeadline) throw new Error("Harness backend process group is still present");
    await delay(40);
  }
}

function detachedBackendRunning({ child, backendPid }) {
  return windows && backendPid && backendPid !== child.pid && signalGroup(backendPid, 0);
}

async function stopWindows(child, backendPid) {
  const pids = [...new Set([child.pid, backendPid].filter(Boolean))];
  const remaining = () => pids.filter(pid => signalGroup(pid, 0));
  async function waitForExit() {
    const deadline = Date.now() + 2000;
    let live;
    while ((live = remaining()).length && Date.now() < deadline) await delay(40);
    return live;
  }
  for (const pid of remaining()) await runProcessCommand("taskkill.exe", ["/PID", String(pid), "/T"]);
  for (const pid of await waitForExit()) {
    await runProcessCommand("taskkill.exe", ["/PID", String(pid), "/T", "/F"], { timeout: 2000 });
  }
  if ((await waitForExit()).length) throw new Error("无法停止 Harness 后端。 / Could not stop the Harness backend.");
}

function stopBackend(instance, { graceful = false } = {}) {
  if (!instance) return Promise.resolve();
  if (instance.stopping) return instance.stopping;
  instance.stopping = (async () => {
    const { child, backendPid, exited } = instance;
    clearMonitor(instance.detachedMonitor);
    child.stdin?.end();
    if (windows) {
      if (graceful) {
        const result = await Promise.race([exited, delay(12_000, null, { ref: false })]);
        const deadline = Date.now() + 12_000;
        while (detachedBackendRunning(instance) && Date.now() < deadline) await delay(40);
        if (result?.code !== 0 || detachedBackendRunning(instance)) throw new Error("Harness backend did not shut down cleanly");
      } else {
        await stopWindows(child, backendPid);
      }
    } else {
      await processSample;
      if (child.pid) await stopPosix(child, { graceful, exited, trackedGroups: instance.trackedGroups ?? [] });
      await exited;
    }
    launched.delete(instance);
    if (!launched.size && processMonitor) {
      clearMonitor(processMonitor);
      processMonitor = undefined;
    }
  })().catch(error => {
    instance.stopping = undefined;
    throw error;
  });
  return instance.stopping;
}

function workspaceId(directory) {
  return crypto.createHash("sha256").update(directory).digest("hex").slice(0, 16);
}

function currentSession() {
  const active = workspaces.get(activeWorkspaceId);
  return {
    apiBaseUrl: active?.apiBaseUrl ?? null,
    token: active?.token ?? null,
    workspaceDir: active?.workspaceDir ?? null,
    platform: process.platform,
    activeWorkspaceId,
    trustWorkspace: active?.trustWorkspace ?? false,
    appVersion,
    status: active?.status ?? "idle",
    canRestart: active?.status === "crashed",
    workspaces: [...workspaces.values()].map(instance => {
      const { id, workspaceDir, apiBaseUrl, token, trustWorkspace, status, restartAttempts,
        lastExitCode, lastExitSignal, lastErrorCode } = instance;
      return { id, workspaceDir, apiBaseUrl, token, trustWorkspace, status, restartAttempts,
        lastExitCode, lastExitSignal, lastErrorCode, canRestart: status === "crashed" };
    }),
  };
}

function activateWorkspace(id) {
  if (activeWorkspaceId === id) return;
  hidePreview();
  activeWorkspaceId = id;
  sendBrowserState(id);
}

async function selectWorkspace(id, persist = true) {
  if (workspaceCommit) await workspaceCommit;
  if (quitting || installingUpdate || !workspaces.has(id)) throw new Error("工作区未打开。");
  activateWorkspace(id);
  if (persist) await persistWorkspaces();
  return currentSession();
}

async function closeWorkspace(id) {
  if (workspaceCommit) await workspaceCommit;
  const instance = workspaces.get(id);
  if (!instance || quitting || installingUpdate) return currentSession();
  closingWorkspaces.add(id);
  workspaces.delete(id);
  if (activeWorkspaceId === id) activateWorkspace(workspaces.keys().next().value ?? null);
  const cleanup = Promise.allSettled([stopBackend(instance), instance.recovery, destroyPreview(id)]).finally(() => {
    closingWorkspaces.delete(id);
    workspaceCleanups.delete(id);
  });
  workspaceCleanups.set(id, cleanup);
  await persistWorkspaces();
  for (const result of await cleanup) {
    if (result.status === "rejected") throw result.reason;
  }
  return currentSession();
}

async function confirmWorkspace(workspaceDir, { needsLauncher = false, upgrading = false }) {
  const launcher = workspaceLauncher(workspaceDir);
  const exists = file => fs.lstat(path.join(workspaceDir, file)).then(() => true, () => false);
  const [hasDotenv, hasVenv, hasLauncher] = await Promise.all([
    exists(".env"), exists(".venv"), !app.isPackaged && isExecutable(launcher),
  ]);
  const options = {
    type: "warning",
    title: "工作区信任 / Workspace Trust",
    message: "信任此工作区？ / Trust this workspace?",
    detail: [
      workspaceDir,
      ...(hasLauncher ? ["虚拟环境启动器 / Virtual environment launcher: " + launcher]
        : hasVenv ? ["检测到工作区 .venv。 / The workspace contains a .venv directory."] : []),
      ...(hasDotenv ? ["信任后可以加载工作区的 .env。\nTrust allows loading the workspace .env."] : []),
      "受限模式下无法运行代码或修改文件。\nRestricted mode blocks code execution and file changes.",
      ...(needsLauncher ? ["受限模式需要独立安装的 coding-harness。\nRestricted mode requires a separate coding-harness installation."] : []),
    ].join("\n\n"),
    buttons: [
      "信任该工作区 / Trust Workspace",
      upgrading ? "保持受限 / Keep Restricted" : "以受限模式打开 / Open Restricted",
      "取消 / Cancel",
    ],
    defaultId: needsLauncher ? 2 : 1,
    cancelId: 2,
    noLink: true,
  };
  const result = window ? await dialog.showMessageBox(window, options) : await dialog.showMessageBox(options);
  return result.response;
}

async function savedLauncher(saved, trustedWorkspaces) {
  if (!Array.isArray(saved.trustedWorkspaces) || typeof saved.executable !== "string" ||
      !path.isAbsolute(saved.executable)) return null;
  const resolved = await fs.realpath(saved.executable).catch(() => null);
  if (!resolved) return null;
  const dev = developmentRepo && await fs.realpath(developmentRepo).catch(() => null);
  const directories = Array.isArray(saved.openWorkspaces) ? saved.openWorkspaces : [saved.workspaceDir];
  for (const directory of directories.slice(0, MAX_WORKSPACES)) {
    if (typeof directory !== "string" || !path.isAbsolute(directory)) continue;
    const canonical = await fs.realpath(directory).catch(() => null);
    if (canonical === dev || trustedWorkspaces.includes(canonical)) continue;
    const venv = path.join(directory, ".venv");
    const canonicalVenv = await fs.realpath(venv).catch(() => null);
    if (insideDirectory(venv, saved.executable) || (canonicalVenv && insideDirectory(canonicalVenv, resolved))) return null;
  }
  return saved.executable;
}

async function loadWorkspaceSettings() {
  const saved = await readSettings();
  const trustedWorkspaces = Array.isArray(saved.trustedWorkspaces)
    ? saved.trustedWorkspaces.filter(value => typeof value === "string" && path.isAbsolute(value)) : [];
  // Legacy settings can reference a launcher chosen before workspace trust existed.
  const executable = app.isPackaged ? null : await savedLauncher(saved, trustedWorkspaces);
  return { ...saved, executable, trustedWorkspaces };
}

async function setWorkspace(directory, persist) {
  if (changingWorkspace || quitting || installingUpdate) {
    throw new Error("工作区正在打开或退出。 / A workspace is opening or the app is quitting.");
  }
  changingWorkspace = true;
  let next;
  try {
    const workspaceDir = await resolveDirectory(directory);
    const id = workspaceId(workspaceDir);
    if (workspaces.has(id)) return await selectWorkspace(id, persist);
    if (workspaces.size + closingWorkspaces.size >= MAX_WORKSPACES) {
      throw new Error("请先关闭一个工作区。 / Close a workspace before adding another.");
    }
    await workspaceCleanups.get(id);
    workspaceSettings ??= await loadWorkspaceSettings();
    const { executable: previousExecutable, trustedWorkspaces } = workspaceSettings;
    const resolvedDevelopmentRepo = developmentRepo && await fs.realpath(developmentRepo).catch(() => null);
    let trustWorkspace = workspaceDir === resolvedDevelopmentRepo || trustedWorkspaces.includes(workspaceDir);
    let executable = await findExecutable(workspaceDir, previousExecutable, { allowWorkspaceVenv: trustWorkspace });
    if (app.isPackaged && !executable) throw new Error(bundledBackendError);
    if (persist && !trustWorkspace) {
      const choice = await confirmWorkspace(workspaceDir, { needsLauncher: !executable });
      if (choice !== 0 && (choice !== 1 || !executable)) return currentSession();
      if (choice === 0) {
        trustWorkspace = true;
        if (!app.isPackaged) executable = await findExecutable(workspaceDir, previousExecutable, { allowWorkspaceVenv: true });
      }
    }
    if (!executable) throw new Error("找不到 coding-harness。请指定已安装 Harness 的仓库目录。");
    await withBackendSettings(async () => {
      next = await launchBackend(workspaceDir, executable, { trustWorkspace });
      if (quitting || ((next.child.exitCode !== null || next.child.signalCode !== null) && !detachedBackendRunning(next))) {
        throw new Error("Harness 后端已退出。");
      }
      const savedActiveId = activeWorkspaceId;
      const savedTrusted = [...trustedWorkspaces];
      const savedExecutable = workspaceSettings.executable;
      const added = !workspaces.has(id);
      const { promise, resolve } = Promise.withResolvers();
      workspaceCommit = promise;
      try {
        workspaces.set(id, next);
        if (trustWorkspace && workspaceDir !== resolvedDevelopmentRepo && !trustedWorkspaces.includes(workspaceDir)) {
          trustedWorkspaces.push(workspaceDir);
        }
        workspaceSettings.executable = executable;
        if (persist) await persistWorkspaces(id);
        activateWorkspace(id);
      } catch (error) {
        if (added) workspaces.delete(id);
        activeWorkspaceId = savedActiveId;
        workspaceSettings.trustedWorkspaces = savedTrusted;
        workspaceSettings.executable = savedExecutable;
        throw error;
      } finally {
        workspaceCommit = undefined;
        resolve();
      }
    });
    if (workspaceStartupComplete) await checkUpdateStartup();
    return currentSession();
  } catch (error) {
    if (next && workspaces.get(next.id) !== next) await stopBackend(next);
    throw error;
  } finally {
    changingWorkspace = false;
  }
}

async function trustWorkspace(id) {
  if (workspaceCommit) await workspaceCommit;
  const opened = workspaces.get(id);
  if (!opened || quitting || installingUpdate) throw new Error("工作区未打开。");
  if (opened.trustWorkspace) return currentSession();
  if (changingWorkspace) throw new Error("工作区正在打开。 / A workspace is opening.");
  changingWorkspace = true;
  try {
    const { workspaceDir } = opened;
    const choice = await confirmWorkspace(workspaceDir, { upgrading: true });
    if (choice !== 0 || !workspaces.has(id) || quitting || installingUpdate) return currentSession();
    const executable = await findExecutable(workspaceDir, opened.executable, { allowWorkspaceVenv: true });
    if (!executable) throw new Error("找不到 coding-harness。");
    if (!workspaces.has(id) || quitting || installingUpdate) return currentSession();
    const { promise, resolve } = Promise.withResolvers();
    workspaceCommit = promise;
    try {
      const saved = workspaceSettings.trustedWorkspaces;
      workspaceSettings.trustedWorkspaces = [...new Set([...saved, workspaceDir])];
      try {
        await persistWorkspaces();
      } catch (error) {
        workspaceSettings.trustedWorkspaces = saved;
        throw error;
      }
      await workspaces.get(id).recovery;
      const instance = workspaces.get(id);
      instance.trustWorkspace = true;
      instance.executable = executable;
      instance.token = null;
      instance.apiBaseUrl = null;
      instance.status = "recovering";
      return await recoverWorkspace(instance, true);
    } finally {
      workspaceCommit = undefined;
      resolve();
    }
  } finally {
    changingWorkspace = false;
  }
}

async function chooseDirectory(owner) {
  const options = { properties: ["openDirectory"] };
  const active = workspaces.get(activeWorkspaceId);
  if (active) options.defaultPath = active.workspaceDir;
  const result = owner ? await dialog.showOpenDialog(owner, options) : await dialog.showOpenDialog(options);
  return result.canceled ? null : result.filePaths[0];
}

async function initializeWorkspace() {
  if (app.isPackaged && !(await bundledBackendExecutable())) {
    dialog.showErrorBox("Harness 后端不可用 / Harness backend unavailable", bundledBackendError);
    return;
  }
  workspaceSettings = await loadWorkspaceSettings();
  const saved = workspaceSettings;
  if (Array.isArray(saved.openWorkspaces)) {
    const preferred = saved.activeWorkspaceDir;
    for (const directory of new Set(saved.openWorkspaces.slice(0, MAX_WORKSPACES))) {
      if (quitting) return;
      await setWorkspace(directory, false).catch(() => {});
    }
    const active = [...workspaces.values()].find(instance => instance.workspaceDir === preferred);
    activateWorkspace(active?.id ?? workspaces.keys().next().value ?? null);
    return;
  }

  const fromEnv = process.env.HARNESS_REPO?.trim();
  for (const directory of new Set([fromEnv, saved.workspaceDir, developmentRepo])) {
    if (!directory || quitting) continue;
    try {
      await setWorkspace(directory, false);
      await persistWorkspaces().catch(() => {});
      return;
    } catch {
      if (quitting) return;
    }
  }
  const selected = await chooseDirectory();
  if (selected && !quitting) {
    try {
      await setWorkspace(selected, true);
    } catch {
      dialog.showErrorBox("Harness 后端不可用", "请检查所选目录和 coding-harness 安装，再从工作台重试。");
    }
  }
}

function localError(status, error) {
  const body = status === 401 ? { error, error_code: "workspace_session_expired" } : { error };
  return Response.json(body, { status, headers: { "Cache-Control": "no-store" } });
}

async function requestBody(request) {
  if (!request.body) return Buffer.alloc(0);
  const limit = request.method === "POST" && new URL(request.url).pathname === "/api/studio/files/write"
    ? 560 * 1024 : 256 * 1024;
  const chunks = [];
  let length = 0;
  for await (const chunk of request.body) {
    length += chunk.byteLength;
    if (length > limit) return null;
    chunks.push(chunk);
  }
  return Buffer.concat(chunks, length);
}

async function addProbeCredentials(instance, body) {
  let probe;
  let target;
  try {
    probe = JSON.parse(body.toString("utf8"));
    if (!probe?.base_url || probe.api_key) return body;
    target = normalizeBaseUrl(probe.base_url);
  } catch {
    return body; // Let the backend report invalid probe parameters.
  }
  if (target === instance.modelBaseUrl) return body;
  const entry = await loadCredentials(target);
  const key = entry?.api_key || entry?.api_keys[0];
  return key ? Buffer.from(JSON.stringify({ ...probe, api_key: key })) : body;
}

async function proxyStudio(request, url) {
  const token = request.headers.get("X-Harness-Token");
  let instance;
  if (token && /^[a-f0-9]{64}$/.test(token)) {
    const candidate = Buffer.from(token, "hex");
    for (const workspace of workspaces.values()) {
      if (workspace.token && crypto.timingSafeEqual(candidate, Buffer.from(workspace.token, "hex"))) instance = workspace;
    }
  }
  if (!instance) {
    return localError(401, "工作台会话已失效。");
  }
  if (request.initiatorOrigin !== studioOrigin) return localError(403, "请求来源无效。");
  if (quitting) return localError(503, "Harness 后端未连接。");
  if (url.pathname === "/api/studio/diagnostics" && request.method !== "GET") {
    return localError(405, "不支持此请求方法。");
  }
  if (request.method !== "POST") return proxyWorkspace(instance, request, url, token);
  if (installingUpdate) return localError(503, "正在安装更新。 / Installing an update.");
  const write = proxyWorkspace(instance, request, url, token);
  studioWrites.add(write);
  try {
    return await write;
  } finally {
    studioWrites.delete(write);
  }
}

async function proxyWorkspace(instance, request, url, token) {
  const headers = { "X-Harness-Token": token };
  const cursor = request.headers.get("Last-Event-ID");
  if (cursor !== null) headers["Last-Event-ID"] = cursor;
  let body;
  if (request.method === "POST") {
    body = await requestBody(request);
    if (!body) return localError(413, "请求内容过长。");
    if (url.pathname === "/api/studio/settings/test") body = await addProbeCredentials(instance, body);
    headers["Content-Type"] = "application/json";
    headers["Content-Length"] = String(body.length);
  } else if (request.method !== "GET") {
    return localError(405, "不支持此请求方法。");
  }

  if (request.method === "POST" && url.pathname === "/api/studio/settings") {
    return withBackendSettings(async () => {
      if (instance.token !== token || workspaces.get(instance.id) !== instance || quitting) {
        return localError(401, "工作台会话已失效。");
      }
      const signal = AbortSignal.timeout(10_000);
      const response = await forwardStudio(instance, url, request.method, headers, body, signal);
      if (!response.ok) return response;
      const update = body.length ? JSON.parse(body.toString("utf8")) : {};
      const llm = update.reset ? {} : update.llm ?? {};
      const nextBaseUrl = peer => update.reset ? normalizeBaseUrl(peer.envBaseUrl) :
        llm.base_url ? normalizeBaseUrl(llm.base_url) : peer.modelBaseUrl;
      const nextUrl = nextBaseUrl(instance);
      const oldEntry = await loadCredentials(nextUrl);
      if (llm.api_key || llm.api_keys?.length || llm.clear_api_key || llm.clear_api_keys) {
        const incoming = parseCredentials(llm);
        const entry = {
          api_key: llm.clear_api_key ? "" : incoming.api_key || oldEntry?.api_key || "",
          api_keys: llm.clear_api_keys ? [] : incoming.api_keys.length ? incoming.api_keys : oldEntry?.api_keys ?? [],
        };
        await storeCredentials(nextUrl, entry);
      }
      instance.modelBaseUrl = nextUrl;
      // Each backend caches its overrides. Apply the same validated update to every live instance.
      const failures = await Promise.all([...workspaces.values()].filter(peer =>
        peer !== instance && peer.status === "running").map(async peer => {
        let ok = false;
        try {
          const updated = await forwardStudio(peer, url, "POST", { ...headers, "X-Harness-Token": peer.token }, body, signal);
          ok = updated.ok;
          if (ok) peer.modelBaseUrl = nextBaseUrl(peer);
          await updated.body?.cancel();
        } catch {
          // A concurrently closed workspace no longer needs the update.
        }
        return !ok && workspaces.get(peer.id) === peer;
      }));
      try {
        await syncActiveCredentials();
      } catch {
        failures.push(true);
      }
      if (failures.some(Boolean)) {
        await response.body?.cancel().catch(() => {});
        return localError(502, "设置已保存，但无法同步到所有工作区。 / Settings saved, but some workspaces could not be updated.");
      }
      return response;
    });
  }
  if (instance.token !== token) return localError(401, "工作台会话已失效。");
  return forwardStudio(instance, url, request.method, headers, body, request.signal);
}

function forwardStudio(instance, url, method, headers, body, signal) {
  // The loopback server requires Content-Length and does not negotiate browser CORS.
  return new Promise(resolve => {
    const upstream = http.request(instance.apiBaseUrl + url.pathname + url.search, {
      method, headers, agent: false, signal,
    }, response => {
      const type = response.headers["content-type"]?.split(";")[0];
      if (!["application/json", "application/toml", "text/event-stream"].includes(type)) {
        response.destroy();
        resolve(localError(502, "Harness 后端响应格式无效。"));
        return;
      }
      resolve(new Response(Readable.toWeb(response), {
        status: response.statusCode,
        headers: {
          "Content-Type": type + "; charset=utf-8",
          "X-Content-Type-Options": "nosniff",
          "Cache-Control": "no-store",
          "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; sandbox",
        },
      }));
    });
    upstream.once("error", () => resolve(localError(502, "无法连接 Harness 后端。")));
    upstream.end(body);
  });
}

async function backendJson(instance, route, timeout) {
  if (!instance.apiBaseUrl || !instance.token) throw new Error("Harness backend unavailable");
  const response = await forwardStudio(instance, new URL(studioOrigin + "/api/studio/" + route), "GET",
    { "X-Harness-Token": instance.token }, undefined, AbortSignal.timeout(timeout));
  if (response.status !== 200 || !response.headers.get("Content-Type")?.startsWith("application/json")) {
    await response.body?.cancel();
    throw new Error("Invalid Harness backend response");
  }
  const limit = route === "diagnostics" ? 64 * 1024 : 2 * 1024 * 1024;
  const reader = response.body.getReader();
  const chunks = [];
  let bytes = 0;
  try {
    for (let next; !(next = await reader.read()).done;) {
      bytes += next.value.byteLength;
      if (bytes > limit) throw new Error("Invalid Harness backend response size");
      chunks.push(next.value);
    }
    return JSON.parse(Buffer.concat(chunks, bytes).toString("utf8"));
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

async function studioStatus(instance) {
  const status = await backendJson(instance, "status", 3000);
  if (!Number.isSafeInteger(status?.active_job_count) || status.active_job_count < 0) {
    throw new Error("Invalid Harness backend status");
  }
  return status;
}

async function previewDiagnostics() {
  const instances = [...workspaces.values()];
  const secrets = [app.getPath("userData"), os.homedir()];
  for (const entry of [...memoryCredentials.values(), ...instances.map(instance => instance.envCredentials)]) {
    if (entry) secrets.push(entry.api_key, ...entry.api_keys);
  }
  for (const instance of instances) secrets.push(instance.workspaceDir, instance.token);
  const rows = await Promise.all(instances.map(async instance => {
    const diagnostics = instance.status === "running" ? await backendJson(instance, "diagnostics", 1500).catch(() => null) : null;
    const { status, lastExitCode, lastExitSignal, lastErrorCode } = instance;
    return { status, lastExitCode, lastExitSignal, lastErrorCode, diagnostics };
  }));
  diagnosticsPreview = makePreview({ appVersion, platform: process.platform, update: updateController.getState(),
    workspaces: rows, stageTimings, secrets });
  return diagnosticsPreview;
}

async function exportDiagnostics() {
  const preview = diagnosticsPreview ?? await previewDiagnostics();
  const result = await dialog.showSaveDialog(window, {
    defaultPath: preview.suggestedFileName,
    filters: [{ name: "ZIP", extensions: ["zip"] }],
  });
  if (result.canceled || !result.filePath) return { saved: false, canceled: true, fileName: null, bytes: 0 };
  const output = /\.zip$/i.test(result.filePath) ? result.filePath : result.filePath + ".zip";
  const bytes = await writeDiagnostics(output, preview.files).catch(() => {
    throw new Error("无法保存诊断包。 / Could not save the diagnostics ZIP.");
  });
  return { saved: true, canceled: false, fileName: path.basename(output), bytes };
}

async function backupUpgradeData() {
  const directory = app.getPath("userData");
  const root = path.join(directory, "upgrade-backups");
  await fs.mkdir(root, { recursive: true, mode: 0o700 });
  const temporary = await fs.mkdtemp(path.join(root, ".pending-"));
  const name = `${appVersion}-${crypto.randomUUID()}`;
  const sources = ["history.sqlite", "history.sqlite-wal", "history.sqlite.bak",
    "budget.sqlite", "budget.sqlite-wal", reconciliationMarker].map(file => ({
    source: path.join(directory, file), file, mode: 0o600, required: false,
  }));
  // AppImage updates replace the running artifact. Keep a runnable copy for offline rollback.
  if (app.isPackaged && process.platform === "linux" && process.env.APPIMAGE) {
    sources.push({ source: process.env.APPIMAGE, file: "previous.AppImage", mode: 0o700, required: true });
  }
  try {
    // All backends have exited. Copy any remaining WAL with its database as one snapshot.
    for (const { source, file, mode, required } of sources) {
      const info = await fs.lstat(source).catch(error => {
        if (error.code === "ENOENT" && !required) return null;
        throw error;
      });
      if (!info) continue;
      if (!info.isFile() || info.nlink !== 1) throw new Error("Invalid upgrade backup source");
      const target = path.join(temporary, file);
      await fs.copyFile(source, target, constants.COPYFILE_EXCL | constants.COPYFILE_FICLONE);
      await fs.chmod(target, mode);
      const handle = await fs.open(target, "r+");
      try { await handle.sync(); } finally { await handle.close(); }
    }
    await syncDirectory(temporary);
    await fs.rename(temporary, path.join(root, name));
    await syncDirectory(root);
    return name;
  } finally {
    await fs.rm(temporary, { recursive: true, force: true });
  }
}

async function prepareUpdateInstall({ from, to }) {
  if (quitting || installingUpdate || changingWorkspace || workspaceCleanups.size) return { blockedReason: "workspace_busy" };
  installingUpdate = true;
  const stopped = [];
  let pendingSaved = false;
  let released = false;
  const recover = async () => {
    if (released) return;
    released = true;
    try {
      if (pendingSaved) await persistDesktopSettings({ pendingUpgrade: null }, { durable: true });
    } finally {
      installingUpdate = false;
      if (!quitting) await Promise.all(stopped.map(instance => recoverWorkspace(instance, true)));
    }
  };
  try {
    await Promise.all([settingsWrites, backendSettings, ...studioWrites]);
    if (quitting || [...workspaces.values()].some(instance => instance.status === "recovering")) {
      await recover();
      return { blockedReason: "workspace_busy" };
    }
    const instances = [...workspaces.values()].filter(instance => instance.status === "running");
    const statuses = await Promise.allSettled(instances.map(studioStatus));
    if (statuses.some(result => result.status === "fulfilled" && result.value.active_job_count !== 0)) {
      await recover();
      return { blockedReason: "active_jobs" };
    }
    if (window && !quitting && statuses.every(result => result.status === "fulfilled")) {
      const { response } = await dialog.showMessageBox(window, {
        type: "question", title: "安装更新 / Install update",
        message: "请先保存草稿。 / Save your drafts before installing the update.",
        buttons: ["取消 / Cancel", "安装并重启 / Install and restart"], defaultId: 0, cancelId: 0, noLink: true,
      });
      if (response !== 1) {
        await recover();
        return { blockedReason: "draft_confirmation_canceled" };
      }
    }
    if (quitting || statuses.some(result => result.status === "rejected") ||
        instances.some(instance => instance.status !== "running" || instance.stopping)) {
      await recover();
      return { blockedReason: "workspace_unavailable" };
    }
    for (const instance of instances) {
      stopped.push(instance);
      instance.status = "recovering";
      instance.token = instance.apiBaseUrl = null;
    }
    const results = await Promise.allSettled([...launched].map(instance => stopBackend(instance, { graceful: true })));
    if (results.some(result => result.status === "rejected") || quitting) throw new Error("Update shutdown failed");
    const backup = await backupUpgradeData();
    if (quitting) throw new Error("Update shutdown interrupted");
    await persistDesktopSettings({ pendingUpgrade: { from, to, backup }, lastInstalledVersion: from }, { durable: true });
    pendingSaved = true;
    return { recover };
  } catch (error) {
    await recover();
    throw error;
  }
}

async function requireReconciliation() {
  await writePrivateJson(path.join(app.getPath("userData"), reconciliationMarker), { required: true });
}

async function initializeUpdater() {
  const saved = await readSettings();
  const preferences = updatePreferences(saved);
  const unsupported = unsupportedReason({ isPackaged: app.isPackaged, platform: process.platform, appImage: process.env.APPIMAGE });
  const adapter = unsupported ? null : createElectronAdapter(require("electron-updater").autoUpdater,
    { nativeUpdater, platform: process.platform });
  updateController = createUpdater({ adapter, appVersion, preferences, unsupported,
    persistChannel: updateChannel => persistDesktopSettings({ updateChannel }),
    publish: state => sendMain("harness:update-state", state), prepareInstall: prepareUpdateInstall,
  });
  await persistDesktopSettings(preferences);
  if (!app.isPackaged) return;
  const pending = saved.pendingUpgrade;
  const last = saved.lastInstalledVersion;
  if (semver.valid(last) && semver.lt(appVersion, last)) {
    await requireReconciliation();
    updateController.setRecovery({ previousVersion: last, rollbackAvailable: true,
      migrationNotice: "rollback_reconciliation_required" });
    updateController.rejectRelease(last);
    await persistDesktopSettings({ lastInstalledVersion: appVersion, previousVersion: last,
      pendingUpgrade: null, rollbackFromVersion: last }, { durable: true });
  } else if (semver.valid(pending?.from) && semver.valid(pending?.to)) {
    updateController.setRecovery({ previousVersion: pending.from, rollbackAvailable: true,
      migrationNotice: appVersion === pending.from ? "upgrade_start_failed" : "upgrade_backup_preserved" });
    if (appVersion === pending.from) {
      updateController.rejectRelease(pending.to);
      if (pending.startupFailed !== true) {
        await requireReconciliation();
        await persistDesktopSettings({ pendingUpgrade: { ...pending, startupFailed: true } }, { durable: true });
      }
    }
  } else if (semver.valid(saved.previousVersion)) {
    updateController.setRecovery({ previousVersion: saved.previousVersion, rollbackAvailable: true });
    if (semver.valid(saved.rollbackFromVersion)) {
      updateController.rejectRelease(saved.rollbackFromVersion);
      try {
        await fs.lstat(path.join(app.getPath("userData"), reconciliationMarker));
        updateController.setRecovery({ migrationNotice: "rollback_reconciliation_required" });
      } catch (error) {
        if (error.code !== "ENOENT") throw error;
      }
    }
  }
}

async function checkUpdateStartup() {
  if (!app.isPackaged || !updateController) return;
  const saved = await readSettings();
  const pending = saved.pendingUpgrade;
  if (!semver.valid(pending?.to) || semver.lt(appVersion, pending.to)) {
    if (saved.lastInstalledVersion == null || (semver.valid(saved.lastInstalledVersion) &&
        semver.gt(appVersion, saved.lastInstalledVersion))) await persistDesktopSettings({ lastInstalledVersion: appVersion });
    return;
  }
  const instances = [...workspaces.values()];
  const statuses = await Promise.allSettled(instances.map(studioStatus));
  if (!instances.length && !saved.openWorkspaces?.length && await bundledBackendExecutable()) return;
  const historyUnavailable = statuses.some(result => result.status === "fulfilled" &&
    (result.value.history?.degraded || result.value.budget?.reconciliation_required));
  const expected = Array.isArray(saved.openWorkspaces) ? new Set(saved.openWorkspaces.slice(0, MAX_WORKSPACES)).size : 0;
  if (historyUnavailable) {
    await requireReconciliation();
    updateController.setRecovery({ migrationNotice: "migration_reconciliation_required" });
  } else if (!instances.length || instances.length < expected || statuses.some(result => result.status === "rejected")) {
    await requireReconciliation();
    updateController.setRecovery({ migrationNotice: "upgrade_start_failed" });
  } else {
    await persistDesktopSettings({ pendingUpgrade: null, lastInstalledVersion: appVersion,
      previousVersion: pending.from, rollbackFromVersion: null }, { durable: true });
  }
}

async function handleStudioRequest(request) {
  const url = new URL(request.url);
  if (url.protocol !== scheme + ":" || url.host !== "workbench") {
    return localError(404, "页面不存在。");
  }
  if (studioRoute.test(url.pathname)) {
    try {
      return await proxyStudio(request, url);
    } catch {
      return localError(502, "无法读取 Harness 后端响应。");
    }
  }
  if (request.method !== "GET" || !files.has(url.pathname)) return localError(404, "页面不存在。");
  const csp = [
    "default-src 'none'", "script-src 'self'", "style-src 'self'",
    "connect-src 'self'", "frame-src http://127.0.0.1:*",
    "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'",
  ].join("; ");
  return new Response(await fs.readFile(path.join(__dirname, "renderer", url.pathname.slice(1))), {
    headers: {
      "Content-Type": files.get(url.pathname),
      "Content-Security-Policy": csp,
      "X-Content-Type-Options": "nosniff",
      "Cache-Control": "no-store",
    },
  });
}

function previewUrl(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    if (url.protocol === "http:" || url.protocol === "https:") return url.href;
  } catch {
    // Ignore malformed destinations.
  }
  return null;
}

function browserState(id = activeWorkspaceId) {
  const page = previews.get(id);
  const contents = page?.view.webContents;
  return {
    workspaceId: id,
    url: page?.url ?? "",
    title: contents?.getTitle() ?? "",
    loading: contents?.isLoadingMainFrame() ?? false,
    canGoBack: contents?.navigationHistory.canGoBack() ?? false,
    canGoForward: contents?.navigationHistory.canGoForward() ?? false,
    error: page?.error ?? null,
  };
}

function sendBrowserState(id) {
  if (id === activeWorkspaceId && window && !window.isDestroyed()) {
    window.webContents.send("harness:browser-state", browserState(id));
  }
}

function openPreviewUrl(page, value) {
  const url = previewUrl(value);
  if (!url) {
    page.error = "browserInvalidUrl";
    sendBrowserState(page.id);
    return;
  }
  page.url = url;
  page.error = null;
  if (page.visible) page.view.setVisible(true);
  // did-fail-load reports main-frame failures. Superseded requests also reject.
  void page.view.webContents.loadURL(url).catch(() => {});
  sendBrowserState(page.id);
}

function createPreview(id) {
  const partition = "harness-browser-" + id;
  const previewSession = session.fromPartition(partition);
  if (!configuredPreviewSessions.has(previewSession)) {
    configuredPreviewSessions.add(previewSession);
    previewSession.setPermissionCheckHandler(() => false);
    previewSession.setPermissionRequestHandler((_contents, _permission, reply) => reply(false));
    previewSession.setDisplayMediaRequestHandler((_request, reply) => reply({}));
    previewSession.on("will-download", event => event.preventDefault());
  }
  const view = new WebContentsView({
    webPreferences: { partition, contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true },
  });
  view.setVisible(false);
  const page = { id, view, previewSession, attached: false, visible: false, url: "", error: null };
  const contents = view.webContents;
  const guard = event => {
    if (previewUrl(event.url)) return;
    event.preventDefault();
    if (event.isMainFrame !== false) {
      page.error = "browserBlocked";
      sendBrowserState(page.id);
    }
  };
  for (const event of ["will-navigate", "will-frame-navigate", "will-redirect"]) contents.on(event, guard);
  contents.setWindowOpenHandler(({ url }) => {
    if (page.visible && previewUrl(url)) openPreviewUrl(page, url);
    return { action: "deny" };
  });
  contents.on("did-start-navigation", event => {
    if (event.isMainFrame && !event.isSameDocument) {
      page.error = null;
      page.url = previewUrl(event.url) ?? page.url;
      sendBrowserState(page.id);
    }
  });
  function navigated(url) {
    page.url = previewUrl(url) ?? page.url;
    sendBrowserState(page.id);
  }
  contents.on("did-navigate", (_event, url) => navigated(url));
  contents.on("did-navigate-in-page", (_event, url, mainFrame) => {
    if (mainFrame) navigated(url);
  });
  contents.on("did-fail-load", (_event, code, _description, _url, mainFrame) => {
    if (mainFrame && code !== -3) {
      page.error = "browserLoadFailed";
      sendBrowserState(page.id);
    }
  });
  for (const event of ["did-start-loading", "did-stop-loading", "page-title-updated"]) {
    contents.on(event, () => sendBrowserState(page.id));
  }
  contents.on("render-process-gone", () => {
    page.error = "browserLoadFailed";
    sendBrowserState(page.id);
  });
  return page;
}

function hidePreview(page = previews.get(activeWorkspaceId)) {
  if (!page) return;
  page.view.setVisible(false);
  page.visible = false;
}

async function destroyPreview(id) {
  const page = previews.get(id);
  if (!page) return;
  previews.delete(id);
  hidePreview(page);
  if (page.attached && window && !window.isDestroyed()) window.contentView.removeChildView(page.view);
  page.view.webContents.close();
  await page.previewSession.clearStorageData();
}

function browserCommand(payload) {
  const id = payload?.workspaceId;
  const action = payload?.action;
  if (id !== activeWorkspaceId || quitting || !workspaces.has(id)) return browserState();
  if (action === "get-state") return browserState();
  if (action === "hide") {
    hidePreview();
    return browserState();
  }
  if (!["navigate", "back", "forward", "reload", "stop", "bounds"].includes(action)) {
    throw new Error("Invalid browser command");
  }
  let page = previews.get(id);
  if (action === "bounds") {
    const { x, y, width, height } = payload;
    if (![x, y, width, height].every(Number.isFinite) || width <= 0 || height <= 0) {
      hidePreview();
      return browserState();
    }
    const zoom = window.webContents.getZoomFactor();
    const [windowWidth, windowHeight] = window.getContentSize();
    const left = Math.max(0, Math.ceil(x * zoom));
    const top = Math.max(0, Math.ceil(y * zoom));
    const right = Math.min(windowWidth, Math.floor((x + width) * zoom));
    const bottom = Math.min(windowHeight, Math.floor((y + height) * zoom));
    if (right <= left || bottom <= top) {
      hidePreview();
      return browserState();
    }
    if (!page) {
      page = createPreview(id);
      previews.set(id, page);
    }
    if (!page.attached) {
      window.contentView.addChildView(page.view);
      page.attached = true;
    }
    page.view.setBounds({ x: left, y: top, width: right - left, height: bottom - top });
    page.view.setVisible(Boolean(page.url));
    page.visible = true;
  } else if (page?.visible) {
    const contents = page.view.webContents;
    const history = contents.navigationHistory;
    if (action === "navigate") openPreviewUrl(page, payload.url);
    if (action === "back" && history.canGoBack()) history.goBack();
    if (action === "forward" && history.canGoForward()) history.goForward();
    if (action === "reload" && page.url) {
      if (contents.isCrashed() || !previewUrl(contents.getURL())) openPreviewUrl(page, page.url);
      else contents.reload();
    }
    if (action === "stop") contents.stop();
  }
  return browserState();
}

function createWindow() {
  window = new BrowserWindow({
    width: 1400,
    height: 920,
    minWidth: 760,
    minHeight: 600,
    backgroundColor: "#0d0f12",
    ...(process.platform === "darwin" ? {
      titleBarStyle: "hiddenInset",
      trafficLightPosition: { x: 16, y: 15 },
    } : {}),
    icon: path.join(__dirname, "build", "icon.png"),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      webSecurity: true,
    },
  });

  function guardNavigation(event) {
    try {
      const url = new URL(event.url);
      if (event.isMainFrame === false && ["/dashboard", "/dashboard/"].includes(url.pathname) &&
          [...workspaces.values()].some(instance => instance.apiBaseUrl === url.origin)) return;
    } catch {
      // Opaque and malformed URLs are not destinations for the workbench.
    }
    event.preventDefault();
  }
  window.webContents.on("will-navigate", guardNavigation);
  window.webContents.on("will-frame-navigate", guardNavigation);
  window.webContents.on("will-redirect", guardNavigation);
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  window.on("close", event => {
    if (shutdownComplete) return;
    event.preventDefault();
    app.quit();
  });
  window.on("closed", () => { window = undefined; });
  return window.loadURL(studioUrl);
}

function registerIpc() {
  const handlers = {
    "get-session": async () => {
      if (workspaceCommit) await workspaceCommit;
      return currentSession();
    },
    "pick-directory": () => chooseDirectory(window),
    "pick-file": async () => {
      const result = await dialog.showOpenDialog(window, {
        properties: ["openFile"],
        filters: [{ name: "MCP JSON", extensions: ["json"] }],
      });
      return result.canceled ? null : result.filePaths[0];
    },
    "copy-text": value => {
      if (typeof value !== "string" || value.length > 256 * 1024) throw new Error("复制内容无效。");
      clipboard.writeText(value);
    },
    "set-workspace": directory => setWorkspace(directory, true),
    "trust-workspace": id => trustWorkspace(id),
    "select-workspace": id => selectWorkspace(id),
    "close-workspace": id => closeWorkspace(id),
    "restart-workspace": id => restartWorkspace(id),
    "get-update-state": () => updateController.getState(),
    "check-updates": () => updateController.check(),
    "set-update-channel": async channel => {
      await updateController.setChannel(channel);
      return updateController.check();
    },
    "install-update": () => updateController.install(),
    "preview-diagnostics": () => previewDiagnostics(),
    "export-diagnostics": () => exportDiagnostics(),
    "get-credentials-status": payload => credentialsOperation("status", payload),
    "save-credentials": payload => credentialsOperation("save", payload),
    "clear-credentials": payload => credentialsOperation("clear", payload),
    browser: browserCommand,
  };
  for (const [name, handler] of Object.entries(handlers)) {
    ipcMain.handle("harness:" + name, (event, value) => {
      if (!window || event.sender !== window.webContents ||
          event.senderFrame !== window.webContents.mainFrame || event.senderFrame.url !== studioUrl) {
        throw new Error("请求来源无效。");
      }
      return handler(value);
    });
  }
}

app.whenReady().then(async () => {
  protocol.handle(scheme, handleStudioRequest);
  session.defaultSession.setPermissionCheckHandler(() => false);
  session.defaultSession.setPermissionRequestHandler((_contents, _permission, reply) => reply(false));
  await initializeUpdater();
  registerIpc();
  await initializeWorkspace();
  await checkUpdateStartup();
  workspaceStartupComplete = true;
  if (!quitting) {
    await createWindow();
    if (updateController.getState().status !== "unsupported") {
      void updateController.check();
      interval(() => { if (!quitting) void updateController.check(); }, 6 * 60 * 60 * 1000).unref();
    }
  }
}).catch(() => {
  dialog.showErrorBox("无法打开工作台", "请重新启动 Coding Agent Harness。");
  app.quit();
});

app.on("window-all-closed", () => app.quit());
process.on("SIGTERM", () => app.quit());
app.on("before-quit", event => {
  if (shutdownComplete) return;
  event.preventDefault();
  if (quitting) return;
  quitting = true;
  void Promise.allSettled([
    settingsWrites, backendSettings, ...workspaceCleanups.values(),
    ...[...previews.keys()].map(destroyPreview), ...[...launched].map(stopBackend),
  ]).then(() => {
    memoryCredentials.clear();
    clearedCredentials.clear();
    shutdownComplete = true;
    app.quit();
  });
});
