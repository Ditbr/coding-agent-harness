import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { readFile, readdir, mkdtemp, rm, stat } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import test from "node:test";
import { runInNewContext } from "node:vm";
import { crc32, inflateSync } from "node:zlib";

const desktopDir = path.resolve(import.meta.dirname, "..");
const root = path.dirname(desktopDir);
const windows = process.platform === "win32";

function read(relative) {
  return readFile(path.join(desktopDir, relative), "utf8");
}

test("package declares the desktop entry points and macOS, Windows, and Linux targets", async () => {
  const manifest = JSON.parse(await read("package.json"));
  const lock = JSON.parse(await read("package-lock.json"));
  assert.equal(manifest.name, "coding-agent-harness-desktop");
  assert.equal(manifest.productName, "Coding Agent Harness");
  assert.equal(manifest.version, "1.3.0");
  assert.equal(manifest.main, "main.js");
  assert.deepEqual(manifest.scripts, {
    start: "electron .",
    test: "node --test test/*.test.mjs",
    "dist:dir": "electron-builder --dir",
    dist: "electron-builder",
  });
  assert.deepEqual(Object.keys(manifest.devDependencies).sort(), ["electron", "electron-builder"]);
  assert.deepEqual(lock.packages[""].devDependencies, manifest.devDependencies);
  assert.deepEqual(manifest.build.files, [
    "main.js", "preload.js", "renderer/**/*", "build/icon.png", "package.json",
  ]);
  assert.deepEqual(manifest.build.mac.target, ["dir", "dmg"]);
  assert.equal(manifest.build.mac.category, "public.app-category.developer-tools");
  assert.equal(manifest.build.mac.icon, "build/icon.png");
  assert.deepEqual(manifest.build.win.target, ["nsis"]);
  assert.deepEqual(manifest.build.linux.target, ["AppImage"]);
});

test("application icon is a complete 1024×1024 PNG with valid chunk checksums", async () => {
  const png = await readFile(path.join(desktopDir, "build", "icon.png"));
  assert.deepEqual(png.subarray(0, 8), Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]));
  const chunks = [];
  const image = [];
  for (let offset = 8; offset < png.length;) {
    assert.ok(offset + 12 <= png.length);
    const length = png.readUInt32BE(offset);
    const end = offset + length + 8;
    assert.ok(end + 4 <= png.length);
    const kind = png.toString("ascii", offset + 4, offset + 8);
    const data = png.subarray(offset + 8, end);
    assert.equal(png.readUInt32BE(end), crc32(png.subarray(offset + 4, end)), kind);
    chunks.push(kind);
    if (kind === "IHDR") {
      assert.equal(length, 13);
      assert.equal(data.readUInt32BE(0), 1024);
      assert.equal(data.readUInt32BE(4), 1024);
      assert.deepEqual([...data.subarray(8)], [8, 6, 0, 0, 0]);
    }
    if (kind === "IDAT") image.push(data);
    if (kind === "IEND") {
      assert.equal(length, 0);
      assert.equal(end + 4, png.length);
    }
    offset = end + 4;
  }
  assert.equal(chunks[0], "IHDR");
  assert.equal(chunks.at(-1), "IEND");
  assert.ok(image.length);
  const pixels = inflateSync(Buffer.concat(image));
  const stride = 1 + 1024 * 4;
  assert.equal(pixels.length, 1024 * stride);
  for (let row = 0; row < 1024; row++) assert.ok(pixels[row * stride] <= 4);
});

