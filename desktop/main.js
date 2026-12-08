"use strict";

const { app, BrowserWindow, clipboard, dialog, ipcMain, protocol, session } = require("electron");
const { execFile, spawn } = require("node:child_process");
const crypto = require("node:crypto");
const { constants } = require("node:fs");
const fs = require("node:fs/promises");
const http = require("node:http");
const path = require("node:path");
const { Readable } = require("node:stream");
const { setTimeout: delay } = require("node:timers/promises");
const { parseEnv } = require("node:util");

const scheme = "harness-studio";
const studioOrigin = scheme + "://workbench";
const studioUrl = studioOrigin + "/index.html";
const windows = process.platform === "win32";
const cliName = windows ? "coding-harness.exe" : "coding-harness";
const files = new Map([
  ["/index.html", "text/html; charset=utf-8"],
  ["/styles.css", "text/css; charset=utf-8"],
  ["/i18n.js", "text/javascript; charset=utf-8"],
  ["/app.js", "text/javascript; charset=utf-8"],
]);
const studioRoute = /^\/api\/studio\/(?:status|settings(?:\/test)?|solve\/(?:start|jobs(?:\/[a-f0-9]{32}(?:\/(?:events|cancel))?)?)|mcp\/(?:discover|config-example)|pool\/(?:status|gc))$/;
protocol.registerSchemesAsPrivileged([{
  scheme,
  privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true },
}]);

let window;
let backend;
let changingWorkspace = false;
let quitting = false;
let shutdownComplete = false;
const launched = new Set();

function settingsFile() {
  return path.join(app.getPath("userData"), "settings.json");
}

async function readSettings() {
  try {
    return JSON.parse(await fs.readFile(settingsFile(), "utf8")) ?? {};
  } catch {
    return {};
  }
}