test("renderer uses a restrictive CSP and the preload exposes only approved IPC", async () => {
  const [main, preload, markup, renderer] = await Promise.all([
    read("main.js"), read("preload.js"), read("renderer/index.html"), read("renderer/app.js"),
  ]);
  assert.doesNotMatch(renderer, /innerHTML/);
  assert.doesNotMatch(main, /\/(?:Users|home)\/[^/'"\s]+|[a-z]:\\+Users\\+[^\\'"\s]+/i);
  assert.match(main, /contextIsolation:\s*true/);
  assert.match(main, /sandbox:\s*true/);
  assert.match(main, /nodeIntegration:\s*false/);
  assert.match(main, /webSecurity:\s*true/);
  assert.match(main, /setWindowOpenHandler\(\(\)\s*=>\s*\(\{\s*action:\s*"deny"/);
  assert.match(main, /"will-navigate"/);
  assert.match(markup, /Content-Security-Policy/);
  assert.match(markup, /script-src 'self'/);
  assert.doesNotMatch(markup, /unsafe-inline|https?:\/\/(?!127\.0\.0\.1)/);
  assert.match(preload, /contextBridge\.exposeInMainWorld\("harnessDesktop"/);
  const exposed = [...preload.matchAll(/ipcRenderer\.invoke\("(harness:[\w-]+)"/g)].map(match => match[1]);
  assert.deepEqual(exposed, [
    "harness:get-session", "harness:pick-directory", "harness:pick-file",
    "harness:copy-text", "harness:set-workspace",
  ]);
});

test("all renderer scripts construct DOM without HTML injection or dynamic execution", async () => {
  const scripts = (await readdir(path.join(desktopDir, "renderer"))).filter(file => file.endsWith(".js"));
  assert.ok(scripts.includes("i18n.js") && scripts.includes("app.js"));
  for (const file of scripts) {
    assert.doesNotMatch(await read("renderer/" + file), /\b(?:innerHTML|outerHTML|insertAdjacentHTML|eval)\b|\bnew\s+Function\b/, file);
  }
});

function i18nContext(source, language, storage = new Map()) {
  const targets = [];
  const document = {
    documentElement: { lang: "" },
    querySelectorAll: selector => targets.filter(node => node.matches(selector)),
  };
  const window = {};
  runInNewContext(source, {
    window, document, navigator: { language },
    localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
  });
  return { i18n: window.HarnessI18n, document, targets };
}

test("both dictionaries have identical nonempty keys and interpolation parameters", async () => {
  const source = await read("renderer/i18n.js");
  const { i18n } = i18nContext(source, "zh-TW");
  const { "zh-CN": chinese, en: english } = i18n.dictionaries;
  assert.deepEqual(Object.keys(chinese).sort(), Object.keys(english).sort());
  const parameters = text => [...text.matchAll(/\{\w+\}/g)].map(match => match[0]).sort();
  for (const key of Object.keys(chinese)) {
    for (const table of [chinese, english]) assert.ok(typeof table[key] === "string" && table[key].trim(), key);
    assert.deepEqual(parameters(chinese[key]), parameters(english[key]), key);
  }
  assert.equal(i18n.getLang(), "zh-CN");
  assert.equal(i18n.t("stepNumber", { step: 4 }), "第 4 步");
  i18n.setLang("en");
  assert.equal(i18n.t("stepNumber", { step: 4 }), "Step 4");
  assert.equal(i18n.setLang("unsupported"), "en");
});

test("all HTML localization attributes resolve offline and switch in place", async () => {
  const [source, html, app] = await Promise.all([
    read("renderer/i18n.js"), read("renderer/index.html"), read("renderer/app.js"),
  ]);
  assert.ok(html.indexOf('src="./i18n.js"') < html.indexOf('src="./app.js"'));
  const storage = new Map();
  const { i18n, document, targets } = i18nContext(source, "en-US", storage);
  const attributes = [...html.matchAll(/\b(data-i18n(?:-placeholder|-title|-aria)?|data-example)="([^"]+)"/g)];
  const fields = app.slice(app.indexOf("const settingsGroups"), app.indexOf("const settingsInputs"));
  const keys = [
    ...attributes.map(([, , key]) => key),
    ...[...app.matchAll(/\bt\("([\w]+)"/g)].map(([, key]) => key),
    ...[...fields.matchAll(/\["(\w+)", "(?:number|text|checkbox|select|url)"/g)].map(([, key]) => key),
  ];
  assert.ok(attributes.length > 80);
  for (const key of keys) {
    for (const dictionary of Object.values(i18n.dictionaries)) assert.ok(Object.hasOwn(dictionary, key), key);
  }
  for (const [name, output] of [["data-i18n", "textContent"], ["data-i18n-placeholder", "placeholder"],
    ["data-i18n-title", "title"], ["data-i18n-aria", "aria-label"]]) {
    const key = attributes.find(([, attr]) => attr === name)?.[2];
    assert.ok(key, name);
    const node = {
      matches: selector => selector === "[" + name + "]", getAttribute: () => key,
      setAttribute(attribute, value) { this[attribute] = value; },
    };
    targets.push(node);
    for (const lang of ["en", "zh-CN"]) {
      i18n.setLang(lang);
      i18n.applyDomTranslations();
      assert.equal(document.documentElement.lang, lang);
      assert.equal(node[output], i18n.dictionaries[lang][key]);
    }
  }
  assert.equal(i18nContext(source, "en-US", storage).i18n.getLang(), "zh-CN");
});

test("Solve process controls and Dashboard language sync work offline", async () => {
  const [source, renderer] = await Promise.all([read("renderer/i18n.js"), read("renderer/app.js")]);
  const { i18n } = i18nContext(source, "zh-CN");
  const nodes = new Map();
  const posts = [];
  const element = (tag = "") => ({
    tag,
    children: [],
    dataset: {},
    attributes: new Map(),
    classList: { toggle() {} },
    listeners: new Map(),
    open: false,
    hidden: false,
    append(...children) { this.children.push(...children); },
    replaceChildren(...children) { this.children = children; },
    addEventListener(type, listener) { this.listeners.set(type, listener); },
    setAttribute(name, value) { this.attributes.set(name, value); },
    querySelector(tag) { return this.children.find(child => child.tag === tag); },
    querySelectorAll() { return []; },
    focus() {},
  });
  const byId = id => {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  };
  const frame = byId("dashboard-frame");
  frame.contentWindow = { postMessage: (data, origin) => posts.push({ ...data, origin }) };
  const context = {
    window: { HarnessI18n: i18n },
    document: {
      getElementById: byId, querySelectorAll: () => [], createElement: tag => element(tag),
      createTextNode: text => ({ textContent: text }),
    },
    AbortController, URL, URLSearchParams, clearTimeout,
  };
  // Exercise the renderer without issuing startup API requests or mounting unrelated panels.
  const fixture = runInNewContext(renderer.slice(0, renderer.indexOf("\nbuildSettings();")) + `
    renderWorkspace = renderThreadHeader = renderHistory = renderKeyHints = renderProbe =
      updateGateway = syncComposer = renderPool = renderGc = selectTab = setPatch =
      scheduleSnapshot = followThread = () => {};
    bindStepControls();
    session = { apiBaseUrl: "http://127.0.0.1:49152" };
    ({
      changeLanguage, openDashboard, syncDashboardLanguage,
      selectThread: job_id => selectThread({job_id, status: "success"}),
      append: event => appendEvent(thread, event),
    });
  `, context);

  fixture.selectThread("fixture-first");
  fixture.append({ step: 1, event_type: "action", payload: { tool: "fixture_read", call_id: "fixture-call" } });
  fixture.append({ step: 2, event_type: "llm_response", payload: { content: "synthetic reasoning" } });
  const log = byId("events");
  const [first, second] = log.children.slice(1);
  assert.equal(byId("steps-count").textContent, "执行过程 · 2 步");
  assert.equal(first.open, false);
  assert.equal(second.open, false);
  const hide = first.querySelector("summary").querySelector("button");
  assert.equal(hide.attributes.get("aria-label"), "隐藏此步");
  assert.equal(hide.title, "隐藏此步");
  const click = id => byId(id).listeners.get("click")();
  click("toggle-steps-expand");
  assert.ok(first.open && second.open);
  click("toggle-steps-expand");
  assert.ok(!first.open && !second.open);

  const handled = [];
  hide.listeners.get("click")({
    preventDefault: () => handled.push("default"),
    stopPropagation: () => handled.push("propagation"),
  });
  assert.deepEqual(handled, ["default", "propagation"]);
  fixture.append({ step: 1, event_type: "observation", payload: {
    tool: "fixture_read", call_id: "fixture-call", status: "error", content: "synthetic output",
  } });
  assert.equal(first.hidden, true);
  assert.equal(first.open, false);
  assert.equal(first.dataset.tone, "bad");
  assert.equal(Boolean(second.hidden), false);
  assert.equal(byId("hidden-steps-count").textContent, "已隐藏 1 步");
  assert.equal(byId("restore-hidden-steps").hidden, false);
  click("toggle-steps-visibility");
  assert.equal(log.hidden, true);
  assert.equal(byId("thread-summary").hidden, false);
  assert.equal(byId("toggle-steps-visibility").textContent, "展开过程");
  click("toggle-steps-visibility");
  assert.equal(log.hidden, false);
  assert.equal(first.hidden, true);

  fixture.openDashboard();
  const url = new URL(frame.src);
  assert.equal(url.pathname, "/dashboard");
  assert.equal(url.searchParams.get("lang"), "zh-CN");
  assert.equal(url.searchParams.get("theme"), "dark");
  fixture.changeLanguage("en");
  assert.equal(byId("steps-count").textContent, "Execution steps · 2");
  assert.equal(byId("hidden-steps-count").textContent, "Hidden steps · 1");
  assert.equal(frame.src, url.href);
  assert.deepEqual(posts, [{ type: "harness:set-lang", lang: "en", origin: url.origin }]);
  fixture.syncDashboardLanguage();
  assert.deepEqual(posts.at(-1), posts[0]);
  fixture.openDashboard();
  assert.equal(frame.src, url.href);
  fixture.openDashboard(true);
  assert.equal(new URL(frame.src).searchParams.get("lang"), "en");

  click("restore-hidden-steps");
  assert.equal(first.hidden, false);
  assert.equal(byId("restore-hidden-steps").hidden, true);
  hide.listeners.get("click")({ preventDefault() {}, stopPropagation() {} });
  click("toggle-steps-visibility");
  fixture.selectThread("fixture-second");
  assert.equal(log.hidden, false);
  assert.equal(byId("steps-count").textContent, "Execution steps · 0");
  assert.equal(byId("hidden-steps-count").hidden, true);
});

test("Studio proxy allows only declared APIs and serves translations alongside the renderer", async () => {
  const main = await read("main.js");
  const literal = main.match(/^const studioRoute = (\/.*\/);$/m)?.[1];
  assert.ok(literal);
  const route = runInNewContext(literal);
  const id = "ab".repeat(16);
  for (const allowed of ["status", "settings", "settings/test", "solve/start", "solve/jobs", "solve/jobs/" + id,
    "solve/jobs/" + id + "/events", "solve/jobs/" + id + "/cancel", "mcp/discover", "mcp/config-example", "pool/status", "pool/gc"]) {
    assert.ok(route.test("/api/studio/" + allowed), allowed);
  }
  for (const denied of ["settings/", "settings/reset", "settings/test/extra", "settings%2ftest", "solve/jobs/", "solve/jobs/cancel",
    "solve/jobs/" + id.toUpperCase(), "solve/jobs/" + id + "/extra", "solve/jobs/" + id.slice(1), "../settings", "pool/unknown"]) {
    assert.equal(route.test("/api/studio/" + denied), false, denied);
  }
  assert.match(main, /\["\/i18n\.js", "text\/javascript; charset=utf-8"\]/);
  const launch = main.slice(main.indexOf("async function launchBackend("), main.indexOf("function runProcessCommand("));
  assert.match(launch, /"--settings-file",\s*path\.join\(app\.getPath\("userData"\), "harness-config\.json"\)/);
  assert.match(main, /titleBarStyle: "hiddenInset"/);
  assert.match(main, /platform: process\.platform/);
});

function readyLine(child) {
  return new Promise((resolve, reject) => {
    let buffer = "";
    const timeout = setTimeout(() => finish(new Error("Backend startup timed out")), 8000);
    function exited(code, signal) {
      finish(new Error("Backend exited before its handshake (" + (signal ?? code) + ")"));
    }
    function finish(error, ready) {
      clearTimeout(timeout);
      child.stdout.off("data", receive);
      child.off("error", finish);
      child.off("exit", exited);
      child.stdout.resume();
      if (error) reject(error);
      else resolve(ready);
    }
    function receive(chunk) {
      buffer += chunk;
      const newline = buffer.indexOf("\n");
      if (newline < 0) return;
      try {
        finish(null, JSON.parse(buffer.slice(0, newline)));
      } catch {
        finish(new Error("Backend returned an invalid handshake"));
      }
    }
    child.stdout.setEncoding("utf8").on("data", receive);
    child.once("error", finish);
    child.once("exit", exited);
  });
}

function groupExists(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    if (error.code !== "ESRCH") throw error;
    return false;
  }
}

test("real Harness handshake, token enforcement, Dashboard, and SIGTERM cleanup", { timeout: 15000 }, async () => {
  const workspace = await mkdtemp(path.join(tmpdir(), "harness-desktop-test-"));
  const settingsFile = path.join(workspace, "app-data", "harness-config.json");
  const executable = windows
    ? path.join(root, ".venv", "Scripts", "coding-harness.exe")
    : path.join(root, ".venv", "bin", "coding-harness");
  const token = randomBytes(32).toString("hex");
  const env = Object.fromEntries(Object.entries(process.env).filter(([name]) =>
    !/^(?:LLM_|HARNESS_|SANDBOX_|DOCKER_CONTEXT$)/i.test(name)));
  const child = spawn(executable, [
    "desktop", "serve", "--host", "127.0.0.1", "--port", "0",
    "--repo", workspace, "--runs-dir", path.join(workspace, "runs"),
    "--settings-file", settingsFile,
    "--token-env", "HARNESS_DESKTOP_TOKEN", "--print-ready-json",
  ], {
    cwd: workspace, detached: true, windowsHide: true, stdio: ["ignore", "pipe", "ignore"],
    env: { ...env, HARNESS_DESKTOP_TOKEN: token },
  });
  const closed = new Promise(resolve => child.once("close", (code, signal) => resolve({ code, signal })));
  const processGroup = windows ? child.pid : -child.pid;
  try {
    const handshake = await readyLine(child);
    assert.equal(handshake.host, "127.0.0.1");
    assert.ok(Number.isInteger(handshake.port) && handshake.port > 0 && handshake.port <= 65535);
    assert.ok(Number.isSafeInteger(handshake.pid) && handshake.pid > 0);
    if (!windows) assert.equal(handshake.pid, child.pid);
    assert.equal(handshake.url, "http://127.0.0.1:" + handshake.port);
    assert.equal(Object.values(handshake).includes(token), false);

    const headers = { "X-Harness-Token": token };
    const get = (route, options) => fetch(handshake.url + route, {
      signal: AbortSignal.timeout(3000), ...options,
    });
    const anonymous = await get("/api/studio/status");
    assert.equal(anonymous.status, 401);
    await anonymous.body.cancel();
    const status = await get("/api/studio/status", { headers });
    assert.equal(status.status, 200);
    const details = await status.json();
    assert.equal(details.active_job, null);
    assert.equal(typeof details.version, "string");

    const settings = await get("/api/studio/settings", { headers });
    assert.equal(settings.status, 200);
    const original = await settings.json();
    assert.equal(original.llm.api_key_configured, false);
    const post = (route, data) => get("/api/studio/" + route, {
      headers: { ...headers, "Content-Type": "application/json" }, method: "POST", body: JSON.stringify(data),
    });
    const model = "fixture-model";
    const secret = "synthetic-fixture-secret";
    const saved = await post("settings", { llm: { model, api_key: secret }, harness: { max_steps: 3 } });
    assert.equal(saved.status, 200);
    const snapshot = await saved.json();
    assert.equal(snapshot.llm.model, model);
    assert.equal(snapshot.llm.api_key_configured, true);
    assert.equal(snapshot.harness.max_steps, 3);
    assert.equal(JSON.stringify(snapshot).includes(secret), false);
    if (!windows) assert.equal((await stat(settingsFile)).mode & 0o777, 0o600);

    const gateway = createServer((request, response) => {
      const valid = request.url === "/v1/models" && request.headers.authorization === "Bearer " + secret;
      response.writeHead(valid ? 200 : 401, { "Content-Type": "application/json" });
      response.end(JSON.stringify({ data: [{ id: model }] }));
    });
    await new Promise((resolve, reject) => {
      gateway.once("error", reject);
      gateway.listen(0, "127.0.0.1", resolve);
    });
    try {
      const tested = await post("settings/test", { base_url: "http://127.0.0.1:" + gateway.address().port + "/v1" });
      assert.equal(tested.status, 200);
      const result = await tested.json();
      assert.equal(result.ok, true);
      assert.equal(result.status_code, 200);
      assert.equal(result.model_found, true);
      assert.ok(Number.isInteger(result.latency_ms));
      assert.equal(JSON.stringify(result).includes(secret), false);
    } finally {
      await new Promise(resolve => gateway.close(resolve));
    }

    const history = await get("/api/studio/solve/jobs", { headers });
    assert.equal(history.status, 200);
    assert.deepEqual(await history.json(), { jobs: [] });
    const rejectedProbe = await post("settings/test", { base_url: "file:///fixture" });
    assert.equal(rejectedProbe.status, 400);
    await rejectedProbe.body.cancel();
    const reset = await post("settings", { reset: true });
    assert.equal(reset.status, 200);
    assert.deepEqual(await reset.json(), original);

    const dashboard = await get("/dashboard", { headers });
    assert.equal(dashboard.status, 200);
    assert.match(await dashboard.text(), /Overview[\s\S]*Compare[\s\S]*Replay/i);

    process.kill(windows ? handshake.pid : processGroup, "SIGTERM");
    const exit = await Promise.race([closed, delay(3000, null, { ref: false })]);
    assert.ok(exit, "Backend must terminate after SIGTERM");
    if (!windows) assert.deepEqual(exit, { code: 0, signal: null });
    assert.equal(groupExists(child.pid), false, "Backend PID must be gone");
    assert.equal(groupExists(handshake.pid), false, "Python listener PID must be gone");
    assert.equal(groupExists(processGroup), false, "Backend process group must be gone");
    await assert.rejects(get("/api/studio/status", { headers }), TypeError);
  } finally {
    if (processGroup && groupExists(processGroup)) process.kill(processGroup, "SIGKILL");
    await closed;
    await rm(workspace, { recursive: true, force: true });
  }
});