async function saveWorkspace(workspaceDir, executable) {
  const file = settingsFile();
  const temporary = file + "." + crypto.randomUUID() + ".tmp";
  await fs.mkdir(path.dirname(file), { recursive: true });
  try {
    await fs.writeFile(temporary, JSON.stringify({ workspaceDir, executable }, null, 2) + "\n", {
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

async function findExecutable(workspaceDir, previousExecutable) {
  const pathEntries = (process.env.PATH ?? "").split(path.delimiter).filter(Boolean);
  const explicit = process.env.HARNESS_BIN?.trim();
  const pathKeys = explicit && path.basename(explicit) === explicit
    ? pathEntries.map(directory => path.join(directory, explicit))
    : [];
  const candidates = [
    explicit, ...pathKeys,
    path.join(workspaceDir, ".venv", windows ? "Scripts" : "bin", cliName),
    ...pathEntries.map(directory => path.join(directory, cliName)),
    previousExecutable,
  ];
  for (const candidate of candidates) {
    if (typeof candidate !== "string" || !candidate) continue;
    const absolute = path.resolve(candidate);
    try {
      if (!(await fs.stat(absolute)).isFile()) continue;
      await fs.access(absolute, constants.X_OK);
      // Keep the launcher path so Python retains its virtual environment.
      return absolute;
    } catch {
      // Try the next installation.
    }
  }
  return null;
}

async function backendEnvironment(workspaceDir, token) {
  const env = { ...process.env };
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

async function launchBackend(workspaceDir, executable) {
  const token = crypto.randomBytes(32).toString("hex");
  const env = await backendEnvironment(workspaceDir, token);
  if (quitting) throw new Error("工作台正在退出。");
  const child = spawn(executable, [
    "desktop", "serve", "--host", "127.0.0.1", "--port", "0",
    "--runs-dir", path.join(workspaceDir, "runs"), "--repo", workspaceDir,
    "--settings-file", path.join(app.getPath("userData"), "harness-config.json"),
    "--token-env", "HARNESS_DESKTOP_TOKEN", "--print-ready-json",
  ], { cwd: workspaceDir, env, detached: true, windowsHide: true, stdio: ["ignore", "pipe", "ignore"] });
  const instance = { child, token, workspaceDir, executable };
  launched.add(instance);
  child.on("error", () => {});
  child.stdout.on("error", () => {});
  instance.exited = new Promise(resolve => {
    child.once("close", () => {
      if (backend === instance) backend = undefined;
      resolve();
      if (!instance.stopping) void stopBackend(instance);
    });
  });
  try {
    instance.apiBaseUrl = (await handshake(child)).url;
    return instance;
  } catch (error) {
    await stopBackend(instance);
    throw error;
  }
}

function runProcessCommand(command, args, options = {}) {
  return new Promise(resolve => {
    execFile(command, args, { windowsHide: true, timeout: 500, ...options },
      (error, output) => resolve(error ? "" : output));
  });
}

async function descendants(pid) {
  const output = await runProcessCommand("ps", ["-ax", "-o", "pid=,ppid=,pgid="]);
  const rows = output.trim().split("\n").filter(Boolean)
    .map(line => line.trim().split(/\s+/).map(Number));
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

function signalGroup(group, signal) {
  try {
    process.kill(group, signal);
    return true;
  } catch (error) {
    return error.code !== "ESRCH";
  }
}

async function stopPosix(child) {
  const group = -child.pid;
  const separateGroups = await descendants(child.pid);
  const deadline = Date.now() + 2000;
  signalGroup(group, "SIGTERM");
  do {
    await delay(40);
    if (![group, ...separateGroups].some(id => signalGroup(id, 0))) return;
  } while (Date.now() < deadline);
  const remaining = new Set([group, ...separateGroups, ...await descendants(child.pid)]);
  for (const id of remaining) signalGroup(id, "SIGKILL");
}

function stopBackend(instance) {
  if (!instance) return Promise.resolve();
  if (instance.stopping) return instance.stopping;
  instance.stopping = (async () => {
    const { child, exited } = instance;
    if (child.pid && windows && child.exitCode === null && child.signalCode === null) {
      const args = ["/PID", String(child.pid), "/T"];
      void runProcessCommand("taskkill.exe", args);
      await Promise.race([exited, delay(2000)]);
      if (child.exitCode === null && child.signalCode === null) {
        await runProcessCommand("taskkill.exe", [...args, "/F"], { timeout: 2000 });
        if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
      }
    } else if (child.pid && !windows) {
      await stopPosix(child);
    }
    await exited;
  })().finally(() => launched.delete(instance));
  return instance.stopping;
}

function currentSession() {
  return {
    apiBaseUrl: backend?.apiBaseUrl ?? null,
    token: backend?.token ?? null,
    workspaceDir: backend?.workspaceDir ?? null,
    platform: process.platform,
  };
}

async function setWorkspace(directory, previousExecutable, persist) {
  if (changingWorkspace || quitting) throw new Error("工作区正在切换或退出。");
  changingWorkspace = true;
  let next;
  try {
    const workspaceDir = await resolveDirectory(directory);
    if (workspaceDir === backend?.workspaceDir) return currentSession();
    const executable = await findExecutable(workspaceDir, previousExecutable);
    if (!executable) throw new Error("找不到 coding-harness。请指定已安装 Harness 的仓库目录。");
    next = await launchBackend(workspaceDir, executable);
    if (persist) {
      try {
        await saveWorkspace(workspaceDir, executable);
      } catch {
        throw new Error("无法保存工作区设置。");
      }
    }
    const previous = backend;
    await stopBackend(previous);
    if (quitting || next.child.exitCode !== null || next.child.signalCode !== null) {
      throw new Error("Harness 后端已退出。");
    }
    backend = next;
    return currentSession();
  } catch (error) {
    if (next && next !== backend) await stopBackend(next);
    throw error;
  } finally {
    changingWorkspace = false;
  }
}

async function chooseDirectory(owner) {
  const options = { properties: ["openDirectory"] };
  if (backend) options.defaultPath = backend.workspaceDir;
  const result = owner ? await dialog.showOpenDialog(owner, options) : await dialog.showOpenDialog(options);
  return result.canceled ? null : result.filePaths[0];
}

async function initializeWorkspace() {
  const saved = await readSettings();
  const fromEnv = process.env.HARNESS_REPO?.trim();
  const developmentRepo = !app.isPackaged ? path.resolve(__dirname, "..") : null;
  // A directory chosen in the UI can be reused in a packaged installation.
  for (const directory of new Set([fromEnv, developmentRepo, saved.workspaceDir])) {
    if (!directory) continue;
    try {
      await setWorkspace(directory, directory === saved.workspaceDir ? saved.executable : null, false);
      return;
    } catch {
      if (quitting) return;
    }
  }
  const selected = await chooseDirectory();
  if (selected && !quitting) {
    try {
      await setWorkspace(selected, saved.executable, true);
    } catch {
      dialog.showErrorBox("Harness 后端不可用", "请检查所选目录和 coding-harness 安装，再从工作台重试。");
    }
  }
}

function localError(status, error) {
  return Response.json({ error }, { status, headers: { "Cache-Control": "no-store" } });
}

async function requestBody(request) {
  if (!request.body) return Buffer.alloc(0);
  const chunks = [];
  let length = 0;
  for await (const chunk of request.body) {
    length += chunk.byteLength;
    if (length > 256 * 1024) return null;
    chunks.push(chunk);
  }
  return Buffer.concat(chunks, length);
}

async function proxyStudio(request, url) {
  const instance = backend;
  if (!instance || quitting) return localError(503, "Harness 后端未连接。");
  if (request.initiatorOrigin && request.initiatorOrigin !== studioOrigin) {
    return localError(403, "请求来源无效。");
  }
  const token = request.headers.get("X-Harness-Token");
  if (!token || !/^[a-f0-9]{64}$/.test(token) ||
      !crypto.timingSafeEqual(Buffer.from(token), Buffer.from(instance.token))) {
    return localError(401, "工作台会话已失效。");
  }
  const headers = { "X-Harness-Token": token };
  const cursor = request.headers.get("Last-Event-ID");
  if (cursor !== null) headers["Last-Event-ID"] = cursor;
  let body;
  if (request.method === "POST") {
    body = await requestBody(request);
    if (!body) return localError(413, "请求内容过长。");
    headers["Content-Type"] = "application/json";
    headers["Content-Length"] = String(body.length);
  } else if (request.method !== "GET") {
    return localError(405, "不支持此请求方法。");
  }

  // The loopback server requires Content-Length and does not negotiate browser CORS.
  return new Promise(resolve => {
    const upstream = http.request(instance.apiBaseUrl + url.pathname + url.search, {
      method: request.method, headers, agent: false, signal: request.signal,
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
      if (backend && url.origin === backend.apiBaseUrl &&
          ["/dashboard", "/dashboard/"].includes(url.pathname)) return;
    } catch {
      // Opaque and malformed URLs are not destinations for the workbench.
    }
    event.preventDefault();
  }
  window.webContents.on("will-navigate", guardNavigation);
  window.webContents.on("will-frame-navigate", guardNavigation);
  window.webContents.on("will-redirect", guardNavigation);
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  window.on("closed", () => { window = undefined; });
  return window.loadURL(studioUrl);
}

function registerIpc() {
  const handlers = {
    "get-session": () => currentSession(),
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
    "set-workspace": directory => setWorkspace(directory, backend?.executable, true),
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
  registerIpc();
  await initializeWorkspace();
  if (!quitting) await createWindow();
}).catch(() => {
  dialog.showErrorBox("无法打开工作台", "请重新启动 Coding Agent Harness。");
  app.quit();
});

app.on("window-all-closed", () => app.quit());
app.on("before-quit", event => {
  if (shutdownComplete) return;
  event.preventDefault();
  if (quitting) return;
  quitting = true;
  void Promise.allSettled([...launched].map(stopBackend)).then(() => {
    shutdownComplete = true;
    app.quit();
  });
});
