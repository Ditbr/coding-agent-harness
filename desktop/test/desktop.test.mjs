import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createHash, randomBytes, webcrypto } from "node:crypto";
import { EventEmitter } from "node:events";
import { chmod, readFile, readdir, mkdtemp, rm, stat, mkdir, writeFile, realpath, rename, symlink } from "node:fs/promises";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import test from "node:test";
import { runInNewContext } from "node:vm";
import { crc32, inflateRawSync, inflateSync } from "node:zlib";
import { DOMParser } from "@xmldom/xmldom";

const desktopDir = path.resolve(import.meta.dirname, "..");
const root = path.dirname(desktopDir);
const windows = process.platform === "win32";
const requireMain = createRequire(path.join(desktopDir, "main.js"));

function read(relative) {
  return readFile(path.join(desktopDir, relative), "utf8");
}

test("package declares the desktop entry points and macOS, Windows, and Linux targets", async () => {
  const manifest = JSON.parse(await read("package.json"));
  const lock = JSON.parse(await read("package-lock.json"));
  assert.equal(manifest.name, "coding-agent-harness-desktop");
  assert.equal(manifest.productName, "Coding Agent Harness");
  assert.ok(requireMain("semver").valid(manifest.version));
  assert.equal(lock.packages[""].version, manifest.version);
  assert.equal(manifest.license, "MIT");
  assert.equal(lock.packages[""].license, manifest.license);
  assert.deepEqual(manifest.repository, {
    type: "git",
    url: "https://github.com/Ditbr/coding-agent-harness.git",
  });
  assert.equal(manifest.main, "main.js");
  assert.deepEqual(manifest.scripts, {
    start: "electron .",
    test: "node --test test/*.test.mjs",
    "dist:dir": "electron-builder --dir",
    dist: "electron-builder",
  });
  assert.deepEqual(Object.keys(manifest.devDependencies).sort(), ["electron", "electron-builder"]);
  assert.deepEqual(lock.packages[""].devDependencies, manifest.devDependencies);
  assert.deepEqual(lock.packages[""].dependencies, manifest.dependencies);
  assert.ok(manifest.dependencies["electron-updater"]);
  assert.deepEqual(manifest.build.files, [
    "main.js", "preload.js", "updater.js", "diagnostics.js", "renderer/**/*", "build/icon.png", "package.json",
  ]);
  assert.deepEqual(manifest.build.extraResources, [
    { from: "build/backend", to: "backend" },
    { from: "../THIRD_PARTY_NOTICES.txt", to: "THIRD_PARTY_NOTICES.txt" },
    { from: "../docs/privacy-policy.md", to: "PRIVACY_POLICY.md" },
  ]);
  for (const { from } of manifest.build.extraResources.slice(1)) {
    assert.ok((await read(from)).trim(), `${from} must contain the bundled notice`);
  }
  assert.equal(manifest.build.artifactName, "Coding-Agent-Harness-${version}-${arch}.${ext}");
  assert.deepEqual(manifest.build.dmg, { sign: true, writeUpdateInfo: false });
  assert.deepEqual(manifest.build.mac.target, ["dir", "dmg", "zip"]);
  assert.deepEqual(manifest.build.publish, [{
    provider: "github", owner: "Ditbr", repo: "coding-agent-harness", releaseType: "release",
  }]);
  assert.equal(manifest.build.mac.category, "public.app-category.developer-tools");
  assert.equal(manifest.build.mac.icon, "build/icon.png");
  assert.deepEqual(manifest.build.win.target, ["nsis"]);
  assert.equal(manifest.build.win.icon, "build/icon.png");
});

test("macOS signing applies only the required Hardened Runtime entitlements", async () => {
  const { build: { mac } } = JSON.parse(await read("package.json"));
  assert.equal(mac.hardenedRuntime, true);
  assert.equal(mac.gatekeeperAssess, false);
  assert.equal(mac.forceCodeSigning, true);
  assert.equal(mac.entitlements, "build/entitlements.mac.plist");
  assert.equal(mac.entitlementsInherit, mac.entitlements);

  const parser = new DOMParser({ errorHandler: message => assert.fail(message) });
  const document = parser.parseFromString(await read(mac.entitlements), "application/xml");
  assert.equal(document.doctype?.name, "plist");
  const plist = document.documentElement;
  assert.equal(plist.tagName, "plist");
  assert.equal(plist.getAttribute("version"), "1.0");
  const elements = node => Array.from(node.childNodes).filter(child => child.nodeType === 1);
  const [dict, ...extra] = elements(plist);
  assert.equal(extra.length, 0);
  assert.equal(dict.tagName, "dict");
  assert.deepEqual(elements(dict).map(node => [node.tagName, node.textContent]), [
    ["key", "com.apple.security.cs.allow-jit"], ["true", ""],
    ["key", "com.apple.security.cs.allow-unsigned-executable-memory"], ["true", ""],
    ["key", "com.apple.security.cs.disable-library-validation"], ["true", ""],
  ]);
});

test("Linux packages have Debian metadata and NSIS allows choosing the install directory", async () => {
  const { build, description, homepage } = JSON.parse(await read("package.json"));
  assert.ok(description.trim());
  assert.equal(new URL(homepage).protocol, "https:");
  assert.deepEqual(build.linux.target, ["AppImage", "deb"]);
  assert.equal(build.linux.icon, "build/icon.png");
  assert.equal(build.linux.category, "Development");
  assert.equal(build.linux.maintainer, "Coding Agent Harness Maintainers <noreply@codingharness.dev>");
  assert.equal(build.win.forceCodeSigning, true);
  assert.deepEqual(build.nsis, { oneClick: false, allowToChangeInstallationDirectory: true });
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
  assert.doesNotMatch(renderer, /innerHTML|outerHTML|insertAdjacentHTML|window\.prompt/);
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
  assert.match(preload, /process\.isMainFrame && location\.href === "harness-studio:\/\/workbench\/index\.html"/);
  assert.match(preload, /ipcRenderer\.on\("harness:browser-state", receive\)/);
  assert.match(preload, /ipcRenderer\.removeListener\("harness:browser-state", receive\)/);
  for (const channel of ["session-changed", "update-state"]) {
    assert.ok(preload.includes(`ipcRenderer.on("harness:${channel}", receive)`));
    assert.ok(preload.includes(`ipcRenderer.removeListener("harness:${channel}", receive)`));
  }
  assert.match(main, /event\.sender !== window\.webContents/);
  assert.match(main, /event\.senderFrame !== window\.webContents\.mainFrame \|\| event\.senderFrame\.url !== studioUrl/);
  assert.match(preload, /contextBridge\.exposeInMainWorld\("harnessDesktop"/);
  const exposed = [...preload.matchAll(/ipcRenderer\.invoke\("(harness:[\w-]+)"/g)].map(match => match[1]);
  assert.deepEqual(exposed, [
    "harness:get-session", "harness:pick-directory", "harness:pick-file",
    "harness:copy-text", "harness:set-workspace", "harness:trust-workspace", "harness:select-workspace", "harness:close-workspace",
    "harness:restart-workspace", "harness:get-update-state", "harness:check-updates", "harness:set-update-channel",
    "harness:install-update", "harness:preview-diagnostics", "harness:export-diagnostics",
    "harness:get-credentials-status", "harness:save-credentials", "harness:clear-credentials", "harness:browser",
  ]);
});

test("all renderer scripts construct DOM without HTML injection or dynamic execution", async () => {
  const scripts = (await readdir(path.join(desktopDir, "renderer"))).filter(file => file.endsWith(".js"));
  assert.ok(scripts.includes("i18n.js") && scripts.includes("app.js"));
  for (const file of scripts) {
    assert.doesNotMatch(await read("renderer/" + file), /\b(?:innerHTML|outerHTML|insertAdjacentHTML|eval)\b|\bnew\s+Function\b|\bprompt\s*\(/, file);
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
  for (const key of ["theme", "appearance", "appearanceHelp", "themeObsidian", "themeSlate",
    "themeForest", "themeViolet", "themePaper"]) {
    assert.ok(chinese[key]?.trim() && english[key]?.trim(), key);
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

const themePalettes = [
  ["obsidian", "#0d0f12", "#d97757"], ["slate", "#0b0f17", "#5b9cff"],
  ["forest", "#0a100e", "#34d399"], ["violet", "#0e0c15", "#a78bfa"],
  ["paper", "#f6f4ef", "#c85e3a"],
];

test("Dashboard accepts whitelisted parent themes and redraws the active charts", async () => {
  const html = await readFile(path.join(root, "src/harness/dashboard/assets/index.html"), "utf8");
  const script = html.match(/<script>([\s\S]*?)<\/script>/)?.[1];
  assert.ok(script?.includes("\nstart();"));
  function dashboard(search = "") {
    const nodes = new Map();
    const calls = [];
    const listeners = new Map();
    const parent = {};
    const location = { search, origin: "http://127.0.0.1:49152" };
    const documentElement = { dataset: {} };
    const getElementById = id => {
      if (id === "dashboard-static-data") return null;
      if (!nodes.has(id)) nodes.set(id, {
        value: "", hidden: id !== "startup", querySelectorAll: () => [], addEventListener() {},
      });
      return nodes.get(id);
    };
    const state = runInNewContext(script.replace("\nstart();", `
      renderOverviewCharts = runs => record("overview", runs.map(run => run.run_id).join(","));
      renderReplayChart = () => record("replay");
      state;
    `), {
      window: { parent, location, addEventListener: (name, handler) => listeners.set(name, handler) },
      document: { documentElement, getElementById, querySelectorAll: () => [], addEventListener() {} },
      navigator: { language: "en" }, location, URLSearchParams,
      record: (...args) => calls.push(args),
    });
    const send = (theme, source = parent, type = "harness:set-theme", origin = "harness-studio://workbench") =>
      listeners.get("message")({ source, origin, data: { type, theme } });
    return { state, documentElement, send, calls, getElementById };
  }
  assert.equal(dashboard().documentElement.dataset.theme, undefined);
  assert.equal(dashboard("?theme=unknown").documentElement.dataset.theme, undefined);
  for (const id of ["dark", ...themePalettes.map(([theme]) => theme)]) {
    assert.equal(dashboard("?theme=" + id).documentElement.dataset.theme, id);
  }
  const { state, documentElement, send, calls, getElementById } = dashboard("?theme=slate");
  state.runs = [{ run_id: "included", group: "fixture" }, { run_id: "excluded", group: "other" }];
  state.selected = new Set(["included", "excluded"]);
  getElementById("group").value = "fixture";
  send("paper", {});
  send("paper", undefined, "unknown");
  send("paper", undefined, undefined, "https://example.invalid");
  send("__proto__");
  assert.equal(documentElement.dataset.theme, "slate");
  send("paper");
  assert.equal(documentElement.dataset.theme, "paper");
  assert.deepEqual(calls, []);
  getElementById("startup").hidden = true;
  send("forest");
  assert.deepEqual(calls, [["overview", "included"]]);
  assert.equal(getElementById("group").value, "fixture");
  assert.equal(state.selected.size, 2);
  state.view = "compare";
  state.verdict = "gain";
  getElementById("compare-search").value = "fixture comparison";
  send("obsidian");
  assert.equal(state.view, "compare");
  assert.equal(state.verdict, "gain");
  assert.equal(getElementById("compare-search").value, "fixture comparison");
  assert.equal(calls.length, 1);
  state.view = "replay";
  state.activeStep = 4;
  getElementById("replay-tool").value = "fixture tool";
  getElementById("replay-content").hidden = false;
  send("violet");
  assert.equal(documentElement.dataset.theme, "violet");
  assert.deepEqual(calls.at(-1), ["replay"]);
  assert.equal(state.view, "replay");
  assert.equal(state.activeStep, 4);
  assert.equal(getElementById("replay-tool").value, "fixture tool");
});

test("desktop themes define complete palettes and matching picker controls", async () => {
  const [css, html] = await Promise.all([read("renderer/styles.css"), read("renderer/index.html")]);
  const luminance = hex => hex.slice(1).match(/../g).map(channel => {
    const value = parseInt(channel, 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  }).reduce((sum, channel, index) => sum + channel * [0.2126, 0.7152, 0.0722][index], 0);
  const contrast = (left, right) => {
    const a = luminance(left) + 0.05;
    const b = luminance(right) + 0.05;
    return Math.max(a, b) / Math.min(a, b);
  };
  for (const [id, canvas, accent] of themePalettes) {
    const palette = css.match(new RegExp(`:root\\[data-theme="${id}"\\] \\{([^}]+)`))?.[1] ?? "";
    const colors = Object.fromEntries([...palette.matchAll(/--([\w-]+): (#[0-9a-f]{6});/g)]
      .map(([, key, value]) => [key, value]));
    assert.equal(colors.canvas, canvas);
    assert.equal(colors.accent, accent);
    for (const background of ["canvas", "sidebar", "surface", "input"]) {
      for (const foreground of ["text", "muted", "accent-ink", "green", "red", "violet"]) {
        assert.ok(contrast(colors[foreground], colors[background]) >= 4.5, `${id}: ${foreground}/${background}`);
      }
    }
    assert.ok(contrast(colors["primary-ink"], accent) >= 4.5, id);
    assert.ok(contrast(colors["control-line"], colors.input) >= 3, id);
    const buttons = html.match(new RegExp(`<button type="button" data-theme-choice="${id}"[^>]+>`, "g"));
    assert.equal(buttons?.length, 2, id);
    assert.ok(buttons.every(button => button.includes(`aria-pressed="${id === "obsidian"}"`)));
    assert.match(buttons[0], /data-i18n-aria="theme\w+" data-i18n-title="theme\w+"/);
    if (id === "paper") assert.match(palette, /color-scheme: light/);
  }
});

test("Solve controls and Dashboard preferences sync offline", async t => {
  const [source, renderer] = await Promise.all([read("renderer/i18n.js"), read("renderer/app.js")]);
  const { i18n } = i18nContext(source, "zh-CN");
  const nodes = new Map();
  const posts = [];
  const element = (tag = "") => ({
    tag,
    children: [],
    dataset: {},
    attributes: new Map(),
    classList: { add() {}, toggle() {} },
    listeners: new Map(),
    style: { setProperty(name, value) { this[name] = value; } },
    value: "",
    open: false,
    hidden: false,
    disabled: false,
    append(...children) { this.children.push(...children); },
    before(node) { nodes.set(node.id, node); },
    replaceChildren(...children) { this.children = children; },
    get firstElementChild() { return this.children[0]; },
    contains(node) { return this.children.includes(node); },
    addEventListener(type, listener) { this.listeners.set(type, listener); },
    setAttribute(name, value) { this.attributes.set(name, value); },
    getAttribute(name) { return this.attributes.get(name); },
    querySelector(tag) { return this.children.find(child => child.tag === tag); },
    querySelectorAll() { return []; },
    focus() {},
    select() {},
    setSelectionRange() {},
  });
  const byId = id => {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  };
  const frame = byId("dashboard-frame");
  frame.contentWindow = { postMessage: (data, origin) => posts.push({ ...data, origin }) };
  frame.removeAttribute = name => {
    if (name === "src") frame.src = "";
    frame.attributes.delete(name);
  };
  byId("browser-viewport").getBoundingClientRect = () => ({ x: 610, y: 168, width: 480, height: 520 });
  const themeKey = "harness.desktop.theme";
  const storage = new Map();
  const themeButtons = themePalettes.flatMap(([id]) => Array.from({ length: 2 }, () => {
    const button = element("button");
    button.dataset.themeChoice = id;
    return button;
  }));
  const terminalPreset = element("button");
  terminalPreset.dataset.terminalCommand = "git status";
  const context = {
    window: { HarnessI18n: i18n, addEventListener() {} },
    document: {
      documentElement: { dataset: {} },
      body: { dataset: {} },
      getElementById: id => id.endsWith("-restricted") ? nodes.get(id) : byId(id), querySelectorAll: selector => {
        if (selector === "[data-theme-choice]") return themeButtons;
        if (selector === "[data-terminal-command]") return [terminalPreset];
        if (selector === "#tabs [role=tab]") {
          return ["solve", "dashboard"].map(panel => {
            const tab = byId("tab-" + panel);
            tab.dataset.panel = panel;
            return tab;
          });
        }
        return [];
      },
      createElement: tag => element(tag), createElementNS: (_namespace, tag) => element(tag),
      createTextNode: text => ({ textContent: text }),
      createDocumentFragment: () => element("fragment"),
    },
    localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    AbortController, URL, URLSearchParams, clearTimeout, setTimeout, crypto: webcrypto,
    ResizeObserver: class { observe() {} },
  };
  // Exercise the renderer without issuing startup API requests or mounting unrelated panels.
  const bindings = renderer.slice(renderer.indexOf('byId("choose-workspace").addEventListener'),
    renderer.indexOf("\nfor (const [button, input, target]"));
  const gcBinding = renderer.split("\n").find(line => line.includes('addEventListener("submit", collectGarbage)'));
  assert.ok(gcBinding);
  const interval = renderer.slice(renderer.lastIndexOf("setInterval("));
  const setup = renderer.slice(0, renderer.indexOf("\nbuildSettings();")) + bindings + "\n" + gcBinding + `
    renderThreadHeader = renderKeyHints = renderProbe =
      updateGateway = renderPool = renderGc =
      scheduleSnapshot = followThread = () => {};
    if (!exerciseSettings) loadSettings = async () => {};
    for (const [id] of settingsGroups) byId(id).replaceChildren();
    buildSettings();
    for (const id of ["repomap", "verification", "compaction", "loop-guard", "solve-strict"]) byId(id).type = "checkbox";
    byId("solve-form").reset = () => {
      for (const id of [...composerFields, "run-model", "solve-mcp"]) {
        byId(id).value = "";
        byId(id).checked = false;
      }
    };
    ${interval}
    bindStepControls();
    bindThemeControls();
    session = { apiBaseUrl: "http://127.0.0.1:49152", token: "synthetic-renderer-token", activeWorkspaceId: "fixture-a" };
    renderWorkbenchCapabilities();
    ({
      changeLanguage, openDashboard, syncDashboardLanguage, getTheme, applyTheme, syncDashboardTheme,
      selectThread: job_id => selectThread({job_id, status: "success"}),
      append: event => appendEvent(thread, event),
      refreshJobs, applySession, bindSidePanel, showSidePanel, selectTab, resizeSidePanel,
      saveSettings, getSetting, discover, submitFileAction, saveFile, setPatch,
      settingsState: () => ({ busy: settingsBusy, generation: settingsGeneration }),
      fixtureSettings: model => ({
        ...Object.fromEntries(settingsGroups.map(([, section]) => [section, {}])),
        llm: { model }, model_presets: [model],
      }),
      jobs: id => [...workspaceStates.get(id).jobs],
      setRestricted: () => {
        session.trustWorkspace = false;
        renderWorkbenchCapabilities();
        editViewControls();
      },
      setPlatform: platform => { session.platform = platform; renderWorkbenchCapabilities(); },
    });
  `;
  const openWindow = globals => runInNewContext(setup, {
    ...context, setInterval() {}, exerciseSettings: false, ...globals,
  });
  const fixture = openWindow();
  const assertTheme = theme => {
    assert.equal(context.document.documentElement.dataset.theme, theme);
    assert.equal(storage.get(themeKey), theme);
    for (const button of themeButtons) {
      assert.equal(button.attributes.get("aria-pressed"), String(button.dataset.themeChoice === theme));
    }
  };
  assertTheme("obsidian");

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
  assert.equal(url.searchParams.get("theme"), "obsidian");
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
  const initialSrc = frame.src;
  for (const [index, [id]] of themePalettes.entries()) {
    themeButtons[index * 2 + index % 2].listeners.get("click")();
    assertTheme(id);
    assert.equal(frame.src, initialSrc);
    assert.deepEqual(posts.at(-1), { type: "harness:set-theme", theme: id, origin: url.origin });
  }
  fixture.syncDashboardTheme();
  assert.deepEqual(posts.at(-1), { type: "harness:set-theme", theme: "paper", origin: url.origin });
  fixture.openDashboard(true);
  assert.equal(new URL(frame.src).searchParams.get("theme"), "paper");
  click("restore-hidden-steps");
  assert.equal(first.hidden, false);
  assert.equal(byId("restore-hidden-steps").hidden, true);
  hide.listeners.get("click")({ preventDefault() {}, stopPropagation() {} });
  click("toggle-steps-visibility");
  fixture.selectThread("fixture-second");
  assert.equal(log.hidden, false);
  assert.equal(byId("steps-count").textContent, "Execution steps · 0");
  assert.equal(byId("hidden-steps-count").hidden, true);
  assert.equal(openWindow().getTheme(), "paper");
  assertTheme("paper");
  fixture.applyTheme("__proto__");
  assertTheme("obsidian");
  storage.set(themeKey, "unrecognized");
  assert.equal(openWindow().getTheme(), "obsidian");
  assertTheme("obsidian");

  await t.test("new and historical threads can submit while another thread runs", async () => {
    const first = { job_id: "a", task: "Synthetic task A", status: "running" };
    const history = { job_id: "history", task: "Completed task", status: "finished" };
    const second = { job_id: "b", task: "Synthetic task B", status: "running" };
    const serverJobs = [first, history];
    const requests = [];
    const { promise: cancelling, resolve: finishCancel } = Promise.withResolvers();
    const fixture = openWindow({
      fetch: async (route, { method, body }) => {
        requests.push({ route, method, body });
        let data;
        if (route === "/api/studio/solve/jobs" && method === "GET") data = serverJobs;
        else if (route === "/api/studio/solve/start" && method === "POST") {
          if (serverJobs.includes(second)) {
            return { ok: false, status: 409, json: async () => ({ error: "Too many active Solve jobs" }) };
          }
          assert.equal(JSON.parse(body).task, second.task);
          serverJobs.unshift(second);
          return { ok: true, json: async () => ({ ...second }) };
        } else if (route === "/api/studio/solve/jobs/a/cancel" && method === "POST") {
          await cancelling;
          first.status = "cancelling";
          return { ok: true, json: async () => ({ ...first }) };
        } else assert.fail("Unexpected request " + route);
        return { ok: true, json: async () => ({ jobs: data.map(job => ({ ...job })) }) };
      },
    });
    const form = byId("solve-form");
    form.reset = () => { byId("task").value = ""; };
    const submit = task => {
      byId("task").value = task;
      return form.listeners.get("submit")({ preventDefault() {} });
    };
    const threadButton = id => byId("recent-jobs").children[0].children
      .map(row => row.children[0]).find(button => button.dataset.job === id);
    const select = id => threadButton(id).listeners.get("click")();
    const checkSend = () => {
      assert.equal(byId("start").hidden, false);
      assert.equal(byId("start").disabled, false);
      assert.equal(byId("stop").hidden, true);
      assert.equal(byId("choose-workspace").disabled, false);
    };

    await fixture.refreshJobs();
    select(history.job_id);
    checkSend();
    select(first.job_id);
    assert.equal(byId("start").hidden, true);
    assert.equal(byId("stop").hidden, false);
    click("new-thread");
    checkSend();
    await submit(second.task);
    assert.equal(byId("start").hidden, true);
    assert.equal(byId("stop").title, second.task);
    for (const job of [first, second]) {
      assert.equal(threadButton(job.job_id).children[0].dataset.tone, "warm");
    }

    select(first.job_id);
    const stopped = click("stop");
    assert.equal(byId("stop").disabled, true);
    select(second.job_id);
    assert.equal(byId("stop").disabled, false);
    assert.equal(byId("stop").title, second.task);
    finishCancel();
    await stopped;
    await fixture.refreshJobs();
    assert.equal(byId("stop").disabled, false);
    select(first.job_id);
    assert.equal(byId("stop").disabled, true);
    assert.deepEqual(requests.filter(request => request.method === "POST").map(({ route }) => route),
      ["/api/studio/solve/start", "/api/studio/solve/jobs/a/cancel"]);

    click("new-thread");
    await submit("At capacity");
    checkSend();
    assert.equal(byId("solve-message").textContent, i18n.t("jobLimitReached"));
  });
  await t.test("open workspaces switch while Solve and Terminal continue in the background", async () => {
    const alpha = { id: "alpha", workspaceDir: "/fixture/alpha", apiBaseUrl: "http://127.0.0.1:49153", token: "a".repeat(64), trustWorkspace: true };
    const beta = { id: "beta", workspaceDir: "/fixture/beta", apiBaseUrl: "http://127.0.0.1:49154", token: "b".repeat(64), trustWorkspace: false };
    const opened = [alpha, beta];
    const snapshot = active => ({ ...active, activeWorkspaceId: active.id, platform: "linux", workspaces: [...opened] });
    const first = { job_id: "first", task: "Alpha job", status: "running" };
    const second = { job_id: "second", task: "Beta job", status: "running" };
    const confirmations = [];
    const requests = [];
    let accept = false;
    let finishTerminal;
    const terminal = new Promise(resolve => { finishTerminal = resolve; });
    const vm = openWindow({
      fetch: async (route, { headers }) => {
        const isAlpha = headers["X-Harness-Token"] === alpha.token;
        requests.push([route, isAlpha]);
        const json = async () => {
          if (route.endsWith("solve/jobs")) return { jobs: [isAlpha ? first : second] };
          if (route.endsWith("terminal/exec")) return terminal;
          if (route.endsWith("terminal/status")) return { cwd: isAlpha ? "alpha-dir" : "beta-dir", running: false };
          return {};
        };
        return { ok: true, json };
      },
      window: { ...context.window, confirm: text => { confirmations.push(text); return accept; }, harnessDesktop: {
        onBrowserState() {},
        pickDirectory: async () => beta.workspaceDir,
        setWorkspace: async () => snapshot(beta),
        selectWorkspace: async id => snapshot(opened.find(item => item.id === id)),
        closeWorkspace: async id => {
          opened.splice(opened.findIndex(item => item.id === id), 1);
          return snapshot(alpha);
        },
      } },
    });
    vm.bindSidePanel();
    vm.applySession(snapshot(alpha));
    await delay(0);
    vm.selectThread(first.job_id);
    assert.equal(byId("choose-workspace").disabled, false);
    const rows = () => byId("workspace-list").children;
    assert.deepEqual(rows().map(row => row.children[0].children[1].textContent), ["alpha", "beta"]);
    assert.equal(rows()[1].children[0].title, beta.workspaceDir + " · " + i18n.t("workspaceRestricted"));
    assert.ok(rows().every(row => row.children[0].children[2].textContent === "1"));
    assert.ok(requests.some(([route, isAlpha]) => route.endsWith("solve/jobs") && !isAlpha));
    click("toggle-terminal");
    const input = byId("terminal-input");
    const submit = () => byId("terminal-form").listeners.get("submit")({ preventDefault() {} });
    input.value = "fixture command";
    const pending = submit();
    await click("choose-workspace");
    await delay(0);
    vm.selectThread(second.job_id);
    assert.equal(rows()[1].children[0].attributes.get("aria-current"), "true");
    finishTerminal({ command: "fixture command", output: "alpha output", cwd: "alpha-dir", exit_code: 0, duration_ms: 1 });
    await pending;
    await rows()[0].children[0].listeners.get("click")();
    assert.equal(byId("side-terminal").hidden, false);
    assert.equal(byId("terminal-output").children[0].children.at(-1).textContent, "alpha output");
    assert.equal(byId("terminal-cwd").textContent, "alpha-dir");
    assert.equal(byId("recent-jobs").children[0].children[0].children[0].attributes.get("aria-current"), "true");
    assert.match(frame.src, /^http:\/\/127\.0\.0\.1:49153\/dashboard/);
    const closeBeta = () => rows()[1].children[1].listeners.get("click")();
    await closeBeta();
    assert.equal(rows().length, 2);
    accept = true;
    await closeBeta();
    assert.equal(rows().length, 1);
    assert.deepEqual(confirmations, Array(2).fill(i18n.t("closeWorkspaceRunningConfirm")));
  });

  function workspaceFixture(...ids) {
    const workspaces = ids.map((id, index) => ({
      id, workspaceDir: "/fixture/" + id, token: "fixture-" + id,
      apiBaseUrl: "http://127.0.0.1:" + (49200 + index), trustWorkspace: true,
    }));
    return id => ({ ...workspaces.find(entry => entry.id === id), activeWorkspaceId: id, platform: "linux", workspaces });
  }

  function restrictedSnapshot(status = "running") {
    const snapshot = workspaceFixture("alpha")("alpha");
    const entry = {
      ...snapshot.workspaces[0], status, trustWorkspace: false,
      ...(status === "running" ? {} : { token: null, apiBaseUrl: null }),
    };
    return { ...snapshot, ...entry, workspaces: [entry] };
  }

  await t.test("restricted mode retains reads, Diff, Dashboard and preview while blocking mutations", async () => {
    const requests = [];
    const browserActions = [];
    const fixture = openWindow({
      fetch: async (route, { method }) => {
        requests.push([route, method]);
        return { ok: true, json: async () => {
          if (route.includes("files/list")) return { path: "", entries: [
            { name: "fixture.txt", path: "fixture.txt", kind: "file", size: 4 },
          ] };
          if (route.includes("files/read")) return { path: "fixture.txt", content: "read only" };
          return { running: false };
        } };
      },
      window: { ...context.window, harnessDesktop: {
        browser: async ({ action }) => { browserActions.push(action); }, onBrowserState() {},
      } },
    });
    fixture.bindSidePanel();
    fixture.setRestricted();
    fixture.changeLanguage("zh-CN");
    fixture.showSidePanel("files");
    await delay(0);
    const row = byId("file-list").children[0].children[0];
    await row.children[0].listeners.get("click")();
    assert.match(byId("file-code").children[1].textContent, /read only/);
    assert.equal(row.children[0].disabled, false);
    assert.ok(row.children.slice(2).every(button => button.disabled));
    for (const id of ["start", "terminal-input", "terminal-run", "file-new", "folder-new", "file-edit",
      "file-save", "file-editor", "file-action-submit", "discover"]) assert.equal(byId(id).disabled, true, id);
    for (const id of ["file-search", "file-refresh", "refresh-dashboard"]) assert.equal(byId(id).disabled, false, id);
    assert.equal(terminalPreset.disabled, true);
    for (const [id, key] of [["solve", "restrictedSolve"], ["terminal", "restrictedTerminal"],
      ["file", "restrictedFiles"], ["discover", "restrictedDiscovery"]]) {
      const notice = byId(id + "-message-restricted");
      assert.equal(notice.hidden, false);
      assert.equal(notice.textContent, i18n.t(key));
    }
    const event = { preventDefault() {} };
    byId("task").value = "fixture task";
    byId("terminal-input").value = "fixture command";
    byId("hub-config").value = "fixture.json";
    await byId("solve-form").listeners.get("submit")(event);
    await byId("terminal-form").listeners.get("submit")(event);
    await terminalPreset.listeners.get("click")();
    click("file-new");
    click("folder-new");
    click("file-edit");
    row.children[2].listeners.get("click")();
    row.children[3].listeners.get("click")();
    await fixture.submitFileAction(event);
    await fixture.saveFile();
    await fixture.discover(event);
    assert.equal(byId("file-action").hidden, true);
    assert.equal(byId("file-editor").hidden, true);
    assert.deepEqual(requests.map(([, method]) => method), ["GET", "GET"]);
    fixture.showSidePanel("diff");
    assert.equal(byId("side-diff").hidden, false);
    fixture.showSidePanel("browser");
    assert.equal(byId("side-browser").hidden, false);
    assert.equal(browserActions.at(-1), "bounds");
    fixture.openDashboard();
    assert.equal(new URL(frame.src).pathname, "/dashboard");
    fixture.changeLanguage("en");
    assert.match(byId("file-message-restricted").textContent, /read-only/);
  });

  await t.test("restricted mode gates cleanup and sandbox settings and yields to backend recovery", async () => {
    const vm = openWindow({ fetch: async () => ({ ok: true, json: async () => ({ jobs: [] }) }) });
    vm.applySession(restrictedSnapshot());
    const banner = byId("restricted-banner");
    assert.equal(banner.hidden, false);
    const assertSettingsDisabled = (id, disabled) => {
      const inputs = byId(id).children.flatMap(label =>
        label.children.filter(child => child.tag === "input" || child.tag === "select"));
      assert.ok(inputs.length > 0, id);
      for (const input of inputs) assert.equal(input.disabled, disabled, input.id);
    };
    assert.equal(byId("execute-gc").disabled, true);
    assert.equal(byId("preview-gc").disabled, false);
    assertSettingsDisabled("sandbox-fields", true);
    for (const id of ["gateway-fields", "budget-fields", "harness-fields"]) assertSettingsDisabled(id, false);

    for (const lang of ["zh-CN", "en", "zh-CN"]) {
      vm.changeLanguage(lang);
      const translations = i18n.dictionaries[lang];
      assert.equal(banner.hidden, false);
      assert.equal(byId("restricted-banner-title").textContent, translations.workspaceRestricted);
      assert.equal(byId("restricted-banner-text").textContent, translations.restrictedBannerText);
      assert.equal(byId("trust-workspace").textContent, translations.trustWorkspace);
    }

    for (const status of ["recovering", "crashed"]) {
      vm.applySession(restrictedSnapshot(status));
      assert.equal(banner.hidden, true, status);
      assert.equal(byId("recovery-banner").hidden, false, status);
      vm.applySession(restrictedSnapshot());
      assert.equal(banner.hidden, false, status);
      assert.equal(byId("recovery-banner").hidden, true, status);
    }
    await delay(0);
  });

  await t.test("trust upgrade sanitizes failures, prevents duplicate confirmation and keeps the Solve draft", async () => {
    const requests = [];
    const vm = openWindow({
      fetch: async () => ({ ok: true, json: async () => ({ jobs: [] }) }),
      window: { ...context.window, harnessDesktop: {
        trustWorkspace(id) {
          const request = Promise.withResolvers();
          requests.push({ id, ...request });
          return request.promise;
        },
      } },
    });
    const restricted = restrictedSnapshot();
    vm.applySession(restricted);
    vm.changeLanguage("en");
    const draft = { task: "Fixture trust upgrade draft", "max-steps": "11" };
    for (const [id, value] of Object.entries(draft)) byId(id).value = value;
    const assertDraft = () => {
      for (const [id, value] of Object.entries(draft)) assert.equal(byId(id).value, value, id);
    };
    const banner = byId("restricted-banner");
    const button = byId("trust-workspace");
    const failure = byId("restricted-banner-error");
    assert.equal(banner.hidden, false);
    assert.equal(button.disabled, false);
    assert.equal(failure.hidden, true);

    click("trust-workspace");
    assert.equal(button.disabled, true);
    assert.equal(button.textContent, i18n.t("trustWorkspaceConfirming"));
    click("trust-workspace");
    assert.deepEqual(requests.map(({ id }) => id), [restricted.activeWorkspaceId]);
    const privateDetail = "synthetic private backend detail";
    requests[0].reject(new Error(privateDetail));
    await delay(0);
    assert.equal(banner.hidden, false);
    assert.equal(button.disabled, false);
    assert.equal(button.textContent, i18n.t("trustWorkspace"));
    assert.equal(failure.hidden, false);
    assert.equal(failure.textContent, i18n.t("trustWorkspaceFailed"));
    assert.equal(byId("workspace-message").hidden, true);
    assert.ok([...nodes.values()].every(node => !node.textContent?.includes(privateDetail)));
    assertDraft();

    click("trust-workspace");
    assert.equal(button.disabled, true);
    assert.equal(failure.hidden, true);
    assert.equal(requests[1].id, restricted.activeWorkspaceId);
    const entry = { ...restricted.workspaces[0], token: "fixture-trusted", trustWorkspace: true };
    requests[1].resolve({ ...restricted, ...entry, workspaces: [entry] });
    await delay(0);
    assert.equal(banner.hidden, true);
    assert.equal(button.disabled, false);
    assert.equal(byId("execute-gc").disabled, false);
    assert.equal(vm.getSetting("sandbox", "backend").disabled, false);
    assertDraft();
  });

  await t.test("switching workspaces restores only the allowlisted Solve draft fields", async () => {
    const snapshot = workspaceFixture("alpha", "beta");
    const fixture = openWindow({ fetch: async () => ({ ok: true, json: async () => ({ jobs: [] }) }) });
    fixture.applySession(snapshot("alpha"));
    const fields = {
      task: "Alpha draft", "run-model": "fixture-one-off", thinking: "enabled",
      explorer: "tool", "max-steps": "11", "max-cost": "0.25",
    };
    const toggles = ["repomap", "verification", "compaction", "loop-guard", "solve-strict"];
    for (const [id, value] of Object.entries(fields)) byId(id).value = value;
    for (const id of toggles) byId(id).checked = true;
    byId("run-extras").open = true;
    byId("api-key").value = "synthetic-only-key";
    byId("api-keys").value = "synthetic-only-pool";
    byId("solve-mcp").value = "fixture-local-config.json";
    fixture.applySession(snapshot("beta"));
    for (const id of [...Object.keys(fields), "api-key", "api-keys", "solve-mcp"]) assert.equal(byId(id).value, "", id);
    for (const id of toggles) assert.equal(byId(id).checked, false, id);
    assert.equal(byId("run-extras").open, false);
    byId("task").value = "Beta draft";
    fixture.applySession(snapshot("alpha"));
    for (const [id, value] of Object.entries(fields)) assert.equal(byId(id).value, value, id);
    for (const id of toggles) assert.equal(byId(id).checked, true, id);
    assert.equal(byId("run-extras").open, true);
    for (const id of ["api-key", "api-keys", "solve-mcp"]) assert.equal(byId(id).value, "", id);
    fixture.applySession(snapshot("beta"));
    assert.equal(byId("task").value, "Beta draft");
    assert.equal(byId("run-extras").open, false);
  });

  await t.test("settings save and reset stay serialized and refresh the newest workspace generation", async () => {
    const snapshot = workspaceFixture("alpha", "beta", "gamma");
    const writes = [];
    const reads = [];
    const pendingSave = Promise.withResolvers();
    const pendingRead = Promise.withResolvers();
    const pendingReset = Promise.withResolvers();
    const reply = json => ({ ok: true, json: async () => json });
    let shared = "before-save";
    const fixture = openWindow({
      exerciseSettings: true,
      fetch: async (route, { method, headers, body }) => {
        if (!route.endsWith("/settings")) return reply({ jobs: [] });
        const token = headers["X-Harness-Token"];
        if (method === "POST") {
          const data = JSON.parse(body);
          writes.push({ token, reset: data.reset });
          if (data.reset) {
            await pendingReset.promise;
            shared = "reset-default";
          } else {
            await pendingSave.promise;
            shared = "saved-model";
          }
          return reply(fixture.fixtureSettings(token + "-write-response"));
        }
        reads.push(token);
        if (token === "fixture-beta") await pendingRead.promise;
        return reply(fixture.fixtureSettings(shared));
      },
    });
    fixture.applySession(snapshot("alpha"));
    await delay(0);
    assert.equal(fixture.getSetting("llm", "model").value, "before-save");
    const save = fixture.saveSettings();
    const generation = fixture.settingsState().generation;
    fixture.applySession(snapshot("beta"));
    assert.ok(fixture.settingsState().generation > generation);
    assert.equal(fixture.settingsState().busy, true);
    assert.equal(byId("settings-fields").disabled, true);
    await fixture.saveSettings(true);
    assert.deepEqual(writes, [{ token: "fixture-alpha", reset: undefined }]);
    assert.deepEqual(reads, ["fixture-alpha"]);

    pendingSave.resolve();
    await delay(0);
    assert.deepEqual(reads, ["fixture-alpha", "fixture-beta"]);
    await fixture.saveSettings(true);
    assert.equal(writes.length, 1);
    fixture.applySession(snapshot("gamma"));
    await delay(0);
    assert.equal(fixture.getSetting("llm", "model").value, "saved-model");
    shared = "stale-beta-value";
    pendingRead.resolve();
    await save;
    assert.equal(fixture.getSetting("llm", "model").value, "saved-model");

    const reset = fixture.saveSettings(true);
    fixture.applySession(snapshot("alpha"));
    await fixture.saveSettings();
    assert.deepEqual(writes.at(-1), { token: "fixture-gamma", reset: true });
    assert.equal(writes.length, 2);
    pendingReset.resolve();
    await reset;
    assert.equal(fixture.getSetting("llm", "model").value, "reset-default");
    assert.equal(fixture.settingsState().busy, false);
    assert.equal(byId("settings-fields").disabled, false);
  });

  await t.test("3-second polling covers background workspaces and discards out-of-order replies", async t => {
    t.mock.timers.enable({ apis: ["setInterval"] });
    const snapshot = workspaceFixture("alpha", "beta");
    const pending = [];
    const fixture = openWindow({
      setInterval,
      fetch: async (route, { headers }) => {
        if (!route.endsWith("/solve/jobs")) return { ok: true, json: async () => ({}) };
        const { promise, resolve } = Promise.withResolvers();
        pending.push({ token: headers["X-Harness-Token"], resolve });
        return promise;
      },
    });
    const finish = (request, id) => request.resolve({
      ok: true, json: async () => ({ jobs: [{ job_id: id, status: "finished" }] }),
    });
    fixture.applySession(snapshot("alpha"));
    for (const request of pending) finish(request, "initial");
    await delay(0);
    assert.equal(pending.length, 2);
    t.mock.timers.tick(2999);
    assert.equal(pending.length, 2);
    t.mock.timers.tick(1);
    assert.deepEqual(pending.slice(2).map(({ token }) => token), ["fixture-alpha", "fixture-beta"]);
    t.mock.timers.tick(3000);
    assert.equal(pending.length, 4);

    fixture.applySession(snapshot("beta"));
    assert.equal(pending.length, 5);
    finish(pending[4], "beta-new");
    finish(pending[2], "alpha-background");
    await delay(0);
    finish(pending[3], "beta-stale");
    await delay(0);
    assert.equal(fixture.jobs("alpha")[0].job_id, "alpha-background");
    assert.equal(fixture.jobs("beta")[0].job_id, "beta-new");
  });

  await t.test("language switching redraws Diff and Files empty states and the breadcrumb root", () => {
    const fixture = openWindow();
    const texts = () => ["diff", "file-list", "file-breadcrumbs"].map(id =>
      byId(id).children[0].children[0].textContent);
    fixture.changeLanguage("zh-CN");
    assert.deepEqual(texts(), [i18n.t("noPatch"), i18n.t("noFiles"), i18n.t("workspace")]);
    const previous = byId("diff").children[0];
    fixture.changeLanguage("en");
    assert.deepEqual(texts(), [i18n.t("noPatch"), i18n.t("noFiles"), i18n.t("workspace")]);
    assert.notEqual(byId("diff").children[0], previous);
    fixture.setPatch("@@ fixture @@\n+line");
    const patch = byId("diff").children[0];
    fixture.changeLanguage("zh-CN");
    assert.equal(byId("diff").children[0], patch);
    fixture.changeLanguage("en");
  });

  await t.test("side workbench lists, searches, edits and manages workspace files", async () => {
    const files = new Map([["fixture.txt", "first\nsecond"], ["assets", null],
      [".envrc", ""], [".env-backup", ""], [".ENVlocal", null], [".envrc/nested", ""]]);
    const requests = [];
    const vm = openWindow({
      fetch: async (route, { body }) => {
        const url = new URL(route, "http://fixture.invalid");
        const action = url.pathname.split("/").at(-1);
        const data = body ? JSON.parse(body) : Object.fromEntries(url.searchParams);
        requests.push({ action, data });
        let result;
        if (action === "list") {
          const names = [...files].filter(([name]) => !data.query || name.includes(data.query));
          result = { path: data.path, entries: names.map(([name, content]) => ({
            path: name, name, kind: content === null ? "dir" : "file", size: content?.length,
          })) };
        } else if (action === "read") {
          const content = files.get(data.path);
          result = { path: data.path, content, size: content.length, mtime: 1, is_binary: false, truncated: false };
        } else if (action === "write") {
          files.set(data.path, data.content);
          result = { path: data.path, size: data.content.length, mtime: 2 };
        } else if (action === "mkdir") {
          files.set(data.path, null);
          result = { path: data.path };
        } else if (action === "rename") {
          files.set(data.new_path, files.get(data.path));
          files.delete(data.path);
          result = { path: data.new_path };
        } else if (action === "delete") {
          files.delete(data.path);
          result = { deleted: data.path };
        } else assert.fail("Unexpected request " + route);
        return { ok: true, json: async () => result };
      },
    });
    vm.bindSidePanel();
    click("toggle-files");
    await delay(0);
    const rows = () => byId("file-list").children[0].children;
    const openEntry = name => rows().find(row => row.children[0].title === name).children[0].listeners.get("click")();
    assert.deepEqual(rows().map(row => row.children[0].title), ["assets", "fixture.txt"]);
    assert.equal(byId("toggle-files").attributes.get("aria-expanded"), "true");
    await openEntry("fixture.txt");
    assert.equal(byId("file-code").children[0].textContent, "1\n2");
    assert.equal(byId("file-code").children[1].textContent, "first\nsecond\n");
    click("file-edit");
    byId("file-editor").value = "updated";
    byId("side-files").listeners.get("keydown")({ key: "s", metaKey: true, preventDefault() {} });
    await delay(0);
    assert.equal(files.get("fixture.txt"), "updated");
    assert.equal(byId("file-editor").hidden, true);

    byId("file-search").value = "fix";
    byId("file-search").listeners.get("input")();
    await delay(180);
    assert.equal(requests.at(-1).data.query, "fix");
    assert.equal(rows().length, 1);
    const action = byId("file-action");
    const submit = () => action.listeners.get("submit")({ preventDefault() {} });
    rows()[0].children[2].listeners.get("click")();
    assert.equal(byId("file-action-name").value, "fixture.txt");
    byId("file-action-name").value = "renamed.txt";
    await submit();
    assert.equal(byId("file-current").textContent, "renamed.txt");

    byId("file-search").value = "";
    await click("file-refresh");
    click("folder-new");
    const countBefore = requests.length;
    byId("file-action-name").value = ".Env-backup";
    await submit();
    assert.equal(requests.length, countBefore);
    assert.equal(byId("file-message").textContent, i18n.t("fileNameInvalid"));
    byId("file-action-name").value = "subfolder";
    await submit();
    assert.equal(files.get("subfolder"), null);
    click("file-new");
    byId("file-action-name").value = "new.txt";
    await submit();
    assert.equal(files.get("new.txt"), "");
    assert.equal(byId("file-current").textContent, "new.txt");
    rows().find(row => row.children[0].title === "new.txt").children.at(-1).listeners.get("click")();
    assert.ok(files.has("new.txt"));
    await submit();
    assert.equal(files.has("new.txt"), false);
    vm.resizeSidePanel(950, true);
    assert.equal(byId("side-resizer").attributes.get("aria-valuenow"), "780");
    assert.equal(storage.get("harness.desktop.side-width"), "780");
  });

  await t.test("terminal uses one running command, supports history and cancels through the API", async () => {
    const commands = [];
    const pending = Promise.withResolvers();
    const vm = openWindow({
      fetch: async (route, { body }) => {
        let result;
        if (route.endsWith("/status")) result = { cwd: "fixture", running: false };
        else if (route.endsWith("/exec")) {
          const { command } = JSON.parse(body);
          commands.push(command);
          await pending.promise;
          result = { cwd: "fixture", command, exit_code: 130, duration_ms: 47,
            output: "fixture output", cancelled: true, truncated: true };
        } else if (route.endsWith("/cancel")) {
          commands.push("cancel");
          pending.resolve();
          result = { cancelled: true };
        } else assert.fail("Unexpected request " + route);
        return { ok: true, json: async () => result };
      },
    });
    vm.bindSidePanel();
    click("toggle-terminal");
    await delay(0);
    assert.equal(byId("terminal-cwd").textContent, "fixture");
    const input = byId("terminal-input");
    input.value = "git status";
    const submission = byId("terminal-form").listeners.get("submit")({ preventDefault() {} });
    assert.equal(byId("terminal-stop").hidden, false);
    await click("terminal-stop");
    await submission;
    assert.deepEqual(commands, ["git status", "cancel"]);
    const [header, output] = byId("terminal-output").children.at(-1).children;
    assert.equal(header.children[1].dataset.tone, "bad");
    assert.equal(header.children[1].dataset.exitCode, 130);
    assert.equal(header.children[2].textContent, "47 ms");
    assert.equal(output.textContent, "fixture output");
    input.value = "draft";
    input.listeners.get("keydown")({ key: "ArrowUp", preventDefault() {} });
    assert.equal(input.value, "git status");
    input.listeners.get("keydown")({ key: "ArrowDown", preventDefault() {} });
    assert.equal(input.value, "draft");
    click("terminal-clear");
    assert.equal(byId("terminal-output").children.length, 1);
  });

  await t.test("browser syncs native bounds and hides when leaving the Browser or Solve", async () => {
    const calls = [];
    let receive;
    const vm = openWindow({
      window: { ...context.window, harnessDesktop: {
        browser: async command => calls.push({ ...command }),
        onBrowserState: listener => { receive = listener; },
      } },
    });
    vm.bindSidePanel();
    click("toggle-browser");
    assert.deepEqual(calls.at(-1), { action: "bounds", workspaceId: "fixture-a", x: 610, y: 168, width: 480, height: 520 });
    const address = byId("browser-url");
    const submit = () => byId("browser-form").listeners.get("submit")({ preventDefault() {} });
    address.value = "localhost:3000";
    await submit();
    assert.deepEqual(calls.at(-1), { action: "navigate", workspaceId: "fixture-a", url: "http://localhost:3000/" });
    address.value = "example.com";
    await submit();
    assert.deepEqual(calls.at(-1), { action: "navigate", workspaceId: "fixture-a", url: "https://example.com/" });
    const previous = calls.length;
    address.value = "file:///fixture";
    await submit();
    assert.equal(calls.length, previous);
    receive({ workspaceId: "fixture-b", title: "Ignored Preview" });
    assert.notEqual(byId("browser-status").textContent, "Ignored Preview");
    receive({ workspaceId: "fixture-a", title: "Fixture Preview", canGoBack: true, canGoForward: true, url: "https://example.com/" });
    assert.equal(byId("browser-status").textContent, "Fixture Preview");
    await click("browser-back");
    await click("browser-forward");
    await click("browser-reload");
    await click("browser-stop");
    assert.deepEqual(calls.slice(-4).map(call => call.action), ["back", "forward", "reload", "stop"]);
    click("side-tab-diff");
    assert.deepEqual(calls.at(-1), { action: "hide", workspaceId: "fixture-a" });
    click("toggle-browser");
    click("toggle-browser");
    assert.deepEqual(calls.at(-1), { action: "hide", workspaceId: "fixture-a" });
    click("toggle-browser");
    vm.selectTab(byId("tab-dashboard"));
    assert.deepEqual(calls.at(-1), { action: "hide", workspaceId: "fixture-a" });
    vm.selectTab(byId("tab-solve"));
    assert.equal(calls.at(-1).action, "bounds");
    click("close-side");
    assert.deepEqual(calls.at(-1), { action: "hide", workspaceId: "fixture-a" });
  });

  await t.test("Windows keeps Files usable and disables the side terminal without terminal requests", async () => {
    const requests = [];
    const browser = [];
    const vm = openWindow({
      fetch: async route => {
        requests.push(route);
        assert.equal(new URL(route, "https://example.invalid").pathname, "/api/studio/files/list");
        return { ok: true, json: async () => ({ path: "", entries: [
          { name: "fixture.txt", path: "fixture.txt", kind: "file", size: 4 },
        ] }) };
      },
      window: { ...context.window, harnessDesktop: {
        browser: async command => { browser.push(command.action); }, onBrowserState() {},
      } },
    });
    vm.setPlatform("win32");
    vm.bindSidePanel();
    click("toggle-files");
    await delay(0);
    assert.equal(byId("side-files").hidden, false);
    for (const id of ["file-search", "file-refresh", "file-list", "file-breadcrumbs"]) {
      assert.equal(byId(id).disabled, false, id);
      assert.equal(byId(id).hidden, false, id);
    }
    const file = byId("file-list").children[0].children[0].children[0];
    assert.equal(file.title, "fixture.txt");
    assert.equal(file.disabled, false);
    const root = byId("file-breadcrumbs").children[0].children[0];
    assert.equal(root.getAttribute("aria-current"), "location");
    assert.equal(root.disabled, false);
    byId("file-search").value = "fixture";
    await click("file-refresh");
    await root.listeners.get("click")();
    assert.equal(byId("file-search").value, "");
    assert.equal(byId("file-message").hidden, true);
    click("side-tab-terminal");
    assert.equal(byId("side-terminal").hidden, false);
    const notice = byId("terminal-windows-notice");
    for (const lang of ["zh-CN", "en", "zh-CN"]) {
      vm.changeLanguage(lang);
      assert.equal(notice.hidden, false);
      assert.equal(notice.textContent, i18n.dictionaries[lang].terminalWindowsNotice);
      assert.notEqual(byId("file-message").textContent, i18n.t("posixWorkbenchOnly"));
    }
    for (const id of ["terminal-input", "terminal-run", "terminal-stop", "terminal-clear"]) {
      assert.equal(byId(id).disabled, true, id);
    }
    assert.equal(terminalPreset.disabled, true);
    byId("terminal-input").value = "git status";
    await byId("terminal-form").listeners.get("submit")({ preventDefault() {} });
    await terminalPreset.listeners.get("click")();
    await click("terminal-stop");
    assert.deepEqual(requests, [
      "/api/studio/files/list?path=", "/api/studio/files/list?path=&query=fixture", "/api/studio/files/list?path=",
    ]);
    click("side-tab-diff");
    assert.equal(byId("side-diff").hidden, false);
    click("side-tab-browser");
    assert.equal(byId("side-browser").hidden, false);
    assert.equal(browser.at(-1), "bounds");
    vm.setPlatform("linux");
    assert.equal(byId("file-message").hidden, true);
    assert.equal(notice.hidden, true);
    assert.equal(byId("file-refresh").disabled, false);
    assert.equal(byId("terminal-run").disabled, false);
  });

  await t.test("garbage collection previews without confirmation and only executes after confirmation", async () => {
    const requests = [];
    const confirmations = [];
    let confirmed = false;
    openWindow({
      window: { ...context.window, confirm: prompt => { confirmations.push(prompt); return confirmed; } },
      fetch: async (route, { body }) => {
        requests.push({ route, data: body ? JSON.parse(body) : undefined });
        return { ok: true, json: async () => ({}) };
      },
    });
    byId("max-age").valueAsNumber = 1800;
    const submit = value => byId("gc-form").listeners.get("submit")({ preventDefault() {}, submitter: { value } });
    await submit("execute");
    assert.deepEqual(requests, []);
    assert.deepEqual(confirmations, [i18n.t("gcExecuteConfirm")]);
    await submit("preview");
    assert.equal(confirmations.length, 1);
    confirmed = true;
    await submit("execute");
    assert.deepEqual(confirmations, [i18n.t("gcExecuteConfirm"), i18n.t("gcExecuteConfirm")]);
    assert.deepEqual(requests.map(({ route }) => route), ["/api/studio/pool/gc", "/api/studio/pool/gc", "/api/studio/pool/status"]);
    assert.deepEqual(requests.slice(0, 2).map(({ data }) => data), [
      { dry_run: true, max_age: 1800 }, { dry_run: false, max_age: 1800 },
    ]);
  });

  await t.test("Git banner follows each workspace status, platform hints, recheck and language", async () => {
    const requests = [];
    const checks = [];
    const gitStates = {
      "fixture-alpha": { installed: false, version: null, is_repo: null, status: "missing_git",
        message: "Git is not installed or is unavailable on PATH." },
      "fixture-beta": { installed: true, version: "git version 2.45.0", is_repo: false, status: "not_a_repo",
        message: "The workspace is not inside a Git work tree." },
    };
    const ready = { installed: true, version: "git version 2.45.0", is_repo: true, status: "ready", message: "" };
    const snapshot = (id, platform = "linux") => ({ ...workspaceFixture("alpha", "beta")(id), platform });
    const vm = openWindow({
      fetch: async (route, { headers, method }) => {
        const token = headers["X-Harness-Token"];
        requests.push({ route, method, token });
        if (route === "/api/studio/git/check") {
          const { promise, resolve } = Promise.withResolvers();
          checks.push({ token, resolve });
          return promise;
        }
        return { ok: true, json: async () => route === "/api/studio/status"
          ? { default_mcp_config: "", git: gitStates[token] }
          : { jobs: [] } };
      },
    });
    const recheck = () => byId("git-banner-recheck").listeners.get("click")();
    const banner = () => ({
      hidden: byId("git-banner").hidden,
      tone: byId("git-banner").dataset.tone,
      title: byId("git-banner-title").textContent,
      text: byId("git-banner-text").textContent,
      hint: byId("git-banner-hint").hidden ? null : byId("git-banner-hint").textContent,
      error: byId("git-banner-error").hidden ? null : byId("git-banner-error").textContent,
      button: byId("git-banner-recheck").textContent,
      busy: byId("git-banner-recheck").disabled,
      diff: byId("diff-git-notice").hidden ? null : byId("diff-git-notice").textContent,
      patch: byId("copy-patch").disabled,
      preset: terminalPreset.disabled,
    });

    vm.applySession(snapshot("alpha"));
    await delay(0);
    vm.changeLanguage("zh-CN");
    assert.deepEqual(banner(), {
      hidden: false, tone: "warn",
      title: i18n.dictionaries["zh-CN"].gitMissingTitle,
      text: i18n.dictionaries["zh-CN"].gitMissingText,
      hint: i18n.dictionaries["zh-CN"].gitHintLinux, error: null,
      button: i18n.dictionaries["zh-CN"].gitRecheck, busy: false,
      diff: i18n.dictionaries["zh-CN"].gitDiffMissing, patch: true, preset: true,
    });
    vm.setPatch("@@ fixture @@\n+line", true);
    assert.equal(byId("copy-patch").disabled, true);

    vm.changeLanguage("en");
    assert.deepEqual(banner(), {
      hidden: false, tone: "warn",
      title: i18n.dictionaries.en.gitMissingTitle,
      text: i18n.dictionaries.en.gitMissingText,
      hint: i18n.dictionaries.en.gitHintLinux, error: null,
      button: i18n.dictionaries.en.gitRecheck, busy: false,
      diff: i18n.dictionaries.en.gitDiffMissing, patch: true, preset: true,
    });
    vm.changeLanguage("zh-CN");

    for (const [platform, key] of [["darwin", "gitHintMac"], ["win32", "gitHintWin"], ["linux", "gitHintLinux"]]) {
      vm.applySession(snapshot("alpha", platform));
      assert.equal(byId("git-banner-hint").textContent, i18n.t(key), platform);
    }

    recheck();
    assert.deepEqual(requests.at(-1), { route: "/api/studio/git/check", method: "GET", token: "fixture-alpha" });
    assert.equal(banner().busy, true);
    assert.equal(banner().button, i18n.t("gitRechecking"));
    recheck();
    assert.equal(checks.length, 1);
    checks[0].resolve({ ok: true, json: async () => ready });
    await delay(0);
    assert.deepEqual(banner(), {
      hidden: true, tone: "warn",
      title: i18n.dictionaries["zh-CN"].gitMissingTitle,
      text: i18n.dictionaries["zh-CN"].gitMissingText,
      hint: null, error: null,
      button: i18n.dictionaries["zh-CN"].gitRecheck, busy: false,
      diff: null, patch: false, preset: false,
    });

    vm.applySession(snapshot("beta"));
    await delay(0);
    assert.deepEqual(banner(), {
      hidden: false, tone: "info",
      title: i18n.t("gitNotRepoTitle"), text: i18n.t("gitNotRepoText"),
      hint: null, error: null, button: i18n.t("gitRecheck"), busy: false,
      diff: i18n.t("gitDiffNotRepo"), patch: true, preset: true,
    });

    recheck();
    const stale = checks.at(-1);
    vm.applySession(snapshot("alpha"));
    await delay(0);
    stale.resolve({ ok: true, json: async () => ready });
    await delay(0);
    assert.equal(banner().hidden, false);
    assert.equal(banner().title, i18n.t("gitMissingTitle"));

    gitStates["fixture-alpha"] = { installed: false, version: null, is_repo: null, status: "restricted", message: "" };
    vm.applySession(snapshot("beta"));
    await delay(0);
    vm.applySession(snapshot("alpha"));
    await delay(0);
    assert.equal(banner().hidden, true);
    assert.equal(banner().diff, null);
  });
});

test("workspace trust controls launcher choice, dotenv loading, and duplicate opens", async () => {
  const main = await read("main.js");
  const require = requireMain;
  const workspace = "/fixture/workspace";
  const other = "/fixture/other";
  const dev = "/fixture/dev";
  const launcher = workspace + "/.venv/bin/coding-harness";
  const installed = "/fixture/bin/coding-harness";
  const previous = "/fixture/trusted/coding-harness";
  const explicit = "/fixture/explicit/coding-harness";
  const aliased = "/fixture/alias/coding-harness";
  const envFile = workspace + "/.env";
  const settings = "/fixture/user-data/settings.json";
  const directories = new Set([workspace, other, dev]);
  const files = new Map([[envFile, [
    "LLM_MODEL=fixture-model", "HARNESS_MAX_STEPS=4", "SANDBOX_IMAGE=fixture", "DOCKER_CONTEXT=fixture",
    "HARNESS_DESKTOP_TOKEN=ignored-fixture-token", "PYTHONPATH=/fixture/ignored",
  ].join("\n")], [settings, JSON.stringify({ workspaceDir: workspace, executable: previous })]]);
  const executables = new Set([launcher, installed, previous, explicit, aliased]);
  const env = { PATH: "/fixture/bin", HARNESS_DESKTOP_TOKEN: "inherited-fixture-token" };
  const reads = [];
  const prompts = [];
  const launches = [];
  const processCommands = [];
  const children = new Map();
  const app = new EventEmitter();
  let skipDotenv = false;
  let answer = 2;
  const missing = () => Object.assign(new Error("Missing fixture"), { code: "ENOENT" });
  const fs = {
    realpath: async file => {
      if (file === aliased) return launcher;
      if (directories.has(file) || executables.has(file) || file === workspace + "/.venv") return file;
      throw missing();
    },
    stat: async file => ({ isFile: () => executables.has(file), isDirectory: () => directories.has(file) }),
    lstat: async file => { if (!files.has(file)) throw missing(); },
    access: async file => { if (!executables.has(file)) throw missing(); },
    readFile: async file => {
      reads.push(file);
      if (!files.has(file)) throw missing();
      return files.get(file);
    },
    mkdir: async () => {},
    writeFile: async (file, contents) => files.set(file, contents),
    rename: async (file, destination) => files.set(destination, files.get(file)),
    unlink: async file => files.delete(file),
  };
  Object.assign(app, {
    isPackaged: false, whenReady: () => new Promise(() => {}), getPath: () => path.posix.dirname(settings),
    commandLine: { hasSwitch: name => name === "no-workspace-dotenv" && skipDotenv },
    quit() { app.emit("fixture-quit"); },
  });
  const { findExecutable, setWorkspace, descendants, currentSession, closeWorkspace, initializeWorkspace } = runInNewContext(main +
    "\n({ findExecutable, setWorkspace, descendants, currentSession, closeWorkspace, initializeWorkspace });", {
    __dirname: dev + "/desktop", setTimeout, clearTimeout, URL,
    process: {
      platform: "linux", env, on() {},
      kill(group, signal) {
        const child = children.get(-group);
        if (!child && group !== -456) throw Object.assign(new Error("Missing group"), { code: "ESRCH" });
        if (!child || signal === 0) return;
        child.signalCode = signal;
        children.delete(-group);
        child.emit("close");
      },
    },
    require: name => {
      if (name === "electron") return {
        app, protocol: { registerSchemesAsPrivileged() {} },
        dialog: { showMessageBox: async options => { prompts.push(options); return { response: answer }; } },
      };
      if (name === "node:fs/promises") return fs;
      if (name === "node:path") return path.posix;
      if (name === "node:child_process") return {
        execFile(command, args, options, callback) {
          processCommands.push({ command, args: [...args], timeout: options.timeout });
          callback(null, "456 123 456\n789 456 456\n");
        },
        spawn(executable, args, options) {
          const launch = { executable, args: [...args], env: options.env, stdio: [...options.stdio], stdinEnds: 0 };
          launches.push(launch);
          const child = Object.assign(new EventEmitter(), {
            pid: 1000 + launches.length, exitCode: null, signalCode: null,
            stdin: Object.assign(new EventEmitter(), { end() {
              launch.stdinEnds++;
              this.emit("error", Object.assign(new Error("Broken fixture pipe"), { code: "EPIPE" }));
            } }),
            stdout: Object.assign(new EventEmitter(), { setEncoding() { return this; }, resume() {} }),
          });
          children.set(child.pid, child);
          queueMicrotask(() => child.stdout.emit("data", JSON.stringify({
            host: "127.0.0.1", port: 49000, pid: child.pid, url: "http://127.0.0.1:49000",
          }) + "\n"));
          return child;
        },
      };
      return require(name);
    },
  });
  const trusted = { allowWorkspaceVenv: true };
  const restricted = { allowWorkspaceVenv: false };
  env.HARNESS_BIN = explicit;
  assert.equal(await findExecutable(workspace, previous, trusted), explicit);
  delete env.HARNESS_BIN;
  assert.equal(await findExecutable(workspace, previous, trusted), previous);
  assert.equal(await findExecutable(workspace, null, trusted), installed);
  env.PATH = "/fixture/alias:" + path.posix.dirname(launcher);
  assert.equal(await findExecutable(workspace, aliased, restricted), null);
  env.PATH = "";
  assert.equal(await findExecutable(workspace, null, trusted), launcher);
  assert.equal(await findExecutable(workspace, null, restricted), null);

  assert.equal((await setWorkspace(workspace, true)).token, null);
  assert.equal(prompts.length, 1);
  assert.ok(prompts[0].detail.includes(launcher));
  assert.equal(prompts[0].defaultId, 2);
  assert.equal(launches.length, 0);
  answer = 1;
  assert.equal((await setWorkspace(workspace, true)).token, null);
  assert.equal(launches.length, 0);
  env.PATH = "/fixture/bin";
  const opened = await setWorkspace(workspace, true);
  assert.ok(opened.token);
  assert.equal(prompts.length, 3);
  assert.equal(launches[0].executable, installed);
  assert.ok(launches[0].args.includes("--no-workspace-dotenv"));
  assert.ok(launches[0].args.includes("--restricted"));
  assert.ok(launches[0].args.includes("--parent-watch-stdin"));
  assert.deepEqual(launches[0].stdio, ["pipe", "pipe", "ignore"]);
  assert.equal(reads.includes(envFile), false);
  for (const key of ["LLM_MODEL", "HARNESS_MAX_STEPS", "SANDBOX_IMAGE", "DOCKER_CONTEXT"]) {
    assert.equal(Object.hasOwn(launches[0].env, key), false, key);
  }
  assert.equal(launches[0].env.HARNESS_DESKTOP_TOKEN, opened.token);
  assert.deepEqual(JSON.parse(files.get(settings)).trustedWorkspaces, []);

  const second = await setWorkspace(other, true);
  assert.equal(second.workspaces.length, 2);
  assert.equal(second.trustWorkspace, false);
  assert.equal(prompts.length, 4);
  assert.ok(prompts.at(-1).detail.includes(other));
  assert.doesNotMatch(prompts.at(-1).detail, /Virtual environment launcher|loading the workspace \.env/);
  assert.equal((await setWorkspace(workspace, true)).token, opened.token);
  assert.equal(launches.length, 2);
  await closeWorkspace(opened.activeWorkspaceId);
  assert.equal(launches[0].stdinEnds, 1);
  assert.equal(currentSession().activeWorkspaceId, second.activeWorkspaceId);
  answer = 0;
  await setWorkspace(workspace, true);
  assert.equal(prompts.length, 5);
  assert.deepEqual(JSON.parse(files.get(settings)).trustedWorkspaces, [workspace]);
  assert.equal(launches.at(-1).args.includes("--no-workspace-dotenv"), false);
  assert.equal(launches.at(-1).args.includes("--restricted"), false);
  assert.equal(launches.at(-1).env.LLM_MODEL, "fixture-model");
  assert.equal(Object.hasOwn(launches.at(-1).env, "PYTHONPATH"), false);
  await setWorkspace(other, true);
  await setWorkspace(workspace, true);
  assert.equal(prompts.length, 5);
  assert.equal(launches.length, 3);
  assert.deepEqual([...await descendants(123)], [-456]);
  assert.deepEqual(processCommands.at(-1), { command: "ps", args: ["-ax", "-o", "pid=,ppid=,pgid="], timeout: 2000 });

  files.set(dev + "/.env", "LLM_MODEL=development-fixture");
  await setWorkspace(dev, false);
  assert.equal(launches.at(-1).env.LLM_MODEL, "development-fixture");
  assert.equal(launches.at(-1).args.includes("--no-workspace-dotenv"), false);
  await setWorkspace(other, false);
  const devEnvReads = reads.filter(file => file === dev + "/.env").length;
  await closeWorkspace(currentSession().workspaces.find(item => item.workspaceDir === dev).id);
  skipDotenv = true;
  await setWorkspace(dev, false);
  assert.ok(launches.at(-1).args.includes("--no-workspace-dotenv"));
  assert.equal(reads.filter(file => file === dev + "/.env").length, devEnvReads);
  for (const { id } of currentSession().workspaces) await closeWorkspace(id);
  files.set(settings, JSON.stringify({
    openWorkspaces: [other, workspace, dev],
    activeWorkspaceDir: dev,
    executable: launcher,
    trustedWorkspaces: [],
  }));
  const workspaceEnvReads = reads.filter(file => file === envFile).length;
  const restoration = launches.length;
  await initializeWorkspace();
  assert.equal(currentSession().workspaceDir, dev);
  assert.deepEqual([...currentSession().workspaces].map(item => item.workspaceDir), [other, workspace, dev]);
  assert.equal(launches[restoration].executable, installed);
  assert.equal(prompts.length, 5);
  assert.equal(reads.filter(file => file === envFile).length, workspaceEnvReads);
  for (const suffix of ["one", "two", "three", "four"]) directories.add("/fixture/" + suffix);
  for (const suffix of ["one", "two", "three"]) {
    assert.equal((await setWorkspace("/fixture/" + suffix, true)).trustWorkspace, true);
  }
  await assert.rejects(setWorkspace("/fixture/four", true), /Close a workspace/);
  await setWorkspace(dev, true);
  assert.equal(currentSession().workspaces.length, 6);

  const finished = new Promise(resolve => app.once("fixture-quit", resolve));
  app.emit("before-quit", { preventDefault() {} });
  await finished;
  assert.equal(children.size, 0);
  assert.equal(currentSession().workspaceDir, dev);
});

test("packaged launchers must come from the bundled backend directory", async () => {
  const fixture = await mkdtemp(path.join(tmpdir(), "harness-bundle-test-"));
  const resourcesPath = path.join(fixture, "resources");
  const backend = path.join(resourcesPath, "backend");
  const workspace = path.join(fixture, "workspace");
  const cli = windows ? "coding-harness.exe" : "coding-harness";
  const bundled = path.join(backend, cli);
  const manifest = path.join(backend, "manifest.json");
  const external = path.join(workspace, ".venv", windows ? "Scripts" : "bin", cli);
  const errors = [];
  const app = Object.assign(new EventEmitter(), {
    isPackaged: true, whenReady: () => new Promise(() => {}), getPath: () => path.join(fixture, "user-data"),
  });
  const require = requireMain;
  const { findExecutable, setWorkspace, initializeWorkspace } = runInNewContext(await read("main.js") +
    "\n({ findExecutable, setWorkspace, initializeWorkspace });", {
    __dirname: desktopDir,
    process: { platform: process.platform, resourcesPath, env: { HARNESS_BIN: external, PATH: path.dirname(external) }, on() {} },
    require: name => name === "electron" ? {
      app, protocol: { registerSchemesAsPrivileged() {} }, dialog: { showErrorBox: (...args) => errors.push(args) },
    } : require(name),
  });
  const find = (allowWorkspaceVenv = true) => findExecutable(workspace, external, { allowWorkspaceVenv });
  try {
    await mkdir(path.dirname(external), { recursive: true });
    await writeFile(external, "synthetic launcher", { mode: 0o755 });
    assert.equal(await find(), null);
    await assert.rejects(setWorkspace(workspace, true), /The bundled Harness backend is missing or damaged/);
    await initializeWorkspace();
    assert.match(errors[0][1], /Please reinstall the app/);

    await mkdir(backend, { recursive: true });
    await writeFile(bundled, "synthetic launcher", { mode: 0o755 });
    assert.equal(await find(false), await realpath(bundled));
    for (const invalid of ["{", "null", JSON.stringify({ executable: "elsewhere" }),
      JSON.stringify({ executable: cli, platform: "different-platform" })]) {
      await writeFile(manifest, invalid);
      assert.equal(await find(), null);
    }
    await writeFile(manifest, JSON.stringify({ executable: cli, platform: process.platform }));
    assert.equal(await find(), await realpath(bundled));
    await writeFile(manifest, JSON.stringify({ executable: cli }));
    assert.equal(await find(), await realpath(bundled));
    if (!windows) {
      await chmod(bundled, 0o644);
      assert.equal(await find(), null);
      await chmod(bundled, 0o755);

      const externalManifest = path.join(fixture, "external-manifest.json");
      await rename(manifest, externalManifest);
      await symlink(externalManifest, manifest);
      assert.equal(await find(), null);
      await rm(manifest);

      await rm(bundled);
      await symlink(external, bundled);
      assert.equal(await find(), null);
      await rm(bundled);
      await writeFile(bundled, "synthetic launcher", { mode: 0o755 });

      const externalBackend = path.join(fixture, "external-backend");
      await rename(backend, externalBackend);
      await symlink(externalBackend, backend);
      assert.equal(await find(), null);
    }
  } finally {
    await rm(fixture, { recursive: true, force: true });
  }
});

test("Studio proxy allows only declared APIs and serves translations alongside the renderer", async () => {
  const main = await read("main.js");
  const literal = main.match(/^const studioRoute = (\/.*\/);$/m)?.[1];
  assert.ok(literal);
  const route = runInNewContext(literal);
  const id = "ab".repeat(16);
  for (const allowed of ["status", "diagnostics", "git/check", "settings", "settings/test", "solve/start", "solve/history/clear", "solve/jobs", "solve/jobs/" + id,
    "solve/jobs/" + id + "/events", "solve/jobs/" + id + "/cancel", "mcp/discover", "mcp/config-example", "pool/status", "pool/gc",
    "solve/jobs/" + id + "/rollback", "approvals", "approvals/" + id + "/decision",
    "files/list", "files/read", "files/write", "files/mkdir", "files/rename", "files/delete",
    "terminal/status", "terminal/exec", "terminal/cancel"]) {
    assert.ok(route.test("/api/studio/" + allowed), allowed);
  }
  for (const denied of ["credentials", "approvals/decision", "settings/", "settings/reset", "settings/test/extra", "settings%2ftest", "solve/history", "solve/history/clear/extra", "solve/jobs/", "solve/jobs/cancel",
    "solve/jobs/" + id.toUpperCase(), "solve/jobs/" + id + "/extra", "solve/jobs/" + id.slice(1), "../settings", "pool/unknown", "files/exec", "files/read/extra", "terminal/shell", "terminal/exec/extra"]) {
    assert.equal(route.test("/api/studio/" + denied), false, denied);
  }
  assert.match(main, /\["\/i18n\.js", "text\/javascript; charset=utf-8"\]/);
  const launch = main.slice(main.indexOf("async function launchBackend("), main.indexOf("function runProcessCommand("));
  assert.match(launch, /"--settings-file",\s*path\.join\(app\.getPath\("userData"\), "harness-config\.json"\)/);
  assert.match(main, /titleBarStyle: "hiddenInset"/);
  assert.match(main, /platform: process\.platform/);
});

test("proxy applies the 560 KiB limit only to POST files/write", async () => {
  const main = await read("main.js");
  const requestBody = runInNewContext(
    main.slice(main.indexOf("async function requestBody("), main.indexOf("async function proxyStudio(")) + "\nrequestBody",
    { Buffer, URL },
  );
  function request(route, method, length) {
    return {
      url: "harness-studio://workbench/api/studio/" + route,
      method,
      async *bodyChunks() {
        yield Buffer.alloc(length - 1);
        yield Buffer.alloc(1);
      },
      get body() { return this.bodyChunks(); },
    };
  }
  for (const [route, method, max] of [
    ["files/write?fixture=1", "POST", 560 * 1024],
    ["files/write", "GET", 256 * 1024],
    ["files/read", "POST", 256 * 1024],
    ["terminal/exec", "POST", 256 * 1024],
  ]) {
    assert.equal((await requestBody(request(route, method, max))).length, max);
    assert.equal(await requestBody(request(route, method, max + 1)), null);
  }
});

test("native preview denies permissions and non-web navigation and cleans up the isolated view", async () => {
  const main = await read("main.js");
  const contents = new EventEmitter();
  const loads = [];
  const stateEvents = [];
  const visibility = [];
  const bounds = [];
  const registered = new Map();
  let options;
  let popup;
  let permissionCheck;
  let permissionRequest;
  let attached;
  let closed;
  let partition;
  let reloads = 0;
  let stops = 0;
  const history = [];
  Object.assign(contents, {
    loadURL: async url => loads.push(url),
    getURL: () => loads.at(-1),
    getTitle: () => "Fixture page",
    isLoadingMainFrame: () => false,
    isCrashed: () => false,
    navigationHistory: {
      canGoBack: () => true, canGoForward: () => true,
      goBack: () => history.push("back"), goForward: () => history.push("forward"),
    },
    reload: () => reloads++,
    stop: () => stops++,
    close: () => { closed = true; },
    setWindowOpenHandler: listener => { popup = listener; },
  });
  const mainFrame = { url: "harness-studio://workbench/index.html" };
  const owner = {
    webContents: {
      mainFrame, getZoomFactor: () => 1,
      send: (channel, state) => stateEvents.push({ channel, ...state }),
    },
    isDestroyed: () => false,
    getContentSize: () => [1000, 720],
    contentView: {
      addChildView: view => { attached = view; },
      removeChildView: view => {
        assert.equal(view, attached);
        attached = undefined;
      },
    },
  };
  const { destroyPreview, activate } = runInNewContext(
    main.slice(main.indexOf("function previewUrl("), main.indexOf("function createWindow(")) +
    main.slice(main.indexOf("function registerIpc("), main.indexOf("app.whenReady()")) +
    "\nregisterIpc(); ({ destroyPreview, activate: id => { hidePreview(); activeWorkspaceId = id; sendBrowserState(id); } });",
    {
      window: owner, URL, previews: new Map(), configuredPreviewSessions: new WeakSet(),
      activeWorkspaceId: "fixture-a", workspaces: new Map([["fixture-a", {}], ["fixture-b", {}]]),
      quitting: false, studioUrl: mainFrame.url,
      ipcMain: { handle: (channel, listener) => registered.set(channel, listener) },
      session: { fromPartition: name => {
        partition = name;
        return {
          setPermissionCheckHandler: listener => { permissionCheck = listener; },
          setPermissionRequestHandler: listener => { permissionRequest = listener; },
          setDisplayMediaRequestHandler() {},
          async clearStorageData() { assert.equal(closed, true); },
          on() {},
        };
      } },
      WebContentsView: class {
        constructor(preferences) {
          options = preferences;
          this.webContents = contents;
        }
        setVisible(value) { visibility.push(value); }
        setBounds(value) { bounds.push({ ...value }); }
      },
    },
  );
  const handler = registered.get("harness:browser");
  assert.throws(() => handler({ sender: owner.webContents, senderFrame: { ...mainFrame } }, { action: "get-state" }));
  assert.throws(() => handler({ sender: {}, senderFrame: mainFrame }, { action: "get-state" }));
  const command = (action, fields) => handler({ sender: owner.webContents, senderFrame: mainFrame }, { action, workspaceId: "fixture-a", ...fields });
  assert.equal(command("get-state").url, "");
  assert.equal(attached, undefined);
  command("bounds", { x: 570.3, y: 110, width: 500, height: 700 });
  assert.equal(partition, "harness-browser-fixture-a");
  assert.deepEqual({ ...options.webPreferences }, {
    partition, contextIsolation: true, nodeIntegration: false, sandbox: true, webSecurity: true,
  });
  assert.equal(permissionCheck(), false);
  permissionRequest(null, "geolocation", granted => assert.equal(granted, false));
  assert.deepEqual(bounds.at(-1), { x: 571, y: 110, width: 429, height: 610 });

  for (const url of ["file:///fixture", "javascript:alert(1)", "data:text/plain,fixture",
    "harness-studio://workbench/index.html", "about:blank"]) {
    assert.equal(command("navigate", { url }).error, "browserInvalidUrl");
    assert.equal(popup({ url }).action, "deny");
    for (const event of ["will-navigate", "will-frame-navigate", "will-redirect"]) {
      let prevented = false;
      contents.emit(event, { url, preventDefault: () => { prevented = true; } });
      assert.ok(prevented, event);
    }
  }
  assert.deepEqual(loads, []);
  assert.equal(command("navigate", { url: "http://localhost:3000" }).url, "http://localhost:3000/");
  assert.equal(popup({ url: "https://example.invalid/fixture" }).action, "deny");
  assert.deepEqual(loads, ["http://localhost:3000/", "https://example.invalid/fixture"]);
  assert.equal(visibility.at(-1), true);
  command("back");
  command("forward");
  command("reload");
  command("stop");
  assert.deepEqual(history, ["back", "forward"]);
  assert.equal(reloads, 1);
  assert.equal(stops, 1);
  contents.emit("page-title-updated");
  assert.deepEqual(stateEvents.at(-1), {
    channel: "harness:browser-state", workspaceId: "fixture-a", url: loads.at(-1), title: "Fixture page", loading: false,
    canGoBack: true, canGoForward: true, error: null,
  });
  command("hide");
  assert.equal(visibility.at(-1), false);
  popup({ url: "https://example.invalid/hidden" });
  assert.equal(loads.length, 2);
  activate("fixture-b");
  assert.equal(visibility.at(-1), false);
  assert.equal(command("get-state", { workspaceId: "fixture-b" }).url, "");
  const firstView = attached;
  command("bounds", { workspaceId: "fixture-b", x: 100, y: 100, width: 200, height: 200 });
  assert.equal(partition, "harness-browser-fixture-b");
  assert.notEqual(attached, firstView);
  await destroyPreview("fixture-b");
  activate("fixture-a");
  assert.equal(command("get-state").url, loads.at(-1));
  attached = firstView;
  await destroyPreview("fixture-a");
  assert.equal(attached, undefined);
  assert.equal(closed, true);
  assert.equal(command("get-state").url, "");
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

test("real Harness handshake, token enforcement, Dashboard, and parent pipe cleanup", { timeout: 15000 }, async () => {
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
    "--token-env", "HARNESS_DESKTOP_TOKEN", "--print-ready-json", "--no-workspace-dotenv", "--parent-watch-stdin",
  ], {
    cwd: workspace, detached: true, windowsHide: true, stdio: ["pipe", "pipe", "ignore"],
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
    const git = await get("/api/studio/git/check", { headers });
    assert.equal(git.status, 200);
    assert.deepEqual(await git.json(), details.git);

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

    const terminal = await get("/api/studio/terminal/status", { headers });
    assert.equal(terminal.status, 200);
    assert.deepEqual(await terminal.json(), { cwd: "", running: false, active_cmd_id: null });
    const largeText = "x".repeat(300 * 1024);
    const file = await post("files/write", { path: "fixture.txt", content: largeText });
    assert.equal(file.status, 200);
    assert.equal((await file.json()).size, largeText.length);
    const listed = await get("/api/studio/files/list?query=fixture", { headers });
    assert.equal(listed.status, 200);
    assert.deepEqual((await listed.json()).entries.map(entry => entry.path), ["fixture.txt"]);
    const opened = await get("/api/studio/files/read?path=fixture.txt", { headers });
    assert.equal(opened.status, 200);
    assert.equal((await opened.json()).content, largeText);
    const removed = await post("files/delete", { path: "fixture.txt" });
    assert.equal(removed.status, 200);
    await removed.body.cancel();

    const dashboard = await get("/dashboard", { headers });
    assert.equal(dashboard.status, 200);
    assert.match(await dashboard.text(), /Overview[\s\S]*Compare[\s\S]*Replay/i);

    child.stdin.end();
    const exit = await Promise.race([closed, delay(3000, null, { ref: false })]);
    assert.deepEqual(exit, { code: 0, signal: null });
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

test("real workspace pool routes tokens, shares settings, and stops backend process groups independently", { timeout: 15000 }, async () => {
  const temporary = await mkdtemp(path.join(tmpdir(), "harness-workspace-pool-"));
  const directories = ["alpha", "beta"].map(name => path.join(temporary, name));
  const app = new EventEmitter();
  const appData = path.join(temporary, "user-data");
  const stopped = new Promise(resolve => { app.quit = resolve; });
  Object.assign(app, {
    isPackaged: false, getPath: () => appData, whenReady: () => new Promise(() => {}),
    commandLine: { hasSwitch: () => true },
  });
  const require = requireMain;
  const executable = windows ? path.join(root, ".venv", "Scripts", "coding-harness.exe")
    : path.join(root, ".venv", "bin", "coding-harness");
  const env = Object.fromEntries(Object.entries(process.env).filter(([name]) =>
    !/^(?:LLM_|HARNESS_|SANDBOX_|DOCKER_CONTEXT$)/i.test(name)));
  const sessionEvents = [];
  const dialogResults = [];
  const trustPrompts = [];
  const trustAnswers = [1, 1, 0];
  const ipc = new Map();
  const contents = { isDestroyed: () => false, mainFrame: { url: "harness-studio://workbench/index.html" },
    send: (channel, value) => { if (channel === "harness:session-changed") sessionEvents.push(value); } };
  const desktopWindow = { isDestroyed: () => false, webContents: contents };
  const pool = runInNewContext(await read("main.js") +
    "\n({ setWorkspace, selectWorkspace, closeWorkspace, proxyStudio, workspaces, credentialsOperation, " +
    "currentSession, prepareUpdateInstall, initializeUpdater, registerIpc, useWindow(value) { window = value; } });", {
    __dirname: desktopDir, setTimeout, clearTimeout, Buffer, Request, Response, URL, AbortSignal,
    process: { platform: process.platform, env: { ...env, HARNESS_BIN: executable }, kill: process.kill, on() {} },
    require: name => name === "electron" ? {
      app, protocol: { registerSchemesAsPrivileged() {} }, ipcMain: { handle: (channel, callback) => ipc.set(channel, callback) },
      dialog: {
        showSaveDialog: async () => dialogResults.shift(),
        showMessageBox: async (_window, options) => {
          trustPrompts.push(options);
          return { response: trustAnswers.shift() };
        },
      },
    } : require(name),
  });
  const studio = "harness-studio://workbench";
  const request = (route, token, { origin = studio, data } = {}) => {
    const url = new URL(studio + "/api/studio/" + route);
    const headers = token ? { "X-Harness-Token": token } : {};
    const req = new Request(url, data ? { method: "POST", headers, body: JSON.stringify(data) } : { headers });
    return pool.proxyStudio(Object.assign(req, { initiatorOrigin: origin }), url);
  };
  const group = child => windows ? child.pid : -child.pid;
  const activeInstance = () => pool.workspaces.get(pool.currentSession().activeWorkspaceId);
  const waitFor = async predicate => {
    const deadline = Date.now() + 4000;
    while (!predicate() && Date.now() < deadline) await delay(20);
    assert.ok(predicate(), "Expected workspace lifecycle state");
  };
  const quit = () => app.emit("before-quit", { preventDefault() {} });
  const waitForBoth = Promise.withResolvers();
  const gatewayReplies = [];
  const gateway = createServer((request, response) => {
    request.resume();
    request.once("end", () => {
      gatewayReplies.push(response);
      if (gatewayReplies.length === 2) waitForBoth.resolve(true);
    });
  });
  await new Promise(resolve => gateway.listen(0, "127.0.0.1", resolve));
  try {
    await Promise.all(directories.map(async (dir, index) => {
      await mkdir(dir);
      await writeFile(path.join(dir, index === 0 ? "alpha.txt" : "beta.txt"), "fixture");
    }));
    await mkdir(appData);
    const betaDir = await realpath(directories[1]);
    await writeFile(path.join(appData, "settings.json"), JSON.stringify({ trustedWorkspaces: [betaDir] }));
    await pool.initializeUpdater();
    pool.registerIpc();
    pool.useWindow(desktopWindow);
    const invoke = (channel, value) => ipc.get("harness:" + channel)({ sender: contents, senderFrame: contents.mainFrame }, value);
    for (const channel of ["trust-workspace", "restart-workspace", "get-update-state", "check-updates", "set-update-channel", "install-update", "preview-diagnostics", "export-diagnostics"]) {
      const handler = ipc.get("harness:" + channel);
      assert.throws(() => handler({ sender: contents, senderFrame: { url: contents.mainFrame.url } }), /请求来源无效/);
      const canonicalUrl = contents.mainFrame.url;
      contents.mainFrame.url = "https://fixture.invalid/";
      assert.throws(() => handler({ sender: contents, senderFrame: contents.mainFrame }), /请求来源无效/);
      contents.mainFrame.url = canonicalUrl;
    }
    assert.equal((await invoke("get-update-state")).blockedReason, "unsigned_dev");
    assert.equal((await invoke("set-update-channel", "beta")).channel, "beta");
    const restricted = await pool.setWorkspace(directories[0], true);
    assert.equal(restricted.trustWorkspace, false);
    assert.equal(trustPrompts.length, 1);
    const restrictedChild = pool.workspaces.get(restricted.activeWorkspaceId).child;
    assert.equal((await (await request("status", restricted.token)).json()).restricted, true);
    assert.equal((await invoke("trust-workspace", restricted.activeWorkspaceId)).token, restricted.token);
    assert.equal(trustPrompts.at(-1).defaultId, 1);
    assert.deepEqual(JSON.parse(await readFile(path.join(appData, "settings.json"), "utf8")).trustedWorkspaces, [betaDir]);
    const alpha = await invoke("trust-workspace", restricted.activeWorkspaceId);
    assert.equal(alpha.activeWorkspaceId, restricted.activeWorkspaceId);
    assert.equal(alpha.trustWorkspace, true);
    assert.notEqual(alpha.token, restricted.token);
    assert.equal(groupExists(group(restrictedChild)), false);
    assert.equal((await request("status", restricted.token)).status, 401);
    assert.equal((await (await request("status", alpha.token)).json()).restricted, false);
    assert.equal(sessionEvents.at(-1).token, alpha.token);
    const savedTrust = JSON.parse(await readFile(path.join(appData, "settings.json"), "utf8")).trustedWorkspaces;
    assert.deepEqual(savedTrust, [betaDir, await realpath(directories[0])]);
    assert.equal((await invoke("trust-workspace", alpha.activeWorkspaceId)).token, alpha.token);
    assert.equal(trustPrompts.length, 3);
    const beta = await pool.setWorkspace(directories[1], true);
    assert.notEqual(alpha.token, beta.token);
    assert.notEqual(alpha.apiBaseUrl, beta.apiBaseUrl);
    assert.equal(beta.workspaces.length, 2);
    assert.equal((await pool.selectWorkspace(alpha.activeWorkspaceId)).token, alpha.token);
    const [a, b] = await Promise.all([request("files/list", alpha.token), request("files/list", beta.token)]);
    assert.deepEqual((await a.json()).entries.map(entry => entry.path), ["alpha.txt"]);
    assert.deepEqual((await b.json()).entries.map(entry => entry.path), ["beta.txt"]);
    const stale = await request("solve/jobs", "f".repeat(64));
    assert.equal(stale.status, 401);
    assert.equal((await stale.json()).error_code, "workspace_session_expired");
    assert.equal((await request("solve/jobs", null)).status, 401);
    assert.equal((await request("solve/jobs", alpha.token, { origin: "https://example.invalid" })).status, 403);
    const crossToken = await fetch(beta.apiBaseUrl + "/api/studio/solve/jobs", { headers: { "X-Harness-Token": alpha.token } });
    assert.equal(crossToken.status, 401);
    assert.equal((await crossToken.json()).error_code, "workspace_session_expired");
    const cleared = await request("solve/history/clear", alpha.token, { data: {} });
    assert.equal(cleared.status, 200);
    assert.deepEqual(await cleared.json(), { cleared: 0, retained_active: 0 });
    const saved = await request("settings", alpha.token, {
      data: { llm: {
        model: "synthetic-model", api_key: "synthetic-fixture-key",
        base_url: "http://127.0.0.1:" + gateway.address().port + "/v1", timeout_seconds: 5,
      } },
    });
    assert.equal(saved.status, 200);
    assert.equal((await saved.json()).llm.model, "synthetic-model");
    assert.equal((await (await request("settings", beta.token)).json()).llm.model, "synthetic-model");
    assert.doesNotMatch(await readFile(path.join(appData, "harness-config.json"), "utf8"), /api_key|synthetic-fixture-key/);
    assert.equal((await pool.credentialsOperation("status")).storage, "memory");

    const started = await Promise.all([
      request("solve/start", alpha.token, { data: { task: "Solve fixture alpha", max_steps: 1 } }),
      request("solve/start", beta.token, { data: { task: "Solve fixture beta", max_steps: 1 } }),
    ]);
    assert.ok(started.every(response => response.status === 202));
    const [alphaJob, betaJob] = await Promise.all(started.map(response => response.json()));
    assert.ok(await Promise.race([waitForBoth.promise, delay(3500, false, { ref: false })]), "Both Solve jobs must reach the local gateway");
    const jobs = async token => (await (await request("solve/jobs", token)).json()).jobs;
    assert.deepEqual((await jobs(alpha.token)).map(({ job_id, status }) => [job_id, status]), [[alphaJob.job_id, "running"]]);
    assert.deepEqual((await jobs(beta.token)).map(({ job_id, status }) => [job_id, status]), [[betaJob.job_id, "running"]]);
    assert.equal((await request("solve/jobs/" + alphaJob.job_id, beta.token)).status, 404);
    const alphaChild = pool.workspaces.get(alpha.activeWorkspaceId).child;
    const betaChild = pool.workspaces.get(beta.activeWorkspaceId).child;
    pool.useWindow(undefined);
    assert.equal((await pool.prepareUpdateInstall({ from: "1.3.0", to: "1.4.0" })).blockedReason, "active_jobs");
    pool.useWindow(desktopWindow);
    assert.equal(groupExists(group(alphaChild)), true);
    assert.equal(groupExists(group(betaChild)), true);
    gatewayReplies.forEach(response => {
      response.writeHead(200, { "Content-Type": "application/json" });
      response.end(JSON.stringify({ choices: [{ index: 0, message: { role: "assistant", content: "Fixture response" }, finish_reason: "stop" }] }));
    });
    const remaining = await pool.closeWorkspace(alpha.activeWorkspaceId);
    assert.equal(groupExists(group(alphaChild)), false);
    assert.equal(groupExists(group(betaChild)), true);
    assert.equal(remaining.activeWorkspaceId, beta.activeWorkspaceId);
    assert.equal((await request("solve/jobs", alpha.token)).status, 401);
    assert.deepEqual((await jobs(beta.token)).map(({ job_id }) => job_id), [betaJob.job_id]);
    const reopened = await pool.setWorkspace(directories[0], true);
    const reopenedChild = pool.workspaces.get(reopened.activeWorkspaceId).child;
    assert.notEqual(reopened.token, alpha.token);
    assert.equal((await (await request("settings", reopened.token)).json()).llm.api_key_configured, true);
    assert.equal((await pool.credentialsOperation("clear")).configured, false);
    for (const session of [reopened, beta]) {
      assert.equal((await (await request("settings", session.token)).json()).llm.api_key_configured, false);
    }
    const crash = instance => {
      process.kill(windows ? instance.backendPid : group(instance.child), "SIGKILL");
    };
    crash(activeInstance());
    await waitFor(() => sessionEvents.some(event => event.status === "recovering"));
    assert.equal((await (await request("status", reopened.token)).json()).error_code, "workspace_session_expired");
    assert.equal((await request("status", beta.token)).status, 200);
    await waitFor(() => pool.currentSession().status === "running");
    const recovered = pool.currentSession();
    assert.equal(recovered.activeWorkspaceId, reopened.activeWorkspaceId);
    assert.notEqual(recovered.token, reopened.token);
    assert.match(recovered.token, /^[a-f0-9]{64}$/);
    assert.equal(groupExists(group(reopenedChild)), false);
    assert.equal(recovered.workspaces.find(item => item.id === recovered.activeWorkspaceId).restartAttempts, 1);
    assert.equal((await request("status", recovered.token)).status, 200);

    const replacement = activeInstance();
    crash(replacement);
    await waitFor(() => pool.currentSession().status === "crashed");
    const crashed = pool.currentSession();
    assert.equal(crashed.canRestart, true);
    assert.equal(crashed.token, null);
    assert.equal(crashed.apiBaseUrl, null);
    assert.equal(crashed.workspaces.find(item => item.id === crashed.activeWorkspaceId).lastErrorCode, "backend_exited");
    assert.equal((await request("status", recovered.token)).status, 401);
    assert.equal((await request("status", beta.token)).status, 200);
    const preview = await invoke("preview-diagnostics");
    assert.equal(preview.offline, true);
    assert.equal(JSON.parse(preview.files.find(file => file.name === "workspaces.json").content)[1].status, "crashed");
    dialogResults.push({ canceled: true }, { canceled: false, filePath: path.join(temporary, "diagnostics") });
    assert.equal((await invoke("export-diagnostics")).canceled, true);
    const savedZip = await invoke("export-diagnostics");
    assert.equal(savedZip.fileName, "diagnostics.zip");
    const bytes = await readFile(path.join(temporary, savedZip.fileName));
    assert.equal(bytes.length, savedZip.bytes);
    assert.deepEqual([...readDiagnosticsZip(bytes)], [...preview.files].map(file => [file.name, file.content]));
    assert.equal(activeInstance(), replacement);
    const restarted = await invoke("restart-workspace", crashed.activeWorkspaceId);
    assert.equal(restarted.status, "running");
    assert.equal(restarted.activeWorkspaceId, crashed.activeWorkspaceId);
    assert.equal(restarted.workspaces.find(item => item.id === restarted.activeWorkspaceId).restartAttempts, 0);
    assert.notEqual(restarted.token, recovered.token);
    assert.equal(pool.workspaces.get(beta.activeWorkspaceId).child, betaChild);
    assert.equal(gatewayReplies.length, 2, "A recovery must never replay a paid request");

    pool.useWindow(undefined);
    const prepared = await pool.prepareUpdateInstall({ from: "1.3.0", to: "1.4.0" });
    assert.equal(typeof prepared.recover, "function");
    const settings = JSON.parse(await readFile(path.join(appData, "settings.json"), "utf8"));
    assert.equal(settings.updateChannel, "beta");
    assert.ok(settings.rolloutBucket >= 0 && settings.rolloutBucket < 100);
    assert.equal(settings.pendingUpgrade.to, "1.4.0");
    const backup = path.join(appData, "upgrade-backups", settings.pendingUpgrade.backup);
    for (const file of ["history.sqlite", "budget.sqlite"]) assert.ok((await stat(path.join(backup, file))).size > 0);
    assert.equal(groupExists(group(betaChild)), false);
    await prepared.recover();
    assert.equal(pool.currentSession().status, "running");
    assert.equal(JSON.parse(await readFile(path.join(appData, "settings.json"))).pendingUpgrade, null);
    const finalChildren = [...pool.workspaces.values()].map(instance => instance.child);
    quit();
    await stopped;
    for (const child of finalChildren) {
      assert.equal(groupExists(child.pid), false);
      assert.equal(groupExists(group(child)), false);
    }
  } finally {
    gateway.closeAllConnections();
    await new Promise(resolve => gateway.close(resolve));
    quit();
    await stopped;
    await rm(temporary, { recursive: true, force: true });
  }
});

test("safeStorage migration verifies persisted ciphertext before removing legacy fields", async () => {
  const appData = await mkdtemp(path.join(tmpdir(), "harness-credential-migration-"));
  const configFile = path.join(appData, "harness-config.json");
  const encryptedFile = path.join(appData, "credentials.enc.json");
  const config = { llm: {
    base_url: "https://EXAMPLE.invalid:443/v1/", model: "fixture-model",
    api_key: "synthetic-migration-primary", api_keys: ["synthetic-migration-secondary"],
  }, harness: { max_steps: 3 } };
  const require = requireMain;
  const source = await read("main.js") + "\n({ credentialsOperation, loadCredentials, migrateCredentials });";
  const ciphertext = new Map();
  let available = true;
  let decryptions = 0;
  let failOnReadback = true;
  const safeStorage = {
    isEncryptionAvailable: () => available,
    encryptString(plain) {
      const blob = randomBytes(32);
      ciphertext.set(blob.toString("hex"), plain);
      return blob;
    },
    decryptString(blob) {
      if (failOnReadback && ++decryptions === 2) throw new Error("Synthetic interruption");
      return ciphertext.get(blob.toString("hex"));
    },
  };
  const context = () => {
    const app = { isPackaged: false, getPath: () => appData, whenReady: () => new Promise(() => {}), on() {} };
    return runInNewContext(source, {
      URL, Buffer, __dirname: desktopDir, process: { platform: process.platform, on() {} },
      require: name => name === "electron" ? { app, safeStorage, protocol: { registerSchemesAsPrivileged() {} } } : require(name),
    });
  };
  const url = "https://example.invalid/v1";
  try {
    await writeFile(configFile, JSON.stringify(config), { mode: 0o600 });
    await assert.rejects(context().credentialsOperation("status"), /Model credentials could not be read or saved/);
    assert.deepEqual(JSON.parse(await readFile(configFile, "utf8")), config);
    assert.doesNotMatch(await readFile(encryptedFile, "utf8"), /synthetic-migration/);
    failOnReadback = false;
    const restarted = context();
    assert.equal((await restarted.credentialsOperation("status")).api_key_count, 2);
    assert.deepEqual(JSON.parse(await readFile(configFile, "utf8")), {
      llm: { base_url: config.llm.base_url, model: config.llm.model }, harness: config.harness,
    });
    if (!windows) {
      for (const file of [configFile, encryptedFile]) assert.equal((await stat(file)).mode & 0o777, 0o600);
    }
    assert.equal((await context().credentialsOperation("status", url)).api_key_count, 2);
    assert.equal((await context().credentialsOperation("status", "https://other.example.invalid/v1")).configured, false);
    assert.equal((await restarted.credentialsOperation("clear", url)).configured, false);
    assert.equal((await context().credentialsOperation("status", url)).configured, false);

    available = false;
    const before = await readFile(encryptedFile, "utf8");
    const status = await restarted.credentialsOperation("save", { base_url: url, api_key: "synthetic-session-only" });
    assert.equal(status.storage, "memory");
    assert.equal(status.configured, true);
    assert.doesNotMatch(JSON.stringify(status), /synthetic-session-only/);
    assert.equal(await readFile(encryptedFile, "utf8"), before);
    assert.equal((await context().credentialsOperation("status", url)).configured, false);
  } finally {
    await rm(appData, { recursive: true, force: true });
  }
});

test("Stage 2B settings presets, keychain, budget, approvals, rollback and onboarding work offline", async t => {
  const [source, renderer] = await Promise.all([read("renderer/i18n.js"), read("renderer/app.js")]);
  const { i18n } = i18nContext(source, "zh-CN");
  const nodes = new Map();
  const element = (tag = "") => {
    const node = {
      tag,
      children: [],
      dataset: {},
      attributes: new Map(),
      classList: { add() {}, toggle() {} },
      listeners: new Map(),
      style: { setProperty(name, value) { this[name] = value; } },
      type: "",
      open: false,
      hidden: false,
      disabled: false,
      append(...children) { this.children.push(...children); },
      before(node) { this.children.unshift(node); },
      replaceChildren(...children) { this.children = children; },
      get firstElementChild() { return this.children[0]; },
      contains(node) { return this.children.includes(node); },
      addEventListener(type, listener) { this.listeners.set(type, listener); },
      setAttribute(name, value) { this.attributes.set(name, value); },
      getAttribute(name) { return this.attributes.get(name); },
      removeAttribute(name) { this.attributes.delete(name); },
      querySelector(name) { return this.children.find(child => child.tag === name); },
      querySelectorAll() { return []; },
      matches() { return false; },
      focus() {}, select() {}, setSelectionRange() {},
    };
    let stored = "";
    Object.defineProperty(node, "value", {
      get: () => stored,
      set: next => { stored = next == null ? "" : String(next); },
      enumerable: true,
    });
    Object.defineProperty(node, "valueAsNumber", {
      get: () => (stored === "" ? NaN : Number(stored)),
      enumerable: true,
    });
    return node;
  };
  const byId = id => {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  };
  byId("dashboard-frame").contentWindow = { postMessage() {} };
  const storage = new Map();
  const themeButtons = themePalettes.flatMap(([id]) => Array.from({ length: 2 }, () => {
    const button = element("button");
    button.dataset.themeChoice = id;
    return button;
  }));
  const tabs = ["solve", "dashboard", "mcp", "pool", "settings"].map(panel => {
    const tab = byId("tab-" + panel);
    tab.dataset.panel = panel;
    return tab;
  });
  const providerPresets = [
    { id: "deepseek", label: "DeepSeek", base_url: "https://api.deepseek.com", requires_api_key: true,
      pricing_date: "2026-12-12", models: [
        { id: "deepseek-chat", input_cost_per_1m_usd: 0.27, cached_input_cost_per_1m_usd: 0.07,
          output_cost_per_1m_usd: 1.1, input_cost_per_1m_cny: 1.9, cached_input_cost_per_1m_cny: 0.5,
          output_cost_per_1m_cny: 7.8 },
      ] },
    { id: "ollama", label: "Ollama", base_url: "http://localhost:11434/v1", requires_api_key: false,
      pricing_date: "2026-12-12", models: [{ id: "qwen3", input_cost_per_1m_usd: 0, cached_input_cost_per_1m_usd: 0,
        output_cost_per_1m_usd: 0, input_cost_per_1m_cny: 0, cached_input_cost_per_1m_cny: 0,
        output_cost_per_1m_cny: 0 }] },
  ];
  const settingsSnapshot = (overrides = {}) => ({
    llm: { base_url: "https://api.deepseek.com", model: "deepseek-chat", api_key_configured: false,
      api_key_count: 0, ...overrides.llm },
    harness: { daily_max_cost_usd: null, monthly_max_cost_usd: null, require_command_approval: false,
      ...overrides.harness },
    context: {}, sandbox: {},
    model_presets: [],
    provider_presets: providerPresets,
    ...Object.fromEntries(Object.entries(overrides).filter(([key]) => key !== "llm" && key !== "harness")),
  });
  const budget = {
    daily_spent_usd: 0.25, monthly_spent_usd: 1.5, daily_reserved_usd: 0.1, monthly_reserved_usd: 0.2,
    daily_limit_usd: 2, monthly_limit_usd: null,
  };
  const approvals = [];
  const requests = [];
  const ipc = { status: [], saved: [], cleared: [] };
  const context = {
    window: {
      HarnessI18n: i18n, addEventListener() {},
      harnessDesktop: {
        onBrowserState() { return () => {}; },
        getCredentialsStatus: async payload => {
          ipc.status.push(payload);
          return { base_url: payload.base_url, configured: ipc.saved.length > 0, api_key_count: ipc.saved.length,
            storage: "keychain" };
        },
        saveCredentials: async payload => {
          ipc.saved.push(payload);
          return { base_url: payload.base_url, configured: true, api_key_count: 1, storage: "keychain" };
        },
        clearCredentials: async payload => {
          ipc.cleared.push(payload);
          ipc.saved.length = 0;
          return { base_url: payload.base_url, configured: false, api_key_count: 0, storage: "keychain" };
        },
      },
    },
    document: {
      documentElement: { dataset: {} },
      body: { dataset: {} },
      getElementById: byId,
      querySelectorAll: selector => {
        if (selector === "[data-theme-choice]") return themeButtons;
        if (selector === "#tabs [role=tab]") return tabs;
        return [];
      },
      createElement: name => element(name),
      createElementNS: (_namespace, name) => element(name),
      createTextNode: text => ({ textContent: text }),
      createDocumentFragment: () => element("fragment"),
    },
    localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    AbortController, URL, URLSearchParams, clearTimeout, setTimeout, crypto: webcrypto,
    ResizeObserver: class { observe() {} },
  };
  const setup = renderer.slice(0, renderer.indexOf("\nbuildSettings();")) + `
    renderKeyHints = renderProbe = renderPool = renderGc = renderDiscovery =
      scheduleSnapshot = followThread = renderFiles = renderFileAction = renderFileBreadcrumbs =
      renderBrowserState = translateWorkspaceOutput = () => {};
    buildSettings();
    bindThemeControls();
    bindStage2B();
    byId("solve-form").reset = () => {};
    ({
      applySettings, loadSettings, saveSettings, getSetting, applySession,
      renderProviderPresets, renderKeychain, renderBudget, renderApproval, renderRollback,
      refreshCredentialsStatus, refreshApprovals, decideApproval, noteApproval, resolveApproval,
      rollbackJob, updateSnapshot, openOnboarding, closeOnboarding, renderOnboarding,
      advanceOnboarding, testOnboardingConnection,
      setThread: job => { thread = { snapshot: job, abort: new AbortController(), calls: new Map(), cards: [], cursor: 0 }; },
      append: event => appendEvent(thread, event),
      approvalList: () => workspace.approvals,
      budgetState: () => workspace.budget,
      setRestricted: () => { session.trustWorkspace = false; renderWorkbenchCapabilities(); },
    });
  `;
  const openWindow = (globals = {}) => runInNewContext(setup, { ...context, setInterval() {}, ...globals });
  const workspaceFixture = (...ids) => {
    const workspaces = ids.map((id, index) => ({
      id, workspaceDir: "/fixture/" + id, token: "fixture-" + id,
      apiBaseUrl: "http://127.0.0.1:" + (49300 + index), trustWorkspace: true,
    }));
    return id => ({ ...workspaces.find(entry => entry.id === id), activeWorkspaceId: id, platform: "linux", workspaces });
  };
  const reply = (json, ok = true, status = 200) => ({ ok, status, json: async () => json });
  const baseFetch = (route, { method = "GET", body } = {}) => {
    requests.push([route, method, body]);
    if (route === "/api/studio/status") return reply({ default_mcp_config: "", git: null, budget });
    if (route === "/api/studio/settings" && method === "GET") return reply(settingsSnapshot());
    if (route === "/api/studio/settings" && method === "POST") return reply(settingsSnapshot({ llm: { model: "deepseek-reasoner" } }));
    if (route === "/api/studio/approvals" && method === "GET") return reply({ approvals: [...approvals] });
    if (route === "/api/studio/solve/jobs") return reply({ jobs: [] });
    return reply({});
  };

  await t.test("provider presets fill the gateway, model and reference rates", async () => {
    const fixture = openWindow({ fetch: baseFetch });
    fixture.applySession(workspaceFixture("alpha")("alpha"));
    await delay(0);
    assert.equal(fixture.getSetting("llm", "model").value, "deepseek-chat");
    const providerButtons = () => byId("provider-presets").children[0].children;
    assert.deepEqual(providerButtons().map(button => button.textContent), ["DeepSeek", "Ollama"]);
    fixture.getSetting("llm", "model").value = "unrelated-model";
    providerButtons()[0].listeners.get("click")();
    assert.equal(fixture.getSetting("llm", "base_url").value, "https://api.deepseek.com");
    assert.equal(fixture.getSetting("llm", "model").value, "deepseek-chat");
    assert.equal(fixture.getSetting("llm", "input_cost_per_1m_cny").value, "1.9");
    assert.equal(fixture.getSetting("llm", "output_cost_per_1m_cny").value, "7.8");
    assert.equal(providerButtons()[0].getAttribute("aria-pressed"), "true");
    assert.match(byId("provider-note").textContent, /0\.27/);
    assert.equal(byId("provider-note").hidden, false);
    providerButtons()[1].listeners.get("click")();
    assert.equal(fixture.getSetting("llm", "base_url").value, "http://localhost:11434/v1");
    assert.equal(fixture.getSetting("llm", "model").value, "qwen3");
    assert.match(byId("provider-note").textContent, /本地回环免密/);
    assert.equal(providerButtons()[1].getAttribute("aria-pressed"), "true");
    assert.equal(providerButtons()[0].getAttribute("aria-pressed"), "false");
  });

  await t.test("credentials go through the keychain bridge and show the protection label", async () => {
    const fixture = openWindow({ fetch: baseFetch });
    fixture.applySession(workspaceFixture("alpha")("alpha"));
    await delay(0);
    assert.equal(byId("keychain-badge").textContent, i18n.t("keychainEncrypted"));
    assert.equal(byId("keychain-detail").textContent, i18n.t("keychainNone"));
    assert.equal(ipc.status.at(-1).base_url, "https://api.deepseek.com");
    byId("api-key").value = "synthetic-keychain-key";
    await fixture.saveSettings();
    assert.equal(ipc.saved.at(-1).base_url, "https://api.deepseek.com");
    assert.equal(ipc.saved.at(-1).api_key, "synthetic-keychain-key");
    assert.equal(ipc.saved.at(-1).api_keys, "");
    const posted = JSON.parse(requests.filter(([route, method]) => route === "/api/studio/settings" && method === "POST").at(-1)[2]);
    assert.equal(Object.hasOwn(posted.llm, "api_key"), false);
    assert.equal(byId("keychain-badge").textContent, i18n.t("keychainEncrypted"));
    assert.equal(byId("keychain-detail").textContent, i18n.t("keychainDetail", { count: 1 }));
    byId("clear-key").setAttribute("aria-pressed", "true");
    await fixture.saveSettings();
    assert.equal(ipc.cleared.at(-1).base_url, "https://api.deepseek.com");
    assert.equal(byId("keychain-detail").textContent, i18n.t("keychainNone"));
  });

  await t.test("credentials fall back to the settings API without the desktop bridge", async () => {
    const fixture = openWindow({
      fetch: baseFetch,
      window: { HarnessI18n: i18n, addEventListener() {} },
    });
    fixture.applySession(workspaceFixture("alpha")("alpha"));
    await delay(0);
    assert.equal(byId("keychain-badge").textContent, i18n.t("keychainUnavailable"));
    byId("api-key").value = "synthetic-http-key";
    await fixture.saveSettings();
    const posted = JSON.parse(requests.filter(([route, method]) => route === "/api/studio/settings" && method === "POST").at(-1)[2]);
    assert.equal(posted.llm.api_key, "synthetic-http-key");
    assert.equal(ipc.saved.length, 0);
  });

  await t.test("budget caps round-trip and the status summary renders", async () => {
    const fixture = openWindow({
      fetch: async (route, options) => route === "/api/studio/settings" && options.method === "GET"
        ? reply(settingsSnapshot({ harness: { daily_max_cost_usd: 2, monthly_max_cost_usd: 20 } }))
        : baseFetch(route, options),
    });
    fixture.applySession(workspaceFixture("alpha")("alpha"));
    await delay(0);
    assert.equal(fixture.getSetting("harness", "daily_max_cost_usd").value, "2");
    assert.equal(fixture.getSetting("harness", "monthly_max_cost_usd").value, "20");
    assert.equal(fixture.getSetting("harness", "require_command_approval").checked, false);
    assert.equal(byId("budget-summary").hidden, false);
    assert.deepEqual(byId("budget-summary").children.map(row => [row.children[0].textContent, row.children[1].textContent]), [
      [i18n.t("budgetDaily"), i18n.t("budgetUsage", { spent: "$0.25", reserved: "$0.10", limit: "$2.00" })],
      [i18n.t("budgetMonthly"), i18n.t("budgetUsage", { spent: "$1.50", reserved: "$0.20", limit: i18n.t("budgetNoLimit") })],
    ]);
    fixture.getSetting("harness", "daily_max_cost_usd").value = "5";
    fixture.getSetting("harness", "monthly_max_cost_usd").value = "";
    fixture.getSetting("harness", "require_command_approval").checked = true;
    await fixture.saveSettings();
    const posted = JSON.parse(requests.filter(([route, method]) => route === "/api/studio/settings" && method === "POST").at(-1)[2]);
    assert.equal(posted.harness.daily_max_cost_usd, 5);
    assert.equal(posted.harness.monthly_max_cost_usd, null);
    assert.equal(posted.harness.require_command_approval, true);
  });

  await t.test("dangerous commands surface an approval modal and deny is the default", async () => {
    const approval = {
      id: "approval-fixture", source: "terminal", job_id: null, command: "rm -rf ***", reason: "Recursive delete",
      cwd: "/fixture/alpha", created_at: "2026-12-12T00:00:00+00:00", expires_at: "2026-12-12T00:05:00+00:00",
    };
    const decisions = [];
    const fixture = openWindow({
      fetch: async (route, options) => {
        if (route === "/api/studio/approvals/approval-fixture/decision") {
          decisions.push(JSON.parse(options.body));
          approvals.length = 0;
          return reply({ id: approval.id, decision: JSON.parse(options.body).decision });
        }
        return baseFetch(route, options);
      },
    });
    fixture.applySession(workspaceFixture("alpha")("alpha"));
    await delay(0);
    assert.equal(byId("approval").hidden, true);
    approvals.push(approval);
    await fixture.refreshApprovals();
    assert.equal(byId("approval").hidden, false);
    assert.equal(byId("approval-source").textContent, i18n.t("approvalSourceTerminal"));
    assert.equal(byId("approval-reason").textContent, "Recursive delete");
    assert.equal(byId("approval-cwd").textContent, "/fixture/alpha");
    assert.equal(byId("approval-command").textContent, "rm -rf ***");
    assert.match(byId("approval-expires").textContent, /有效期至/);
    const deny = byId("approval-deny");
    const allow = byId("approval-allow");
    assert.equal(deny.disabled, false);
    assert.equal(allow.disabled, false);
    allow.listeners.get("click")();
    assert.equal(deny.disabled, true);
    assert.equal(allow.disabled, true);
    await delay(0);
    assert.deepEqual(decisions, [{ decision: "allow_once" }]);
    assert.equal(byId("approval").hidden, true);
    approvals.push(approval);
    await fixture.refreshApprovals();
    assert.equal(byId("approval").hidden, false);
    deny.listeners.get("click")();
    await delay(0);
    assert.deepEqual(decisions.at(-1), { decision: "deny" });
    assert.equal(byId("approval").hidden, true);
    fixture.noteApproval({ ...approval, source: "solve" });
    assert.equal(byId("approval").hidden, false);
    assert.equal(byId("approval-source").textContent, i18n.t("approvalSourceSolve"));
    fixture.resolveApproval({ id: approval.id, decision: "deny" });
    assert.equal(byId("approval").hidden, true);
  });

  await t.test("Solve SSE approval events open and close the same modal", async () => {
    const fixture = openWindow({ fetch: baseFetch });
    fixture.applySession(workspaceFixture("alpha")("alpha"));
    await delay(0);
    fixture.setThread({ job_id: "job-fixture", status: "running", task: "fixture task", steps: 0 });
    fixture.append({ step: 1, event_type: "approval_required", payload: {
      id: "sse-approval", source: "solve", job_id: "job-fixture", command: "git reset --hard", reason: "History rewrite",
      cwd: "/fixture/alpha", created_at: "2026-12-12T00:00:00+00:00", expires_at: "2026-12-12T00:05:00+00:00",
    } });
    assert.equal(byId("approval").hidden, false);
    assert.equal(byId("approval-source").textContent, i18n.t("approvalSourceSolve"));
    assert.equal(fixture.approvalList().map(item => item.id).join(","), "sse-approval");
    fixture.append({ step: 1, event_type: "approval_resolved", payload: { id: "sse-approval", decision: "deny" } });
    assert.equal(byId("approval").hidden, true);
    assert.equal(fixture.approvalList().length, 0);
  });

  await t.test("one-click rollback undoes the task and explains a drift conflict", async () => {
    const fixture = openWindow({
      fetch: async (route, options) => {
        if (route.endsWith("/rollback")) {
          requests.push([route, options.method, options.body]);
          if (route.includes("drifted")) {
            return reply({ error: "The workspace changed after the task finished" }, false, 409);
          }
          return reply({ job_id: "job-clean", status: "success", task: "fixture task", steps: 2,
            rollback_available: false, rollback_status: "rolled_back", rollback_reason: null, patch: "" });
        }
        return baseFetch(route, options);
      },
    });
    fixture.applySession(workspaceFixture("alpha")("alpha"));
    await delay(0);
    fixture.setThread({ job_id: "job-clean", status: "success", task: "fixture task", steps: 2, patch: "diff",
      rollback_available: true, rollback_status: "available", rollback_reason: null });
    fixture.renderRollback();
    assert.equal(byId("rollback-job").hidden, false);
    assert.equal(byId("rollback-job").disabled, false);
    byId("rollback-job").listeners.get("click")();
    await delay(0);
    assert.equal(byId("rollback-message").textContent, i18n.t("rollbackDone"));
    assert.equal(byId("rollback-job").disabled, true);
    const rollback = requests.filter(([route]) => route.endsWith("/rollback")).at(-1);
    assert.equal(rollback[0], "/api/studio/solve/jobs/job-clean/rollback");
    assert.equal(rollback[2], "{}");

    fixture.setThread({ job_id: "job-drifted", status: "success", task: "fixture task", steps: 2, patch: "diff",
      rollback_available: true, rollback_status: "available", rollback_reason: null });
    fixture.renderRollback();
    byId("rollback-job").listeners.get("click")();
    await delay(0);
    assert.equal(byId("rollback-message").hidden, false);
    assert.match(byId("rollback-message").textContent, /工作区在任务结束后已被修改/);
    assert.match(byId("rollback-message").textContent, /The workspace changed after the task finished/);

    fixture.setThread({ job_id: "job-plain", status: "success", task: "fixture task", steps: 2,
      rollback_available: false, rollback_status: "unavailable_drifted", rollback_reason: "Workspace drifted" });
    fixture.renderRollback();
    assert.equal(byId("rollback-job").disabled, true);
    assert.equal(byId("rollback-job").title, "Workspace drifted");
    fixture.setThread({ job_id: "job-restricted", status: "success", task: "fixture task", steps: 2,
      rollback_available: true, rollback_status: "available", rollback_reason: null });
    fixture.setRestricted();
    assert.equal(byId("rollback-job").disabled, true);
  });

  await t.test("onboarding opens for an unconfigured workspace, skips, and reopens from Settings", async () => {
    const fixture = openWindow({ fetch: baseFetch });
    fixture.applySession(workspaceFixture("alpha")("alpha"));
    await delay(0);
    assert.equal(byId("onboarding").hidden, false);
    assert.equal(byId("onboarding-panel-1").hidden, false);
    assert.equal(byId("onboarding-panel-2").hidden, true);
    assert.equal(byId("onboarding-back").hidden, true);
    const [, ollama] = byId("onboarding-providers").children[0].children;
    ollama.listeners.get("click")();
    assert.equal(byId("onboarding-model").value, "qwen3");
    byId("onboarding-daily").value = "3";
    byId("onboarding-approval").checked = true;
    await byId("onboarding-next").listeners.get("click")();
    assert.equal(byId("onboarding-panel-2").hidden, false);
    assert.match(byId("onboarding-key-note").textContent, /本地回环免密/);
    assert.equal(fixture.getSetting("llm", "base_url").value, "http://localhost:11434/v1");
    assert.equal(fixture.getSetting("harness", "daily_max_cost_usd").value, "3");
    assert.equal(fixture.getSetting("harness", "require_command_approval").checked, true);
    byId("onboarding-key").value = "synthetic-onboarding-key";
    byId("onboarding-test").listeners.get("click")();
    await delay(0);
    const probe = requests.filter(([route]) => route === "/api/studio/settings/test").at(-1);
    assert.equal(JSON.parse(probe[2]).api_key, "synthetic-onboarding-key");
    assert.equal(byId("onboarding-probe").hidden, false);
    byId("onboarding-next").listeners.get("click")();
    await delay(0);
    assert.equal(byId("onboarding-panel-3").hidden, false);
    assert.equal(byId("onboarding-next").textContent, i18n.t("onboardingFinish"));
    byId("onboarding-next").listeners.get("click")();
    assert.equal(byId("onboarding").hidden, true);
    assert.equal(storage.get("harness.desktop.onboarding.alpha"), "done");

    byId("reopen-onboarding").listeners.get("click")();
    assert.equal(byId("onboarding").hidden, false);
    assert.equal(byId("onboarding-panel-1").hidden, false);
    byId("onboarding-skip").listeners.get("click")();
    assert.equal(byId("onboarding").hidden, true);
    assert.equal(storage.get("harness.desktop.onboarding.alpha"), "skipped");
  });

  await t.test("onboarding stays closed when the workspace already has credentials", async () => {
    storage.delete("harness.desktop.onboarding.alpha");
    const fixture = openWindow({
      fetch: async (route, options) => route === "/api/studio/settings" && options.method === "GET"
        ? reply(settingsSnapshot({ llm: { api_key_configured: true, api_key_count: 1 } }))
        : baseFetch(route, options),
    });
    fixture.applySession(workspaceFixture("alpha")("alpha"));
    await delay(0);
    assert.equal(byId("onboarding").hidden, true);
    assert.equal(storage.has("harness.desktop.onboarding.alpha"), false);
  });
});

test("Markdown answers render as injection-free DOM previews with a Preview/Raw toggle", async () => {
  const [source, renderer, css] = await Promise.all([
    read("renderer/i18n.js"), read("renderer/app.js"), read("renderer/styles.css"),
  ]);
  const { i18n } = i18nContext(source, "zh-CN");
  const copied = [];
  const nodes = new Map();

  const datasetKey = name => name.startsWith("data-")
    ? name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase()) : null;
  const hasAttribute = (node, name) => node.attributes.has(name)
    || (datasetKey(name) !== null && Object.hasOwn(node.dataset, datasetKey(name)));
  const matches = (node, selector) => !node.isText && selector.split(",").map(part => part.trim()).some(part => {
    if (part.startsWith(".")) return node.className.split(/\s+/).includes(part.slice(1));
    if (part.startsWith("[")) return hasAttribute(node, part.slice(1, -1));
    return node.tag === part;
  });
  const descendants = node => (node.children ?? []).flatMap(child => [child, ...descendants(child)]);
  const element = (tag = "") => {
    const node = {
      tag, children: [], dataset: {}, attributes: new Map(), listeners: new Map(),
      className: "", hidden: false, disabled: false, open: false, type: "", value: "",
      scrollHeight: 0, scrollTop: 0, clientHeight: 0,
      classList: { add() {}, toggle() {} },
      style: { setProperty(name, value) { this[name] = value; } },
      append(...children) { node.children.push(...children); },
      replaceChildren(...children) { node.children = children; },
      before(child) { node.children.unshift(child); },
      contains(other) { return node.children.includes(other); },
      get firstElementChild() { return node.children[0]; },
      addEventListener(type, listener) { node.listeners.set(type, listener); },
      setAttribute(name, value) { node.attributes.set(name, String(value)); },
      getAttribute(name) {
        if (node.attributes.has(name)) return node.attributes.get(name);
        const key = datasetKey(name);
        return key !== null && Object.hasOwn(node.dataset, key) ? String(node.dataset[key]) : null;
      },
      removeAttribute(name) { node.attributes.delete(name); },
      matches: selector => matches(node, selector),
      querySelectorAll(selector) { return descendants(node).filter(child => matches(child, selector)); },
      querySelector(selector) { return node.querySelectorAll(selector)[0] ?? null; },
      focus() {}, select() {}, setSelectionRange() {},
    };
    let own = "";
    Object.defineProperty(node, "textContent", {
      get: () => own + node.children.map(child => child.textContent ?? "").join(""),
      set: value => { own = String(value ?? ""); node.children = []; },
      enumerable: true,
    });
    return node;
  };
  const byId = id => {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  };
  const document = {
    documentElement: { dataset: {}, lang: "" },
    body: { dataset: {} },
    getElementById: byId,
    querySelectorAll: () => [],
    createElement: tag => element(tag),
    createElementNS: (_namespace, tag) => element(tag),
    createTextNode: text => ({ isText: true, children: [], textContent: String(text) }),
    createDocumentFragment: () => element("fragment"),
  };
  const setup = renderer.slice(0, renderer.indexOf("\nbuildSettings();")) + `
    ({
      renderMarkdown, createMarkdownBlock,
      appendEvent: (view, event) => appendEvent(view, event),
      setThread: view => { thread = view; },
      renderThreadHeader,
      showFile: file => { currentFile = file; editingFile = false; renderFileViewer(); },
      editFile: () => { editingFile = true; renderFileViewer(); },
      translate: node => applyDomTranslations(node),
    });
  `;
  const vm = runInNewContext(setup, {
    window: {
      HarnessI18n: i18n, addEventListener() {},
      harnessDesktop: { copyText: async text => { copied.push(text); } },
    },
    document,
    localStorage: { getItem: () => null, setItem() {} },
    AbortController, URL, URLSearchParams, clearTimeout, setTimeout, crypto: webcrypto,
    ResizeObserver: class { observe() {} },
  });
  const tags = node => node.children.filter(child => !child.isText).map(child => child.tag);
  const text = node => node.textContent;
  const click = node => node.listeners.get("click")();

  const body = vm.renderMarkdown([
    "# Title",
    "",
    "Intro with **bold**, *italic*, `code`, ~~gone~~ and [docs](https://example.com/a).",
    "",
    "- first",
    "- second",
    "",
    "1. one",
    "2. two",
    "",
    "> quoted line",
    "",
    "| Name | Value |",
    "| --- | --- |",
    "| a | 1 |",
    "| b | 2 |",
    "",
    "```python",
    "print(1)",
    "```",
    "",
    "---",
  ].join("\n"));
  assert.equal(body.className, "md-body");
  assert.deepEqual(tags(body), ["h1", "p", "ul", "ol", "blockquote", "div", "div", "hr"]);
  assert.equal(text(body.children[0]), "Title");

  const paragraph = body.children[1];
  assert.deepEqual(tags(paragraph), ["strong", "em", "code", "del", "a"]);
  assert.deepEqual(tags(paragraph).map(tag => text(paragraph.children.find(child => child.tag === tag))),
    ["bold", "italic", "code", "gone", "docs"]);
  const link = paragraph.children.find(child => child.tag === "a");
  assert.deepEqual([link.getAttribute("href"), link.getAttribute("target"), link.getAttribute("rel")],
    ["https://example.com/a", "_blank", "noopener noreferrer"]);
  assert.equal(body.children[2].children.map(text).join(","), "first,second");
  assert.equal(body.children[3].children.map(text).join(","), "one,two");
  assert.deepEqual(tags(body.children[4]), ["p"]);
  assert.equal(text(body.children[4]), "quoted line");

  const [head, rows] = body.children[5].children[0].children;
  assert.deepEqual(tags(body.children[5].children[0]), ["thead", "tbody"]);
  assert.deepEqual(head.children[0].children.map(text), ["Name", "Value"]);
  assert.deepEqual(rows.children.map(row => row.children.map(text)), [["a", "1"], ["b", "2"]]);

  const [codeHead, codePre] = body.children[6].children;
  assert.equal(text(codeHead.children[0]), "python");
  assert.equal(text(codePre.children[0]), "print(1)");
  click(codeHead.children[1]);
  await delay(0);
  assert.deepEqual(copied, ["print(1)"]);
  assert.equal(text(codeHead.children[1]), i18n.t("mdCopied"));

  const hostile = vm.renderMarkdown([
    "[click](javascript:alert(1))",
    "",
    "<img src=x onerror=alert(1)>",
    "",
    "[payload](data:text/html,<script>alert(1)</script>)",
    "",
    "[relative](/etc/passwd)",
  ].join("\n"));
  assert.deepEqual(hostile.querySelectorAll("a"), []);
  assert.equal(hostile.querySelectorAll("img").length, 0);
  assert.match(text(hostile), /\[click\]\(javascript:alert\(1\)\)/);
  assert.match(text(hostile), /<img src=x onerror=alert\(1\)>/);
  assert.match(text(hostile), /\[payload\]\(data:text\/html/);
  assert.match(text(hostile), /\[relative\]\(\/etc\/passwd\)/);

  const view = {
    snapshot: { job_id: "job", task: "fixture", status: "success", summary: "## Done\n\n- shipped" },
    abort: new AbortController(), calls: new Map(), cards: [], cursor: "0",
  };
  vm.setThread(view);
  vm.appendEvent(view, { step: 1, event_type: "llm_response", payload: { content: "# Answer\n\ntext" } });
  vm.appendEvent(view, { step: 2, event_type: "action", payload: { tool: "read", call_id: "c1", thought: "**think**" } });
  vm.appendEvent(view, { step: 3, event_type: "checkpoint", payload: { message: "*note*" } });
  vm.appendEvent(view, { step: 4, event_type: "compaction", payload: { tokens: 12 } });
  const bodies = byId("events").children.map(card => card.children[1]);
  assert.equal(bodies.length, 4);
  const block = bodies[0].children[0];
  assert.equal(block.className, "md-block");
  assert.deepEqual(tags(block), ["div", "div", "pre"]);
  const [toolbar, preview, raw] = block.children;
  assert.equal(preview.className, "md-body");
  assert.equal(raw.className, "md-raw");
  assert.equal(text(raw), "# Answer\n\ntext");
  assert.deepEqual(tags(preview), ["h1", "p"]);
  assert.equal(preview.hidden, false);
  assert.equal(raw.hidden, true);
  const [previewButton, rawButton] = toolbar.children[0].children;
  assert.deepEqual([text(previewButton), text(rawButton)], [i18n.t("mdPreview"), i18n.t("mdRaw")]);
  assert.deepEqual([previewButton.getAttribute("aria-pressed"), rawButton.getAttribute("aria-pressed")], ["true", "false"]);
  click(rawButton);
  assert.equal(preview.hidden, true);
  assert.equal(raw.hidden, false);
  assert.equal(rawButton.getAttribute("aria-pressed"), "true");
  click(previewButton);
  assert.equal(preview.hidden, false);
  assert.equal(raw.hidden, true);
  assert.equal(previewButton.getAttribute("aria-pressed"), "true");

  assert.equal(bodies[1].children[0].className, "md-block");
  assert.equal(text(bodies[1].children[0].children[1].children[0]), "think");
  assert.equal(bodies[2].children[0].className, "md-block");
  assert.equal(text(bodies[2].children[0].children[1].children[0]), "note");
  assert.equal(bodies[3].children[0].tag, "pre");
  assert.equal(text(bodies[3].children[0]), JSON.stringify({ tokens: 12 }, null, 2));

  i18n.setLang("en");
  vm.translate(block);
  assert.deepEqual([text(previewButton), text(rawButton)], ["Preview", "Raw"]);
  assert.equal(toolbar.children[0].getAttribute("aria-label"), "Markdown view");
  i18n.setLang("zh-CN");

  vm.renderThreadHeader();
  const summary = byId("summary-text").children[0];
  assert.equal(summary.className, "md-block");
  assert.deepEqual(tags(summary.children[1]), ["h2", "ul"]);
  assert.equal(summary.children[1].hidden, false);
  assert.equal(summary.children[2].hidden, true);

  vm.showFile({ path: "docs/guide.md", content: "# Guide\n\nbody", is_binary: false });
  const fileBlock = byId("file-code").children[0];
  assert.equal(fileBlock.className, "md-block");
  assert.deepEqual(tags(fileBlock.children[1]), ["h1", "p"]);
  assert.equal(fileBlock.children[1].hidden, false);
  click(fileBlock.children[0].children[0].children[1]);
  assert.equal(fileBlock.children[1].hidden, true);
  assert.equal(fileBlock.children[2].hidden, false);
  click(fileBlock.children[0].children[0].children[0]);
  assert.equal(fileBlock.children[1].hidden, false);
  vm.editFile();
  assert.equal(byId("file-code").hidden, true);
  assert.equal(byId("file-editor").hidden, false);

  vm.showFile({ path: "notes.txt", content: "first\nsecond", is_binary: false });
  assert.deepEqual(tags(byId("file-code")), ["pre", "pre"]);

  for (const selector of [".md-body", ".md-block .md-raw", ".md-table-wrap", ".md-inline-code",
    ".md-code-copy", ".md-toggle button[aria-pressed=true]"]) {
    assert.ok(css.includes(selector), selector);
  }
});

test("Stage 4B interface modes, plain-language errors and restored history work offline", async t => {
  const [source, renderer] = await Promise.all([read("renderer/i18n.js"), read("renderer/app.js")]);
  const { i18n } = i18nContext(source, "zh-CN");
  const storage = new Map();
  const requests = [];
  const sessions = [];
  const reply = (json, ok = true, status = 200) => ({ ok, status, json: async () => json });
  const baseFetch = (route, { method = "GET", body } = {}) => {
    requests.push([route, method, body]);
    if (route === "/api/studio/solve/jobs") return reply({ jobs: [] });
    if (route === "/api/studio/solve/history/clear") return reply({ cleared: 2, retained_active: 1 });
    if (route === "/api/studio/git/check") return reply({ status: "ok" });
    return reply({});
  };

  const openWindow = (globals = {}) => {
    const nodes = new Map();
    const element = (tag = "") => {
      let own = "";
      const node = {
        tag,
        children: [],
        dataset: {},
        attributes: new Map(),
        classList: { add() {}, toggle() {} },
        listeners: new Map(),
        style: { setProperty(name, value) { this[name] = value; } },
        type: "",
        open: false,
        hidden: false,
        disabled: false,
        append(...children) { this.children.push(...children); },
        before(child) { this.children.unshift(child); },
        replaceChildren(...children) { own = ""; this.children = children; },
        get firstElementChild() { return this.children[0]; },
        contains(other) { return this.children.includes(other); },
        addEventListener(type, listener) { this.listeners.set(type, listener); },
        setAttribute(name, value) { this.attributes.set(name, String(value)); },
        getAttribute(name) { return this.attributes.get(name); },
        removeAttribute(name) { this.attributes.delete(name); },
        querySelector(name) { return this.children.find(child => child.tag === name); },
        querySelectorAll() { return []; },
        matches() { return false; },
        focus() {}, select() {}, setSelectionRange() {},
      };
      Object.defineProperty(node, "textContent", {
        get: () => own + node.children.map(child => child.textContent ?? "").join(""),
        set: value => { own = String(value ?? ""); node.children = []; },
        enumerable: true,
      });
      let stored = "";
      Object.defineProperty(node, "value", {
        get: () => stored,
        set: next => { stored = next == null ? "" : String(next); },
        enumerable: true,
      });
      return node;
    };
    const byId = id => {
      if (!nodes.has(id)) nodes.set(id, element());
      return nodes.get(id);
    };
    const tabs = ["solve", "dashboard", "mcp", "pool", "settings"].map(panel => {
      const tab = byId("tab-" + panel);
      tab.dataset.panel = panel;
      return tab;
    });
    const context = {
      window: {
        HarnessI18n: i18n, addEventListener() {},
        harnessDesktop: {
          getSession: async () => {
            sessions.push("getSession");
            return {
              apiBaseUrl: "http://127.0.0.1:49400", token: "synthetic-stage4b-token",
              activeWorkspaceId: "fixture-a", platform: "linux", trustWorkspace: true,
              workspaces: [{ id: "fixture-a", workspaceDir: "/fixture/a",
                token: "synthetic-stage4b-token", trustWorkspace: true }],
            };
          },
        },
      },
      document: {
        documentElement: { dataset: {}, lang: "" },
        body: { dataset: {} },
        getElementById: byId,
        querySelectorAll: selector => (selector === "#tabs [role=tab]" ? tabs : []),
        createElement: name => element(name),
        createElementNS: (_namespace, name) => element(name),
        createTextNode: text => ({ isText: true, children: [], textContent: String(text) }),
        createDocumentFragment: () => element("fragment"),
      },
      localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) },
      AbortController, URL, URLSearchParams, clearTimeout, setTimeout, crypto: webcrypto,
      ResizeObserver: class { observe() {} },
    };
    const setup = renderer.slice(0, renderer.indexOf("\nbuildSettings();")) + `
      renderKeyHints = renderPool = renderGc = renderDiscovery = renderProviderPresets =
        renderKeychain = renderApproval = renderOnboarding = renderBrowserState = renderFiles =
        renderFileAction = renderFileBreadcrumbs = renderFileViewer = translateWorkspaceOutput =
        openDashboard = syncBrowserViewport = syncDashboardLanguage = renderStepsBar =
        renderRestrictedNotices = renderGitState = renderWorkspace = renderBudget =
        scheduleSnapshot = followThread = updateGateway = renderWorkbenchCapabilities =
        editViewControls = updateControls = generateConfig = refreshPool = () => {};
      loadSettings = async () => {};
      buildSettings();
      bindStage4B();
      session = {
        apiBaseUrl: "http://127.0.0.1:49400", token: "synthetic-stage4b-token",
        activeWorkspaceId: "fixture-a", platform: "linux", trustWorkspace: true,
        workspaces: [{ id: "fixture-a", workspaceDir: "/fixture/a",
          token: "synthetic-stage4b-token", trustWorkspace: true }],
      };
      workspaceStates.set("fixture-a", workspace);
      ({
        applyUiMode, getUiMode, selectTab, changeLanguage, message, problem, jsonApi,
        renderHistory, renderThreadHeader, renderRollback, renderProbe, clearHistory, refreshJobs,
        setJobs: jobs => { workspace.jobs = jobs; },
        setHistory: history => { workspace.history = history; },
        setThread: job => { thread = { snapshot: job, abort: new AbortController(), calls: new Map(), cards: [], cursor: 0 }; },
        setProbe: value => { probe = value; renderProbe(); },
        setRestricted: () => { session.trustWorkspace = false; renderHistoryClear(); },
        panel: () => activePanel,
      });
    `;
    return { vm: runInNewContext(setup, { ...context, setInterval() {}, ...globals }), byId };
  };

  const restoredJob = {
    job_id: "job-restored", status: "interrupted", task: "restored task", steps: 1, patch: "",
    persisted: true, rollback_available: false, rollback_status: "unavailable",
    rollback_reason: "Rollback is only available in the session that ran the task.",
  };

  await t.test("standard mode hides advanced entries and developer mode expands them without losing the draft", () => {
    const { vm, byId } = openWindow();
    assert.equal(vm.getUiMode(), "standard");
    for (const panel of ["dashboard", "mcp", "pool"]) assert.equal(byId("tab-" + panel).hidden, true, panel);
    assert.equal(byId("run-extras").hidden, true);
    assert.equal(byId("mode-standard").getAttribute("aria-pressed"), "true");
    assert.equal(byId("mode-developer").getAttribute("aria-pressed"), "false");

    byId("task").value = "draft task";
    byId("max-steps").value = "7";
    byId("run-extras").open = true;
    byId("mode-developer").listeners.get("click")();
    assert.equal(storage.get("harness-ui-mode"), "developer");
    for (const panel of ["dashboard", "mcp", "pool"]) assert.equal(byId("tab-" + panel).hidden, false, panel);
    assert.equal(byId("run-extras").hidden, false);
    assert.equal(byId("run-extras").open, true);
    assert.equal(byId("mode-developer").getAttribute("aria-pressed"), "true");
    assert.equal(byId("task").value, "draft task");
    assert.equal(byId("max-steps").value, "7");

    vm.selectTab(byId("tab-pool"));
    assert.equal(vm.panel(), "pool");
    byId("mode-standard").listeners.get("click")();
    assert.equal(vm.panel(), "solve");
    assert.equal(byId("tab-pool").hidden, true);
    assert.equal(byId("pool").hidden, true);
    assert.equal(byId("solve").hidden, false);
    assert.equal(byId("task").value, "draft task");
    assert.equal(byId("max-steps").value, "7");

    byId("mode-developer").listeners.get("click")();
    const reopened = openWindow();
    assert.equal(reopened.vm.getUiMode(), "developer");
    assert.equal(reopened.byId("tab-dashboard").hidden, false);
    assert.equal(reopened.byId("run-extras").hidden, false);
  });

  await t.test("known error codes render a plain sentence, an action and only the desensitized code", () => {
    const { vm, byId } = openWindow();
    const expected = {
      provider_auth_failed: ["errorProviderAuth", "errorOpenSettings"],
      workspace_session_expired: ["errorWorkspaceSession", "errorReconnect"],
      provider_rate_limited: ["errorRateLimited", null],
      provider_quota_exceeded: ["errorQuota", "errorOpenSettings"],
      provider_timeout: ["errorTimeout", "errorOpenSettings"],
      missing_git: ["errorMissingGit", "gitRecheck"],
      budget_limit_exceeded: ["errorBudgetLimit", "errorOpenSettings"],
    };
    for (const [code, [textKey, actionKey]] of Object.entries(expected)) {
      vm.problem("solve-message", "requestFailed", { detail: "Traceback (most recent call last)", code });
      const node = byId("solve-message");
      assert.equal(node.hidden, false, code);
      const notice = node.children[0];
      assert.equal(notice.children[0].textContent, i18n.t(textKey), code);
      assert.equal(notice.children.at(-1).textContent, i18n.t("errorCodeLabel", { code }), code);
      assert.equal(notice.children.some(child => String(child.textContent).includes("Traceback")), false, code);
      if (actionKey) {
        const button = notice.children[1];
        assert.equal(button.textContent, i18n.t(actionKey), code);
        assert.equal(button.dataset.i18n, actionKey, code);
      } else {
        assert.equal(notice.children.length, 2, code);
      }
    }

    vm.problem("solve-message", "requestFailed", { detail: "plain failure" });
    assert.equal(byId("solve-message").children.length, 0);
    assert.equal(byId("solve-message").textContent, i18n.t("requestFailed") + "\nplain failure");
  });

  await t.test("error actions open Settings, reconnect the workspace and recheck Git", async () => {
    requests.length = 0;
    sessions.length = 0;
    const { vm, byId } = openWindow({ fetch: baseFetch });
    vm.problem("solve-message", "requestFailed", { code: "provider_auth_failed" });
    byId("solve-message").children[0].children[1].listeners.get("click")();
    assert.equal(vm.panel(), "settings");
    assert.equal(byId("settings").hidden, false);

    vm.problem("solve-message", "requestFailed", { code: "workspace_session_expired" });
    byId("solve-message").children[0].children[1].listeners.get("click")();
    await delay(0);
    assert.equal(sessions.length, 1);

    vm.problem("solve-message", "requestFailed", { code: "missing_git" });
    byId("solve-message").children[0].children[1].listeners.get("click")();
    await delay(0);
    assert.equal(requests.at(-1)[0], "/api/studio/git/check");
  });

  await t.test("language switching refreshes notices and buttons in place", () => {
    const { vm, byId } = openWindow();
    vm.problem("solve-message", "requestFailed", { code: "provider_quota_exceeded" });
    assert.equal(byId("solve-message").children[0].children[0].textContent, i18n.t("errorQuota"));
    vm.changeLanguage("en");
    assert.equal(byId("solve-message").children[0].children[0].textContent,
      i18n.dictionaries.en.errorQuota);
    assert.equal(byId("solve-message").children[0].children[1].textContent,
      i18n.dictionaries.en.errorOpenSettings);
    assert.equal(byId("solve-message").children[0].children[2].textContent, "Error code provider_quota_exceeded");
    vm.changeLanguage("zh-CN");
  });

  await t.test("failed Solve summaries and connection tests show the coded notice instead of raw output", () => {
    const { vm, byId } = openWindow();
    vm.setThread({ job_id: "job-failed", status: "error", task: "fixture task", steps: 2, patch: "",
      summary: "Solve failed", errors: ["boom"], error_code: "provider_timeout" });
    vm.renderThreadHeader();
    const summary = byId("summary-notice");
    assert.equal(summary.hidden, false);
    assert.equal(summary.children[0].children[0].textContent, i18n.t("errorTimeout"));
    assert.equal(byId("summary-errors").textContent, "boom");

    vm.setProbe({ ok: false, status_code: 401, detail: "Traceback (most recent call last)",
      error_code: "provider_auth_failed" });
    const output = byId("probe-result");
    assert.equal(output.hidden, false);
    assert.equal(output.children.some(child => child.tag === "pre"), false);
    const row = output.children.at(-1);
    assert.equal(row.className, "notice");
    assert.equal(row.children[0].children[0].textContent, i18n.t("errorProviderAuth"));

    vm.setProbe({ ok: false, detail: "Connection timed out" });
    assert.equal(byId("probe-result").children.at(-1).tag, "pre");
    assert.equal(byId("probe-result").children.at(-1).textContent, i18n.t("probeTimeout"));
  });

  await t.test("restored interrupted jobs stay read-only with rollback disabled and explained", () => {
    const { vm, byId } = openWindow();
    vm.setJobs([restoredJob]);
    vm.renderHistory();
    const button = byId("recent-jobs").children[0].children[0].children[0];
    assert.equal(button.children[0].dataset.tone, "warm");
    assert.equal(button.children[2].textContent, i18n.t("interrupted"));
    assert.equal(button.children[2].dataset.tone, "warm");
    assert.equal(button.children[3].textContent, i18n.t("historyRestored"));

    vm.setThread(restoredJob);
    vm.renderRollback();
    assert.equal(byId("rollback-job").disabled, true);
    assert.equal(byId("rollback-reason").hidden, false);
    assert.equal(byId("rollback-reason").textContent, restoredJob.rollback_reason);

    vm.setThread({ job_id: "job-live", status: "success", task: "live task", steps: 1,
      rollback_available: true, rollback_status: "available", rollback_reason: null });
    vm.renderRollback();
    assert.equal(byId("rollback-job").disabled, false);
    assert.equal(byId("rollback-reason").hidden, true);
  });

  await t.test("degraded history shows a non-blocking read-only hint", () => {
    const { vm, byId } = openWindow();
    vm.setHistory({ persisted_count: 3, degraded: true, degraded_reason: "history.db is locked" });
    vm.renderHistory();
    assert.equal(byId("history-degraded").hidden, false);
    assert.equal(byId("history-degraded").textContent,
      i18n.t("historyDegraded") + "\nhistory.db is locked");
    vm.setHistory({ persisted_count: 3, degraded: false, degraded_reason: null });
    vm.renderHistory();
    assert.equal(byId("history-degraded").hidden, true);
  });

  await t.test("clearing history confirms first, posts an empty body and refreshes the session list", async () => {
    requests.length = 0;
    const { vm, byId } = openWindow({ fetch: baseFetch });
    vm.setJobs([restoredJob]);
    vm.renderHistory();
    assert.equal(byId("clear-history").hidden, false);
    assert.equal(byId("clear-history-confirm").hidden, true);

    byId("clear-history").listeners.get("click")();
    assert.equal(byId("clear-history").hidden, true);
    assert.equal(byId("clear-history-confirm").hidden, false);
    assert.equal(byId("clear-history-message").hidden, true);
    assert.equal(requests.length, 0);

    byId("clear-history-confirm-button").listeners.get("click")();
    await delay(0);
    const cleared = requests.find(([route]) => route === "/api/studio/solve/history/clear");
    assert.deepEqual(cleared, ["/api/studio/solve/history/clear", "POST", "{}"]);
    assert.equal(byId("clear-history-message").textContent,
      i18n.t("historyCleared", { cleared: 2, retained: 1 }));
    assert.equal(byId("clear-history-confirm").hidden, true);
    assert.equal(byId("clear-history").hidden, false);
    assert.equal(requests.at(-1)[0], "/api/studio/solve/jobs");

    byId("clear-history").listeners.get("click")();
    byId("clear-history-cancel").listeners.get("click")();
    assert.equal(byId("clear-history-confirm").hidden, true);
    assert.equal(byId("clear-history").hidden, false);
    assert.equal(requests.filter(([route]) => route === "/api/studio/solve/history/clear").length, 1);
    assert.ok(vm);
  });

  await t.test("restricted workspaces cannot clear history", async () => {
    requests.length = 0;
    const { vm, byId } = openWindow({ fetch: baseFetch });
    vm.setRestricted();
    vm.renderHistory();
    assert.equal(byId("clear-history").disabled, true);
    byId("clear-history").listeners.get("click")();
    byId("clear-history-confirm-button").listeners.get("click")();
    await delay(0);
    assert.equal(requests.length, 0);
  });
});

async function stage5Renderer(sources, session, handlers = {}, respond = () => null, storage = new Map()) {
  const nodes = new Map();
  const elements = [];
  const afterEvents = () => new Promise(setImmediate);
  const ipc = new EventEmitter();
  const calls = [];
  const requests = [];
  const intervals = [];
  const window = new EventTarget();
  const document = Object.assign(new EventTarget(), {
    documentElement: { dataset: {} },
    body: { dataset: {} },
    getElementById: id => nodes.get(id) ?? null,
    querySelectorAll: selector => selector === "#tabs [role=tab]"
      ? elements.filter(node => node.getAttribute("role") === "tab" && node.dataset.panel)
      : elements.filter(node => node.matches(selector)),
    createElement: tag => new Node(tag),
    createTextNode: value => Object.assign(new Node("#text"), { textContent: value }),
    createDocumentFragment: () => new Node("#fragment"),
  });

  class Node extends EventTarget {
    constructor(tag) {
      super();
      this.tag = tag;
      this.children = [];
      this.dataset = {};
      this.attributes = new Map();
      this.classList = { add() {}, toggle() {} };
      this.style = { setProperty() {} };
      this.value = "";
      this.checked = false;
      this.hidden = false;
      this.disabled = false;
      this.open = false;
      this.scrollTop = 0;
      this.text = "";
    }
    set textContent(value) { this.text = String(value ?? ""); this.children = []; }
    get textContent() { return this.text + this.children.map(node => node.textContent).join(""); }
    set id(id) { nodes.set(id, this); }
    setAttribute(name, value) {
      this.attributes.set(name, String(value));
      if (name === "class") this.className = String(value);
      if (name.startsWith("data-")) {
        const key = name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
        this.dataset[key] = String(value);
      }
    }
    getAttribute(name) { return this.attributes.get(name) ?? null; }
    removeAttribute(name) { this.attributes.delete(name); }
    append(...children) {
      for (const node of children) {
        const added = node.tag === "#fragment" ? node.children : [node];
        for (const child of added) child.parentNode = this;
        this.children.push(...added);
      }
    }
    replaceChildren(...children) { this.text = ""; this.children = []; this.append(...children); }
    remove() {
      if (!this.parentNode) return;
      this.parentNode.children = this.parentNode.children.filter(child => child !== this);
      this.parentNode = null;
    }
    before() {}
    contains(node) { return node === this || this.children.some(child => child.contains(node)); }
    matches(selector) {
      if (selector.startsWith(".")) return (this.className ?? "").split(/\s+/).includes(selector.slice(1));
      if (/^\[[-\w]+\]$/.test(selector)) return this.attributes.has(selector.slice(1, -1));
      return this.tag === selector;
    }
    querySelectorAll(selector) {
      return this.children.flatMap(node => [...(node.matches(selector) ? [node] : []), ...node.querySelectorAll(selector)]);
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }
    focus() { document.activeElement = this; }
    setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
    click() { if (!this.disabled) this.dispatchEvent(new Event("click")); }
    reset() {
      for (const id of ["task", "thinking", "explorer", "max-steps", "max-cost", "solve-mcp"]) nodes.get(id).value = "";
      for (const id of ["repomap", "verification", "compaction", "loop-guard", "solve-strict"]) nodes.get(id).checked = false;
    }
  }

  // Build the static controls from the real markup. Renderer-created children keep their DOM hierarchy.
  for (const [, tag, attributes] of sources.markup.matchAll(/<([\w-]+)\b([^>]*)>/g)) {
    if (!/\b(?:id|data-[\w-]+)=/.test(attributes)) continue;
    const node = new Node(tag);
    elements.push(node);
    for (const [, name, value] of attributes.matchAll(/([\w-]+)="([^"]*)"/g)) node.setAttribute(name, value);
    const id = node.getAttribute("id");
    if (id) node.id = id;
    node.type = node.getAttribute("type") ?? "";
    node.value = node.getAttribute("value") ?? "";
    node.hidden = /(?:^|\s)hidden(?:\s|$)/.test(attributes);
  }

  const update = { appVersion: "1.3.0", status: "idle", channel: "stable" };
  const ipcHandlers = {
    "get-session": () => session,
    "get-update-state": () => update,
    browser: () => null,
    ...handlers,
  };
  ipc.invoke = async (channel, ...args) => {
    const name = channel.replace(/^harness:/, "");
    calls.push([name, ...args]);
    return ipcHandlers[name]?.(...args);
  };
  runInNewContext(sources.preload, {
    process: { isMainFrame: true }, location: { href: "harness-studio://workbench/index.html" },
    require: () => ({
      ipcRenderer: ipc,
      contextBridge: { exposeInMainWorld: (key, value) => { window[key] = value; } },
    }),
  });
  const context = {
    window, document, navigator: { language: "zh-CN" },
    localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) },
    AbortController, TextDecoderStream, URL, URLSearchParams, clearTimeout, setTimeout,
    setInterval(callback, period) { intervals.push({ callback, period }); },
    ResizeObserver: class { observe() {} disconnect() {} },
    fetch: async (route, { method, headers, body }) => {
      const request = { route, method, token: headers["X-Harness-Token"], body };
      requests.push(request);
      const result = respond(request);
      if (result) return result;
      const payload = {
        "/api/studio/status": { git: { status: "ready" } },
        "/api/studio/settings": { llm: {}, harness: {}, runtime: {}, context: {}, model_presets: [] },
        "/api/studio/solve/jobs": { jobs: [] },
        "/api/studio/approvals": { approvals: [] },
        "/api/studio/terminal/status": { cwd: "synthetic-workspace", running: false },
      }[route];
      return { ok: !!payload, status: payload ? 200 : 404, json: async () => payload };
    },
  };
  runInNewContext(sources.i18n, context);
  runInNewContext(sources.app, context);
  await afterEvents();
  assert.deepEqual(intervals.map(({ period }) => period), [3000]);
  return {
    byId: id => nodes.get(id), document, window, ipc, calls, requests, afterEvents,
    click: id => nodes.get(id).click(),
    tick: intervals[0].callback,
    emitSession: next => ipc.emit("harness:session-changed", {}, next),
    emitUpdate: next => ipc.emit("harness:update-state", {}, { ...update, ...next }),
    i18n: window.HarnessI18n,
  };
}

function stage5Workspace(name, status = "running", fields = {}) {
  return {
    id: "synthetic-" + name, workspaceDir: "synthetic-" + name, trustWorkspace: true, status,
    token: status === "running" ? "synthetic-token-" + name : null,
    ...fields,
  };
}

function stage5Session(workspaces, active = workspaces[0]) {
  return {
    workspaces, activeWorkspaceId: active.id, workspaceDir: active.workspaceDir, token: active.token,
    trustWorkspace: active.trustWorkspace, status: active.status, platform: "linux", appVersion: "1.3.0",
  };
}

test("Stage 5 renderer recovery, updates and diagnostics work offline through the preload", async t => {
  const [markup, i18n, app, preload] = await Promise.all([
    read("renderer/index.html"), read("renderer/i18n.js"), read("renderer/app.js"), read("preload.js"),
  ]);
  const alpha = stage5Workspace("alpha");
  const beta = stage5Workspace("beta");
  const open = (handlers, respond, session = stage5Session([alpha])) =>
    stage5Renderer({ markup, i18n, app, preload }, session, handlers, respond);
  const workspaceButton = (byId, entry) => byId("workspace-list").children
    .map(row => row.children[0]).find(button => button.dataset.workspace === entry.id);
  const badge = button => button.children.find(node => node.className === "badge workspace-status");

  await t.test("recovery retains drafts and the selected view, discards old approvals and restarts once per click", async () => {
    const recovered = stage5Workspace("alpha", "running", { token: "synthetic-token-alpha-restarted" });
    let restart = Promise.withResolvers();
    const { byId, click, calls, requests, emitSession, tick, afterEvents, i18n: { t: tr } } = await open({
      "restart-workspace": () => restart.promise,
    }, ({ route, token }) => route === "/api/studio/approvals" && token === alpha.token ? {
      ok: true,
      json: async () => ({
        approvals: [{ id: "synthetic-old-approval", source: "solve", command: "synthetic-approval-command" }],
      }),
    } : null);
    const banner = byId("recovery-banner");
    const restartButton = byId("recovery-restart");
    const button = () => workspaceButton(byId, alpha);
    assert.equal(banner.hidden, true);
    assert.equal(button().children[0].dataset.tone, "good");
    assert.equal(badge(button()), undefined);
    click("toggle-terminal");
    byId("task").value = "synthetic task draft";
    byId("run-model").value = "synthetic-model";
    byId("repomap").checked = true;
    byId("max-steps").value = "7";
    byId("run-extras").open = true;
    byId("terminal-input").value = "synthetic terminal draft";
    click("tab-settings");
    const expectDraftAndView = () => {
      assert.equal(byId("task").value, "synthetic task draft");
      assert.equal(byId("run-model").value, "synthetic-model");
      assert.equal(byId("repomap").checked, true);
      assert.equal(byId("max-steps").value, "7");
      assert.equal(byId("run-extras").open, true);
      assert.equal(byId("terminal-input").value, "synthetic terminal draft");
      assert.equal(byId("tab-settings").getAttribute("aria-selected"), "true");
      assert.equal(byId("side-panel").hidden, false);
      assert.equal(byId("side-tab-terminal").getAttribute("aria-selected"), "true");
    };
    await afterEvents();
    tick();
    await afterEvents();
    expectDraftAndView();
    assert.equal(byId("approval").hidden, false);
    assert.equal(byId("approval-command").textContent, "synthetic-approval-command");

    const recovering = stage5Workspace("alpha", "recovering", {
      lastExitCode: 23, lastExitSignal: "SIGTERM", lastErrorCode: "backend_exited", restartAttempts: 1,
    });
    requests.length = 0;
    emitSession(stage5Session([recovering]));
    assert.equal(banner.hidden, false);
    assert.equal(banner.dataset.tone, "warn");
    assert.equal(byId("recovery-banner-title").textContent, tr("recoveryRecoveringTitle"));
    assert.equal(byId("recovery-banner-text").textContent, tr("recoveryRecoveringText"));
    assert.equal(byId("recovery-banner-detail").hidden, false);
    assert.equal(byId("recovery-banner-detail").textContent, [
      tr("exitCode", { code: 23 }), tr("recoveryExitSignal", { signal: "SIGTERM" }),
      tr("recoveryErrorBackendExited"), tr("recoveryAttempts", { count: 1 }),
    ].join(" · "));
    assert.equal(restartButton.disabled, true);
    assert.equal(restartButton.textContent, tr("recoveryRecoveringAction"));
    assert.equal(badge(button()).textContent, tr("workspaceRecovering"));
    assert.equal(badge(button()).dataset.tone, "warm");
    assert.equal(byId("approval").hidden, true);
    click("approval-allow");
    click("recovery-restart");
    tick();
    await afterEvents();
    assert.deepEqual(requests, []);
    assert.equal(calls.some(([name]) => name === "restart-workspace"), false);
    expectDraftAndView();

    emitSession(stage5Session([{ ...recovering, status: "crashed", lastErrorCode: "backend_restart_failed" }]));
    assert.equal(banner.hidden, false);
    assert.equal(banner.dataset.tone, "error");
    assert.equal(byId("recovery-banner-title").textContent, tr("recoveryCrashedTitle"));
    assert.equal(byId("recovery-banner-text").textContent, tr("recoveryCrashedText"));
    assert.ok(byId("recovery-banner-detail").textContent.includes(tr("recoveryErrorRestartFailed")));
    assert.equal(badge(button()).textContent, tr("workspaceCrashed"));
    assert.equal(badge(button()).dataset.tone, "bad");
    assert.equal(restartButton.disabled, false);
    assert.equal(restartButton.textContent, tr("recoveryRestart"));
    assert.equal(byId("recovery-banner-error").hidden, true);
    expectDraftAndView();

    click("recovery-restart");
    assert.equal(restartButton.disabled, true);
    assert.equal(restartButton.textContent, tr("recoveryRestarting"));
    click("recovery-restart");
    assert.deepEqual(calls.filter(([name]) => name === "restart-workspace"), [["restart-workspace", alpha.id]]);
    restart.reject(new Error("synthetic-restart-failure"));
    await afterEvents();
    assert.equal(restartButton.disabled, false);
    assert.equal(byId("recovery-banner-error").hidden, false);
    assert.equal(byId("recovery-banner-error").textContent, tr("recoveryFailed"));
    expectDraftAndView();

    restart = Promise.withResolvers();
    click("recovery-restart");
    assert.equal(byId("recovery-banner-error").hidden, true);
    restart.resolve(stage5Session([recovered]));
    await afterEvents();
    assert.equal(banner.hidden, true);
    expectDraftAndView();
    assert.equal(badge(button()), undefined);
    assert.equal(byId("approval").hidden, true);
    assert.deepEqual(calls.filter(([name]) => name === "restart-workspace"), [
      ["restart-workspace", alpha.id], ["restart-workspace", alpha.id],
    ]);
    assert.ok(requests.some(request => request.route === "/api/studio/status" && request.token === recovered.token));
    assert.ok(requests.every(({ method, token }) => method === "GET" && token === recovered.token));
  });

  await t.test("a healthy workbench remains selectable and polling skips tokenless workspaces", async () => {
    const crashed = stage5Workspace("alpha", "crashed");
    const tokenless = stage5Workspace("beta", "running", { token: null });
    const { byId, click, calls, requests, emitSession, tick, afterEvents } = await open({
      "select-workspace": () => stage5Session([crashed, beta], beta),
    }, undefined, stage5Session([crashed, beta]));
    assert.equal(byId("recovery-banner").hidden, false);
    assert.equal(workspaceButton(byId, alpha).getAttribute("aria-current"), "true");
    workspaceButton(byId, beta).click();
    await afterEvents();
    assert.deepEqual(calls.filter(([name]) => name === "select-workspace"), [["select-workspace", beta.id]]);
    assert.equal(byId("recovery-banner").hidden, true);
    assert.equal(workspaceButton(byId, beta).getAttribute("aria-current"), "true");
    assert.equal(workspaceButton(byId, alpha).getAttribute("aria-current"), "false");
    assert.equal(badge(workspaceButton(byId, alpha)).dataset.tone, "bad");
    assert.equal(badge(workspaceButton(byId, beta)), undefined);
    assert.equal(workspaceButton(byId, beta).children[0].dataset.tone, "good");

    click("toggle-terminal");
    await afterEvents();
    requests.length = 0;
    tick();
    await afterEvents();
    assert.deepEqual(requests.map(({ route, token }) => [route, token]), [
      ["/api/studio/solve/jobs", beta.token], ["/api/studio/approvals", beta.token],
      ["/api/studio/terminal/status", beta.token],
    ]);
    emitSession(stage5Session([crashed, tokenless], tokenless));
    await afterEvents();
    requests.length = 0;
    tick();
    await afterEvents();
    assert.deepEqual(requests, []);
    assert.equal(byId("side-tab-terminal").getAttribute("aria-selected"), "true");
  });

  await t.test("updates render every state, channel, block reason, error and recovery notice", async () => {
    const candidate = "1.4.0-beta.1";
    const { byId, click, calls, emitUpdate, afterEvents, i18n: { t: tr } } = await open({
      "set-update-channel": channel => ({ channel, status: "idle", appVersion: "1.3.0" }),
      "check-updates": () => ({ channel: "beta", status: "downloaded", updateVersion: candidate }),
      "install-update": () => ({ channel: "beta", status: "blocked", blockedReason: "active_jobs" }),
    });
    const banner = byId("update-banner");
    const card = byId("update-status-text");
    const stable = byId("update-channel-stable");
    const betaChannel = byId("update-channel-beta");
    const expectChannel = channel => {
      assert.equal(stable.getAttribute("aria-pressed"), String(channel === "stable"));
      assert.equal(betaChannel.getAttribute("aria-pressed"), String(channel === "beta"));
    };
    assert.equal(byId("update-version").textContent, "v1.3.0");
    click("tab-settings");
    assert.equal(byId("settings").hidden, false);
    expectChannel("stable");
    click("update-channel-beta");
    await afterEvents();
    expectChannel("beta");
    click("update-channel-stable");
    await afterEvents();
    expectChannel("stable");
    click("update-channel-stable");
    assert.deepEqual(calls.filter(([name]) => name === "set-update-channel"), [
      ["set-update-channel", "beta"], ["set-update-channel", "stable"],
    ]);

    for (const [status, suffix, tone, busy] of [
      ["unsupported", "Unsupported", "", false], ["idle", "Idle", "", false],
      ["checking", "Checking", "warm", true], ["up_to_date", "UpToDate", "good", false],
      ["blocked", "Blocked", "bad", false], ["downloading", "Downloading", "warm", true],
      ["downloaded", "Downloaded", "good", false], ["installing", "Installing", "warm", true],
      ["error", "Error", "bad", false],
    ]) {
      const ready = status === "downloaded";
      emitUpdate({ status, ...(ready ? { updateVersion: candidate } : {}) });
      const statusBadge = byId("update-status-badge");
      assert.equal(statusBadge.textContent, tr("updateBadge" + suffix), status);
      assert.equal(statusBadge.dataset.tone, tone, status);
      assert.equal(card.textContent, tr("updateStatus" + suffix)
        + (ready ? " " + tr("updateAvailableVersion", { version: candidate }) : ""), status);
      assert.equal(byId("update-check").disabled, busy, status);
      assert.equal(byId("update-install").hidden, !ready, status);
      assert.equal(byId("update-install").disabled, !ready, status);
      assert.equal(byId("update-install-hint").hidden, !ready, status);
      assert.equal(banner.hidden, !ready, status);
      if (ready) {
        assert.equal(banner.dataset.tone, "info");
        assert.equal(byId("update-banner-title").textContent, tr("updateReadyTitle"));
        assert.equal(byId("update-banner-text").textContent, tr("updateReadyText", { version: candidate }));
        assert.equal(byId("update-banner-install").hidden, false);
        assert.equal(byId("update-banner-install").disabled, false);
      }
    }
    for (const [blockedReason, suffix] of [
      ["unsigned_dev", "UnsignedDev"], ["linux_deb_manual", "LinuxDebManual"],
      ["rollout_paused", "RolloutPaused"], ["outside_rollout", "OutsideRollout"],
      ["release_changed", "ReleaseChanged"], ["active_jobs", "ActiveJobs"],
      ["workspace_unavailable", "WorkspaceUnavailable"], ["workspace_busy", "WorkspaceBusy"],
      ["draft_confirmation_canceled", "DraftConfirmationCanceled"],
    ]) {
      const status = ["unsigned_dev", "linux_deb_manual"].includes(blockedReason) ? "unsupported" : "blocked";
      emitUpdate({ status, blockedReason });
      assert.ok(card.textContent.endsWith(tr("updateBlocked" + suffix)), blockedReason);
      assert.equal(banner.hidden, true, blockedReason);
    }
    for (const [errorCode, suffix] of [
      ["signature_invalid", "SignatureInvalid"], ["checksum_mismatch", "ChecksumMismatch"],
      ["network_error", "Network"], ["update_failed", "Failed"],
    ]) {
      emitUpdate({ status: "error", errorCode });
      assert.equal(card.textContent, tr("updateStatusError") + " " + tr("updateError" + suffix), errorCode);
      assert.equal(banner.hidden, true, errorCode);
    }
    for (const [migrationNotice, suffix] of [
      ["signed_repair_required", "SignedRepairRequired"], ["upgrade_backup_preserved", "UpgradeBackupPreserved"],
      ["rollback_reconciliation_required", "RollbackReconciliation"],
      ["migration_reconciliation_required", "MigrationReconciliation"], ["upgrade_start_failed", "UpgradeStartFailed"],
    ]) {
      emitUpdate({ migrationNotice });
      assert.equal(banner.hidden, false, migrationNotice);
      assert.equal(banner.dataset.tone, "warn", migrationNotice);
      assert.equal(byId("update-banner-title").textContent, tr("updateAttentionTitle"));
      assert.equal(byId("update-banner-text").textContent, tr("updateMigration" + suffix), migrationNotice);
      assert.ok(card.textContent.endsWith(tr("updateMigration" + suffix)), migrationNotice);
      assert.equal(byId("update-banner-install").hidden, true, migrationNotice);
      assert.equal(byId("update-banner-install").disabled, true, migrationNotice);
    }
    emitUpdate({ rollbackAvailable: true, previousVersion: "1.2.0" });
    const rollback = tr("updateRollbackAvailable", { version: "1.2.0" });
    assert.equal(banner.hidden, false);
    assert.equal(byId("update-banner-text").textContent, rollback);
    assert.ok(card.textContent.endsWith(rollback));
    click("tab-solve");
    click("update-banner-settings");
    assert.equal(byId("tab-settings").getAttribute("aria-selected"), "true");
    emitUpdate({ rollbackAvailable: true });
    assert.equal(byId("update-banner-text").textContent, tr("updateRollbackAvailableUnknown"));
    assert.ok(card.textContent.endsWith(tr("updateRollbackAvailableUnknown")));
    emitUpdate({ rollbackAvailable: false, previousVersion: "1.2.0", rolloutPercent: 25 });
    assert.equal(banner.hidden, true);
    assert.equal(card.textContent, tr("updateStatusIdle") + " " + tr("updateRolloutPercent", { percent: 25 }));
    emitUpdate({ rolloutPaused: true, rolloutPercent: 25 });
    assert.equal(card.textContent, tr("updateStatusIdle") + " " + tr("updateRolloutPaused"));

    click("update-check");
    await afterEvents();
    expectChannel("beta");
    assert.equal(banner.hidden, false);
    click("update-banner-install");
    await afterEvents();
    assert.deepEqual(calls.filter(([name]) => ["check-updates", "install-update"].includes(name)), [
      ["check-updates"], ["install-update"],
    ]);
    assert.equal(banner.hidden, true);
    assert.ok(card.textContent.endsWith(tr("updateBlockedActiveJobs")));
  });

  await t.test("budget actions, diagnostic tabs and export results redraw in both languages and unsubscribe on pagehide", async () => {
    const fileName = "synthetic-diagnostics.zip";
    const preview = {
      generatedAt: "2026-01-02T03:04:05.000Z", offline: true,
      files: [
        { name: "summary.json", content: '{"fixture":"synthetic-summary"}' },
        { name: "workspaces.json", content: '{"fixture":"synthetic-workspaces"}' },
      ],
    };
    let exportResult = Promise.withResolvers();
    const { byId, click, calls, document, window, ipc, emitSession, emitUpdate, afterEvents, i18n: { dictionaries } } =
      await open({
        "preview-diagnostics": () => preview,
        "export-diagnostics": () => exportResult.promise,
      }, ({ route }) => route === "/api/studio/solve/start" ? {
        ok: false, status: 409,
        json: async () => ({ error: "synthetic-internal-detail", error_code: "budget_reconciliation_required" }),
      } : null);

    byId("task").value = "synthetic reconciliation task";
    assert.equal(byId("start").disabled, false);
    byId("solve-form").dispatchEvent(new Event("submit", { cancelable: true }));
    await afterEvents();
    const error = byId("solve-message");
    const actions = () => error.children.filter(node => node.tag === "button");
    assert.ok(error.textContent.includes(dictionaries["zh-CN"].errorBudgetReconciliation));
    assert.ok(error.textContent.includes("budget_reconciliation_required"));
    assert.doesNotMatch(error.textContent, /synthetic-internal-detail/);
    assert.deepEqual(actions().map(node => node.textContent), [
      dictionaries["zh-CN"].errorOpenDiagnostics, dictionaries["zh-CN"].errorOpenSettings,
    ]);
    click("lang-en");
    assert.ok(error.textContent.includes(dictionaries.en.errorBudgetReconciliation));
    assert.deepEqual(actions().map(node => node.textContent), [
      dictionaries.en.errorOpenDiagnostics, dictionaries.en.errorOpenSettings,
    ]);
    click("lang-zh");
    actions()[1].click();
    assert.equal(byId("tab-settings").getAttribute("aria-selected"), "true");
    click("tab-solve");
    actions()[0].click();
    const modal = byId("diagnostics-modal");
    assert.equal(modal.hidden, false);
    assert.equal(document.activeElement, byId("diagnostics-close"));
    assert.equal(byId("diagnostics-save").disabled, true);
    await afterEvents();
    const tabs = () => byId("diagnostics-tabs").children;
    assert.deepEqual(tabs().map(node => node.textContent), preview.files.map(file => file.name));
    assert.equal(tabs()[0].getAttribute("aria-pressed"), "true");
    assert.equal(tabs()[1].getAttribute("aria-pressed"), "false");
    assert.equal(byId("diagnostics-content").textContent, preview.files[0].content);
    tabs()[1].click();
    assert.equal(tabs()[0].getAttribute("aria-pressed"), "false");
    assert.equal(tabs()[1].getAttribute("aria-pressed"), "true");
    assert.equal(byId("diagnostics-content").textContent, preview.files[1].content);
    assert.equal(byId("diagnostics-offline").hidden, false);
    assert.equal(byId("diagnostics-offline-note").hidden, false);
    assert.equal(byId("diagnostics-offline").textContent, dictionaries["zh-CN"].diagnosticsOfflineBadge);

    click("diagnostics-save");
    assert.equal(byId("diagnostics-save").disabled, true);
    assert.equal(byId("diagnostics-message").textContent, dictionaries["zh-CN"].diagnosticsSaving);
    exportResult.resolve({ saved: true, fileName, bytes: 321 });
    await afterEvents();
    assert.equal(byId("diagnostics-message").hidden, false);
    assert.ok(byId("diagnostics-message").textContent.includes(fileName));
    assert.ok(byId("diagnostics-message").textContent.includes("321"));
    assert.equal(byId("diagnostics-save").disabled, false);
    exportResult = Promise.withResolvers();
    click("diagnostics-save");
    exportResult.resolve({ canceled: true });
    await afterEvents();
    assert.equal(byId("diagnostics-message").textContent, dictionaries["zh-CN"].diagnosticsCanceled);
    assert.deepEqual(calls.filter(([name]) => ["preview-diagnostics", "export-diagnostics"].includes(name)), [
      ["preview-diagnostics"], ["export-diagnostics"], ["export-diagnostics"],
    ]);

    emitSession(stage5Session([stage5Workspace("alpha", "crashed")]));
    emitUpdate({ channel: "beta", status: "error", migrationNotice: "upgrade_start_failed" });
    for (const [id, lang] of [["lang-en", "en"], ["lang-zh", "zh-CN"]]) {
      click(id);
      const dict = dictionaries[lang];
      assert.equal(document.documentElement.lang, lang);
      assert.equal(byId(id).getAttribute("aria-pressed"), "true");
      assert.equal(byId("recovery-banner-title").textContent, dict.recoveryCrashedTitle);
      assert.equal(badge(workspaceButton(byId, alpha)).textContent, dict.workspaceCrashed);
      assert.equal(byId("update-banner-title").textContent, dict.updateAttentionTitle);
      assert.equal(byId("update-banner-text").textContent, dict.updateMigrationUpgradeStartFailed);
      assert.equal(byId("update-status-badge").textContent, dict.updateBadgeError);
      assert.equal(byId("update-channel-beta").textContent, dict.updateChannelBeta);
      assert.equal(byId("diagnostics-title").textContent, dict.diagnosticsTitle);
      assert.equal(byId("diagnostics-offline").textContent, dict.diagnosticsOfflineBadge);
      assert.equal(byId("diagnostics-offline-note").textContent, dict.diagnosticsOfflineNote);
      assert.equal(byId("diagnostics-message").textContent, dict.diagnosticsCanceled);
      assert.equal(byId("diagnostics-content").textContent, preview.files[1].content);
      assert.equal(tabs()[1].getAttribute("aria-pressed"), "true");
    }

    document.dispatchEvent(Object.assign(new Event("keydown"), { key: "Enter" }));
    assert.equal(modal.hidden, false);
    document.dispatchEvent(Object.assign(new Event("keydown"), { key: "Escape" }));
    assert.equal(modal.hidden, true);
    click("update-banner-diagnostics");
    await afterEvents();
    assert.equal(modal.hidden, false);
    assert.equal(byId("diagnostics-content").textContent, preview.files[0].content);
    click("diagnostics-close");
    assert.equal(modal.hidden, true);
    const channels = ["harness:session-changed", "harness:update-state", "harness:browser-state"];
    assert.deepEqual(channels.map(name => ipc.listenerCount(name)), [1, 1, 1]);
    window.dispatchEvent(new Event("pagehide"));
    assert.deepEqual(channels.map(name => ipc.listenerCount(name)), [0, 0, 0]);
    emitSession(stage5Session([alpha]));
    emitUpdate({ status: "up_to_date" });
    assert.equal(byId("recovery-banner").hidden, false);
    assert.equal(byId("update-status-badge").textContent, dictionaries["zh-CN"].updateBadgeError);
  });
});

test("Desktop workbench chrome and interactions work offline", async t => {
  const [markup, i18n, app, preload] = await Promise.all([
    read("renderer/index.html"), read("renderer/i18n.js"), read("renderer/app.js"), read("preload.js"),
  ]);
  const alpha = stage5Workspace("alpha", "running", { workspaceDir: "fixtures/demo-repo" });
  const macSession = (...workspaces) => ({ ...stage5Session(workspaces), platform: "darwin" });
  const settings = {
    llm: { model: "fixture-model", api_key_configured: true },
    harness: {}, sandbox: {}, context: {}, model_presets: [],
  };
  const json = payload => ({ ok: true, json: async () => payload });
  const open = ({ session = macSession(alpha), respond, storage } = {}) =>
    stage5Renderer({ markup, i18n, app, preload }, session, {}, request =>
      respond?.(request) ?? (request.route === "/api/studio/settings" ? json(settings) : null), storage);
  const key = (target, value, modifiers = {}) => {
    const event = Object.assign(new Event("keydown", { cancelable: true }), { key: value, ...modifiers });
    target.dispatchEvent(event);
    return event;
  };
  const enterText = (input, value, caret = value.length) => {
    input.value = value;
    input.setSelectionRange(caret, caret);
    input.dispatchEvent(new Event("input"));
  };
  const job = {
    job_id: "ab".repeat(16), status: "success", task: "Review fixture changes",
    summary: "## Fixture result\n\nTwo files reviewed.", steps: 4, cost_cny: 2.5,
  };
  const jobRoute = "/api/studio/solve/jobs/" + job.job_id;
  const eventFrame = (name, data) => new TextEncoder().encode(
    "event: " + name + "\ndata: " + JSON.stringify(data) + "\n\n",
  );
  const jobReplies = (snapshot, events) => ({ route }) => {
    if (route === "/api/studio/solve/jobs") return json({ jobs: [snapshot] });
    if (route === jobRoute) return json(snapshot);
    if (route === jobRoute + "/events") return {
      ok: true,
      body: events ?? new ReadableStream({
        start(controller) {
          controller.enqueue(eventFrame("done", snapshot));
          controller.close();
        },
      }),
    };
    return null;
  };
  const diffLines = [
    "diff --git a/src/format helper.txt b/src/format helper.txt",
    "index 1111111..2222222 100644",
    "--- a/src/format helper.txt",
    "+++ b/src/format helper.txt",
    "@@ -1,2 +1,3 @@",
    " context",
    "-before",
    "+after",
    "+extra",
    "@@ -12 +13 @@",
    "-old last line",
    "+new last line",
    "diff --git a/test/result.txt b/test/result.txt",
    "index 3333333..4444444 100644",
    "--- a/test/result.txt",
    "+++ b/test/result.txt",
    "@@ -1,3 +1 @@",
    " kept",
    "-first unused line",
    "-second unused line",
  ];
  const changedJob = { ...job, patch: diffLines.join("\r\n") + "\r\n" };
  const historyButtons = byId => byId("recent-jobs").querySelectorAll("button");

  await t.test("sidebar buttons and Cmd+B persist both layout states across renderer launches", async () => {
    const storage = new Map();
    const expectLayout = (renderer, collapsed) => {
      assert.equal(renderer.document.body.dataset.sidebar, collapsed ? "collapsed" : "expanded");
      for (const id of ["toggle-sidebar", "toggle-sidebar-inner"]) {
        const button = renderer.byId(id);
        assert.equal(button.getAttribute("aria-expanded"), String(!collapsed));
        assert.equal(button.getAttribute("aria-label"), renderer.i18n.t(collapsed ? "expandSidebar" : "toggleSidebar"));
      }
    };
    const first = await open({ storage });
    expectLayout(first, false);
    first.byId("task").value = "Fixture draft";
    first.click("toggle-sidebar");
    expectLayout(first, true);
    assert.equal(first.byId("task").value, "Fixture draft");
    assert.equal(storage.get("harness.desktop.sidebar"), "collapsed");

    const second = await open({ storage });
    expectLayout(second, true);
    assert.equal(key(second.document, "b", { metaKey: true }).defaultPrevented, true);
    expectLayout(second, false);
    assert.equal(storage.get("harness.desktop.sidebar"), "expanded");

    const third = await open({ storage });
    expectLayout(third, false);
    assert.equal(key(third.document, "b", { metaKey: true }).defaultPrevented, true);
    expectLayout(third, true);
    third.click("toggle-sidebar");
    expectLayout(third, false);
  });

  await t.test("workspace and Git capsules update with the welcome context and all four task cards", async () => {
    const beta = stage5Workspace("beta", "running", { workspaceDir: "fixtures/other-repo" });
    const session = macSession(alpha, beta);
    const { byId, document, emitSession, afterEvents, i18n: { t: tr } } = await open({
      session,
      respond: ({ route, token }) => route === "/api/studio/status"
        ? json({ git: { status: "ready", branch: token === alpha.token ? "feature/fixture" : null } })
        : null,
    });
    const context = byId("welcome-context");
    const values = () => context.querySelectorAll(".welcome-context-value").map(node => node.textContent);
    assert.equal(byId("workspace-name").textContent, "demo-repo");
    assert.equal(byId("workspace-name").title, alpha.workspaceDir);
    assert.equal(byId("workspace-branch").hidden, false);
    assert.equal(byId("workspace-branch-name").textContent, "feature/fixture");
    assert.equal(context.hidden, false);
    assert.deepEqual(values(), ["demo-repo", "feature/fixture", "fixture-model"]);
    assert.equal(context.querySelector(".badge").textContent, tr("workspaceTrusted"));

    const cards = document.querySelectorAll("[data-example]");
    assert.deepEqual(cards.map(card => card.dataset.example), [
      "architecturePrompt", "testsPrompt", "reviewPrompt", "refactorPrompt",
    ]);
    for (const card of cards) {
      assert.ok(card.matches(".example-card"));
      card.click();
      assert.equal(byId("task").value, tr(card.dataset.example));
      assert.equal(document.activeElement, byId("task"));
    }

    emitSession({ ...stage5Session([alpha, beta], beta), platform: "darwin" });
    await afterEvents();
    assert.equal(byId("workspace-name").textContent, "other-repo");
    assert.equal(byId("workspace-branch").hidden, true);
    assert.equal(byId("workspace-branch-name").textContent, "");
    assert.deepEqual(values(), ["other-repo", "fixture-model"]);
  });

  await t.test("run option count tracks all five controls, backend defaults and a new thread", async () => {
    const { byId, click, i18n: { t: tr } } = await open({
      respond: ({ route }) => route === "/api/studio/settings"
        ? json({ ...settings, context: { auto_compact: true } }) : null,
    });
    const count = byId("run-options-count");
    const expectCount = expected => {
      assert.equal(count.textContent, tr("runOptionsCount", { count: expected }));
      assert.equal(count.hidden, expected === 0);
    };
    assert.equal(byId("compaction").checked, true);
    expectCount(1);
    byId("compaction").checked = false;
    byId("compaction").dispatchEvent(new Event("change"));
    expectCount(0);
    for (const [index, id] of ["explorer", "repomap", "verification", "compaction", "loop-guard"].entries()) {
      const input = byId(id);
      if (id === "explorer") input.value = "preflight";
      else input.checked = true;
      input.dispatchEvent(new Event("change"));
      expectCount(index + 1);
    }
    click("new-thread");
    assert.equal(byId("compaction").checked, true);
    assert.equal(byId("explorer").value, "");
    expectCount(1);
  });

  await t.test("approval pill reflects the active workspace settings and opens the budget section", async () => {
    const beta = stage5Workspace("beta");
    const { byId, click, document, emitSession, afterEvents, i18n: { t: tr } } = await open({
      session: macSession(alpha, beta),
      respond: ({ route, token }) => route === "/api/studio/settings"
        ? json({ ...settings, harness: { require_command_approval: token === alpha.token } }) : null,
    });
    const pill = byId("composer-approval-pill");
    const text = byId("composer-approval-text");
    assert.equal(text.textContent, tr("approvalEnabled"));
    assert.equal(pill.dataset.tone, "warm");
    let scrollBlock;
    byId("budget-fields").scrollIntoView = ({ block }) => { scrollBlock = block; };
    click("composer-approval-pill");
    assert.equal(byId("tab-settings").getAttribute("aria-selected"), "true");
    assert.equal(byId("settings").hidden, false);
    assert.equal(document.activeElement, byId("tab-settings"));
    assert.equal(scrollBlock, "center");
    assert.equal(byId("setting-harness-require_command_approval").checked, true);

    emitSession({ ...stage5Session([alpha, beta], beta), platform: "darwin" });
    await afterEvents();
    assert.equal(text.textContent, tr("approvalDisabled"));
    assert.equal(pill.dataset.tone, "");
    assert.equal(byId("setting-harness-require_command_approval").checked, false);
  });

  await t.test("@ completion searches files, omits dotenv entries and replaces only the reference", async t => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const entries = [
      { kind: "file", name: "math+a.txt", path: "src/math+a.txt" },
      { kind: "file", name: "math+api.txt", path: "docs/math+api.txt" },
      { kind: "dir", name: "math+assets", path: "src/math+assets" },
      { kind: "file", name: ".env", path: "src/.env" },
      { kind: "file", name: "settings.txt", path: "src/.ENV.local/settings.txt" },
      { kind: "file", name: ".env.example", path: "src/placeholder.txt" },
    ];
    const { byId, document, requests, afterEvents, i18n: { t: tr } } = await open({
      respond: ({ route }) => route.startsWith("/api/studio/files/list?")
        ? json({ path: "", entries }) : null,
    });
    const task = byId("task");
    const menu = byId("composer-menu");
    const prefix = "Inspect @math+a";
    enterText(task, prefix + "then report", prefix.length);
    assert.equal(menu.hidden, false);
    assert.equal(menu.textContent, tr("composerLoading"));
    const fileRequests = () => requests.filter(({ route }) => route.startsWith("/api/studio/files/"));
    assert.deepEqual(fileRequests(), []);
    t.mock.timers.runAll();
    await afterEvents();
    assert.deepEqual(fileRequests().map(({ route, method, token }) => [route, method, token]), [
      ["/api/studio/files/list?path=&query=math%2Ba", "GET", alpha.token],
    ]);
    assert.deepEqual(menu.querySelectorAll(".composer-menu-detail").map(node => node.textContent), [
      "src/math+a.txt", "docs/math+api.txt",
    ]);
    assert.equal(key(task, "ArrowDown").defaultPrevented, true);
    assert.equal(menu.querySelectorAll(".composer-menu-item")[1].getAttribute("aria-current"), "true");
    assert.equal(key(task, "Enter").defaultPrevented, true);
    const inserted = "Inspect @docs/math+api.txt ";
    assert.equal(task.value, inserted + "then report");
    assert.equal(task.selectionStart, inserted.length);
    assert.equal(task.selectionEnd, inserted.length);
    assert.equal(document.activeElement, task);
    assert.equal(menu.hidden, true);
  });

  await t.test("slash commands preserve the draft on opening and relocalize the open menu", async () => {
    const { byId, click, document, i18n: { t: tr } } = await open();
    const task = byId("task");
    const menu = byId("composer-menu");
    const draft = "Keep this draft\nand its second line";
    enterText(task, draft);
    click("composer-slash-trigger");
    click("composer-slash-trigger");
    assert.equal(task.value, "/\n" + draft);
    assert.equal(task.selectionStart, 1);
    assert.equal(document.activeElement, task);
    assert.equal(menu.hidden, false);
    const command = label => menu.querySelectorAll(".composer-menu-item")
      .find(button => button.querySelector(".composer-menu-label").textContent === label);
    const help = label => command(label).querySelector(".composer-menu-detail").textContent;
    const initialHelp = help("/review");
    assert.equal(initialHelp, tr("slashReviewHelp"));
    click("lang-en");
    assert.equal(menu.hidden, false);
    assert.equal(task.value, "/\n" + draft);
    assert.equal(task.selectionStart, 1);
    assert.equal(menu.querySelector(".composer-menu-heading").textContent, "Slash commands");
    assert.equal(help("/review"), tr("slashReviewHelp"));
    assert.notEqual(help("/review"), initialHelp);
    assert.equal(help("/compact"), "Toggle context compaction");

    enterText(task, "/review");
    assert.equal(menu.querySelectorAll(".composer-menu-item").length, 1);
    assert.equal(key(task, "Tab").defaultPrevented, true);
    assert.equal(task.value, tr("reviewPrompt"));
    assert.equal(menu.hidden, true);

    enterText(task, "/diff\n" + draft, "/diff".length);
    command("/diff").click();
    assert.equal(task.value, draft);
    assert.equal(byId("side-panel").hidden, false);
    assert.equal(byId("side-tab-diff").getAttribute("aria-selected"), "true");

    for (const enabled of [true, false]) {
      enterText(task, "/compact\n" + draft, "/compact".length);
      assert.equal(key(task, "Enter").defaultPrevented, true);
      assert.equal(task.value, draft);
      assert.equal(byId("compaction").checked, enabled);
      assert.equal(byId("run-options-count").hidden, !enabled);
      assert.equal(menu.hidden, true);
    }
  });

  await t.test("event stream cards show collapsed previews and settle actions on matching observations", async () => {
    let stream;
    const events = new ReadableStream({ start: controller => { stream = controller; } });
    const { byId, requests, afterEvents, i18n: { t: tr } } = await open({ respond: jobReplies(job, events) });
    historyButtons(byId)[0].click();
    assert.ok(requests.some(({ route, method }) => route === jobRoute + "/events" && method === "GET"));
    const send = (event_type, step, payload) => stream.enqueue(eventFrame("solve", { event_type, step, payload }));
    const cases = [
      ["action", { tool: "run_command", call_id: "shell", args: { command: "  printf  fixture  " } }, "shell", "printf fixture"],
      ["action", { tool: "view_file", call_id: "read", args: { path: "src/demo.txt" } }, "read", "src/demo.txt"],
      ["action", { tool: "search_code", call_id: "search", args: { query: "fixture.*term", path: "src" } }, "search", "fixture.*term"],
      ["llm_response", { content: "First line of analysis\r\nSecond line stays in the body." }, "think", "First line of analysis"],
    ];
    for (const [index, [type, payload]] of cases.entries()) send(type, index + 1, payload);
    await afterEvents();

    const log = byId("events");
    const cards = log.querySelectorAll(".event");
    assert.equal(cards.length, cases.length);
    assert.equal(log.querySelector(".empty"), null);
    for (const [index, [type, , category, preview]] of cases.entries()) {
      const card = cards[index];
      const pending = type === "action";
      assert.equal(card.open, false);
      assert.equal(card.dataset.toolCategory, category);
      assert.equal(card.dataset.pending, String(pending));
      assert.equal(card.querySelector("summary").querySelector(".event-preview").textContent, preview);
      assert.equal(card.querySelector("summary").querySelector(".badge").textContent, tr(pending ? "toolPending" : "eventRecorded"));
    }

    send("observation", 1, { tool: "run_command", call_id: "shell", status: "ok", content: "fixture output", exit_code: 0 });
    send("observation", 2, { tool: "view_file", call_id: "read", status: "error", content: "fixture unavailable" });
    await afterEvents();
    assert.deepEqual(log.querySelectorAll(".event"), cards);
    for (const [index, state, tone, output] of [
      [0, "resultOk", "good", "fixture output"],
      [1, "resultError", "bad", "fixture unavailable"],
    ]) {
      const card = cards[index];
      assert.equal(card.open, false);
      assert.equal(card.dataset.pending, "false");
      assert.equal(card.dataset.toolCategory, cases[index][2]);
      assert.equal(card.querySelector(".event-preview").textContent, cases[index][3]);
      const badge = card.querySelector("summary").querySelector(".badge");
      assert.equal(badge.textContent, tr(state));
      assert.equal(badge.dataset.tone, tone);
      assert.ok(card.querySelector(".event-body").textContent.includes(output));
    }
    assert.equal(cards[2].dataset.pending, "true");
    send("observation", 3, { tool: "search_code", call_id: "search", status: "ok" });
    stream.enqueue(eventFrame("done", job));
    stream.close();
    await afterEvents();
    assert.equal(cards[2].dataset.pending, "false");
  });

  await t.test("completed results copy their summary, seed a follow-up and open their Diff", async t => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const { byId, click, document, calls, afterEvents, i18n: { t: tr } } = await open({
      respond: jobReplies(changedJob),
    });
    assert.equal(byId("thread-summary").hidden, true);
    historyButtons(byId)[0].click();
    await afterEvents();
    assert.equal(byId("thread-summary").hidden, false);
    assert.match(byId("summary-text").textContent, /Fixture result/);

    click("copy-summary");
    await afterEvents();
    assert.deepEqual(calls.filter(([name]) => name === "copy-text"), [["copy-text", changedJob.summary]]);
    assert.equal(byId("copy-summary").textContent, tr("summaryCopied"));
    t.mock.timers.runAll();
    assert.equal(byId("copy-summary").textContent, tr("copySummary"));

    click("followup-job");
    assert.equal(byId("task").value, tr("followupPrompt", { task: changedJob.task }));
    assert.equal(document.activeElement, byId("task"));

    const diff = byId("open-summary-diff");
    assert.equal(diff.hidden, false);
    assert.equal(diff.textContent, tr("openSummaryDiff", { added: 3, removed: 4 }));
    assert.equal(byId("side-panel").hidden, true);
    click("open-summary-diff");
    assert.equal(byId("side-panel").hidden, false);
    assert.equal(byId("side-tab-diff").getAttribute("aria-selected"), "true");
    assert.deepEqual(byId("diff").children.map(node => node.textContent), diffLines);
  });

  await t.test("approval dialog copies the command and Escape submits one denial", async t => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const approval = { id: "cd".repeat(16), source: "solve", command: "printf fixture" };
    const approvalRoute = "/api/studio/approvals/" + approval.id + "/decision";
    const decision = Promise.withResolvers();
    const { byId, click, document, calls, requests, tick, afterEvents, i18n: { t: tr } } = await open({
      respond: ({ route }) => {
        if (route === "/api/studio/approvals") return json({ approvals: [approval] });
        return route === approvalRoute ? decision.promise : null;
      },
    });
    assert.equal(byId("approval").hidden, true);
    tick();
    await afterEvents();
    assert.equal(byId("approval").hidden, false);
    assert.equal(byId("approval-command").textContent, approval.command);
    assert.equal(document.activeElement, byId("approval-deny"));

    click("approval-copy");
    await afterEvents();
    assert.deepEqual(calls.filter(([name]) => name === "copy-text"), [["copy-text", approval.command]]);
    assert.equal(byId("approval-copy").textContent, tr("approvalCopied"));
    t.mock.timers.runAll();
    assert.equal(byId("approval-copy").textContent, tr("approvalCopy"));

    key(document, "Escape");
    key(document, "Escape");
    const decisions = requests.filter(({ route }) => route === approvalRoute);
    assert.deepEqual(decisions, [{
      route: approvalRoute, method: "POST", token: alpha.token, body: JSON.stringify({ decision: "deny" }),
    }]);
    assert.equal(byId("approval-deny").disabled, true);
    decision.resolve(json({}));
    await afterEvents();
    assert.equal(byId("approval").hidden, true);
  });

  await t.test("Diff counts changes by file, filters and restores hunks, and opens the selected file", async () => {
    const firstPath = "src/format helper.txt";
    const secondPath = "test/result.txt";
    const content = "context\nafter\nextra";
    const replyJob = jobReplies(changedJob);
    const { byId, click, requests, afterEvents, i18n: { t: tr } } = await open({
      respond: request => {
        const { route } = request;
        if (route === "/api/studio/files/list?path=") return json({ path: "", entries: [] });
        if (route === "/api/studio/files/read?path=src%2Fformat+helper.txt") return json({ path: firstPath, content });
        return replyJob(request);
      },
    });
    const files = byId("diff-files");
    assert.equal(files.hidden, true);
    historyButtons(byId)[0].click();
    click("toggle-diff");
    await afterEvents();
    assert.equal(files.hidden, false);
    assert.equal(files.querySelector(".diff-files-summary").textContent, tr("diffFilesSummary", { count: 2 }));
    const selectors = () => files.querySelectorAll(".diff-file");
    assert.deepEqual(selectors().map(button => [
      button.dataset.file, ...button.querySelectorAll(".diff-count").map(node => node.textContent),
    ]), [[firstPath, "+3", "−2"], [secondPath, "+0", "−2"]]);
    assert.equal(byId("diff-add").textContent, "+3");
    assert.equal(byId("diff-remove").textContent, "−4");
    const visibleLines = () => byId("diff").children.map(node => node.textContent);
    const secondHeader = diffLines.findIndex(line => line.startsWith("diff --git a/" + secondPath));
    assert.deepEqual(visibleLines(), diffLines);
    assert.equal(byId("diff-show-all").getAttribute("aria-pressed"), "true");

    selectors()[1].click();
    assert.equal(selectors()[0].getAttribute("aria-pressed"), "false");
    assert.equal(selectors()[1].getAttribute("aria-pressed"), "true");
    assert.equal(byId("diff-show-all").getAttribute("aria-pressed"), "false");
    assert.deepEqual(visibleLines(), diffLines.slice(secondHeader));
    click("diff-show-all");
    assert.deepEqual(visibleLines(), diffLines);
    assert.equal(byId("diff-show-all").getAttribute("aria-pressed"), "true");
    assert.ok(selectors().every(button => button.getAttribute("aria-pressed") === "false"));

    selectors()[0].click();
    assert.deepEqual(visibleLines(), diffLines.slice(0, secondHeader));
    const openFile = files.querySelectorAll(".diff-file-open")[0];
    assert.equal(openFile.textContent, tr("diffOpenInFiles"));
    openFile.click();
    await afterEvents();
    assert.equal(byId("side-panel").hidden, false);
    assert.equal(byId("side-tab-files").getAttribute("aria-selected"), "true");
    assert.equal(byId("side-files").hidden, false);
    assert.equal(byId("side-diff").hidden, true);
    assert.deepEqual(requests.filter(({ route }) => route.startsWith("/api/studio/files/"))
      .map(({ route, method }) => [route, method]), [
      ["/api/studio/files/list?path=", "GET"],
      ["/api/studio/files/read?path=src%2Fformat+helper.txt", "GET"],
    ]);
    assert.equal(byId("file-current").textContent, firstPath);
    assert.equal(byId("file-code").hidden, false);
    assert.equal(byId("file-code").querySelector(".code-text").textContent, content + "\n");
  });

  await t.test("conversation filters compose with keyword search and format CNY once in both languages", async () => {
    const jobs = [
      { ...job, job_id: "01".repeat(16), task: "Review running task", status: "running" },
      { ...job, job_id: "02".repeat(16), task: "Stop fixture run", status: "cancelling" },
      job,
      { ...job, job_id: "03".repeat(16), task: "Review failed fixture", status: "error" },
      { ...job, job_id: "04".repeat(16), task: "Fixture budget reached", status: "budget_exceeded" },
    ];
    let populated = false;
    const { byId, click, document, tick, afterEvents, i18n: { t: tr } } = await open({
      respond: ({ route }) => route === "/api/studio/solve/jobs"
        ? json({ jobs: populated ? jobs : [] }) : null,
    });
    populated = true;
    tick();
    await afterEvents();
    const group = byId("thread-filters");
    assert.equal(group.getAttribute("role"), "group");
    assert.equal(group.getAttribute("aria-label"), tr("threadFilters"));
    const filters = document.querySelectorAll("[data-thread-filter]");
    assert.deepEqual(filters.map(button => button.dataset.threadFilter), ["all", "running", "done", "failed"]);
    const visible = () => historyButtons(byId).map(button => button.dataset.job);
    assert.deepEqual(visible(), jobs.map(item => item.job_id));
    for (const [filter, expected] of [
      ["running", [0, 1]], ["done", [2]], ["failed", [3, 4]], ["all", [0, 1, 2, 3, 4]],
    ]) {
      click("thread-filter-" + filter);
      assert.deepEqual(visible(), expected.map(index => jobs[index].job_id));
      assert.deepEqual(filters.filter(button => button.getAttribute("aria-pressed") === "true")
        .map(button => button.dataset.threadFilter), [filter]);
    }

    const search = byId("thread-search");
    enterText(search, "  rEvIeW  ");
    assert.deepEqual(visible(), [jobs[0].job_id, job.job_id, jobs[3].job_id]);
    click("thread-filter-failed");
    assert.deepEqual(visible(), [jobs[3].job_id]);
    enterText(search, "missing fixture");
    assert.deepEqual(visible(), []);
    assert.equal(byId("recent-jobs").textContent, tr("noMatchingThreads"));
    enterText(search, "review");
    click("thread-filter-done");
    assert.deepEqual(visible(), [job.job_id]);
    for (const language of ["zh-CN", "en"]) {
      if (language === "en") click("lang-en");
      const meta = historyButtons(byId)[0].querySelector(".thread-meta").textContent;
      const cost = new Intl.NumberFormat(language, {
        style: "currency", currency: "CNY", currencyDisplay: "narrowSymbol",
        minimumFractionDigits: 4, maximumFractionDigits: 4,
      }).format(job.cost_cny);
      assert.equal(meta, tr("threadMeta", { steps: job.steps, cost }));
      assert.equal(meta.match(/[¥￥]/g)?.length, 1);
    }
  });

  await t.test("Cmd+K filters and runs commands, and the palette hides the native Browser until dismissal", async () => {
    const { byId, click, document, calls, i18n: { t: tr } } = await open();
    const bounds = { x: 620, y: 170, width: 480, height: 520 };
    byId("browser-viewport").getBoundingClientRect = () => bounds;
    const browserCalls = () => calls.filter(([name]) => name === "browser").map(([, command]) => ({ ...command }));
    const browserCommand = (action, fields = {}) => ({ workspaceId: alpha.id, action, ...fields });
    click("toggle-browser");
    assert.equal(byId("side-browser").hidden, false);
    assert.deepEqual(browserCalls().at(-1), browserCommand("bounds", bounds));
    const baseline = browserCalls().length;

    const palette = byId("command-palette");
    const input = byId("command-palette-input");
    const commands = () => byId("command-palette-list").querySelectorAll(".palette-label").map(node => node.textContent);
    assert.equal(byId("command-palette-hint").textContent, "⌘K");
    assert.equal(key(document, "k", { metaKey: true }).defaultPrevented, true);
    assert.equal(palette.hidden, false);
    assert.equal(document.activeElement, input);
    assert.ok(commands().includes(tr("cmdOpenDiff")));
    assert.deepEqual(browserCalls().slice(baseline), [browserCommand("hide")]);
    assert.equal(byId("side-browser").hidden, false);

    enterText(input, "missing command");
    assert.deepEqual(commands(), []);
    assert.equal(byId("command-palette-empty").hidden, false);
    assert.equal(key(input, "Escape").defaultPrevented, true);
    assert.equal(palette.hidden, true);
    assert.deepEqual(commands(), []);
    assert.deepEqual(browserCalls().slice(baseline), [browserCommand("hide"), browserCommand("bounds", bounds)]);

    key(document, "k", { metaKey: true });
    assert.equal(palette.hidden, false);
    assert.equal(input.value, "");
    enterText(input, "  sEtTiNgS  ");
    assert.deepEqual(commands(), [tr("cmdSettings")]);
    assert.equal(byId("command-palette-empty").hidden, true);
    assert.equal(key(input, "Enter").defaultPrevented, true);
    assert.equal(palette.hidden, true);
    assert.equal(byId("tab-settings").getAttribute("aria-selected"), "true");
    assert.equal(document.activeElement, byId("tab-settings"));
  });
});

function readDiagnosticsZip(bytes) {
  const files = new Map();
  const end = bytes.length - 22;
  assert.equal(bytes.readUInt32LE(end), 0x06054b50);
  const count = bytes.readUInt16LE(end + 10);
  let central = bytes.readUInt32LE(end + 16);
  assert.equal(central + bytes.readUInt32LE(end + 12), end);
  for (let index = 0; index < count; index++) {
    assert.equal(bytes.readUInt32LE(central), 0x02014b50);
    const nameLength = bytes.readUInt16LE(central + 28);
    const name = bytes.subarray(central + 46, central + 46 + nameLength).toString();
    const local = bytes.readUInt32LE(central + 42);
    assert.equal(bytes.readUInt32LE(local), 0x04034b50);
    assert.equal(bytes.subarray(local + 30, local + 30 + nameLength).toString(), name);
    const method = bytes.readUInt16LE(local + 8);
    const dataOffset = local + 30 + nameLength + bytes.readUInt16LE(local + 28);
    const compressed = bytes.subarray(dataOffset, dataOffset + bytes.readUInt32LE(central + 20));
    assert.ok([0, 8].includes(method));
    const data = method === 8 ? inflateRawSync(compressed) : compressed;
    assert.equal(data.length, bytes.readUInt32LE(central + 24));
    assert.equal(crc32(data), bytes.readUInt32LE(central + 16));
    files.set(name, data.toString());
    central += 46 + nameLength + bytes.readUInt16LE(central + 30) + bytes.readUInt16LE(central + 32);
  }
  assert.equal(central, end);
  return files;
}

function fixtureRelease(version, policy = {}) {
  const sha512 = createHash("sha512").update("synthetic update fixture").digest("base64");
  return { isUpdateAvailable: true, updateInfo: { version, files: [{ url: "fixture-update.zip", sha512 }], ...policy } };
}

function updateFixture({ channel = "stable", bucket = 4, fromVersion = "1.3.0", initial = fixtureRelease("1.4.0"),
  prepareInstall = async () => ({ recover: async () => {} }) } = {}) {
  const { createUpdater } = requireMain("./updater.js");
  const calls = [];
  let release = initial;
  let checkError;
  let downloadError;
  let verifyError;
  let installError;
  const controller = createUpdater({
    adapter: {
      async check(selected) { calls.push(["check", selected]); if (checkError) throw checkError; return release; },
      async download(info) { calls.push(["download", info.version]); if (downloadError) throw downloadError; return "fixture-file"; },
      async verify() { calls.push(["verify"]); if (verifyError) throw verifyError; },
      install(onError) { calls.push(["install"]); if (installError) onError(installError); },
    },
    appVersion: fromVersion, preferences: { updateChannel: channel, rolloutBucket: bucket },
    persistChannel: async value => calls.push(["channel", value]), publish() {},
    prepareInstall: async versions => { calls.push(["prepare", versions]); return prepareInstall(versions); },
  });
  return { controller, calls, release: value => { release = value; }, checkError: value => { checkError = value; },
    downloadError: value => { downloadError = value; }, verifyError: value => { verifyError = value; },
    installError: value => { installError = value; } };
}

test("updater isolates stable and beta and evaluates every rollout threshold and pause", async () => {
  const { unsupportedReason, updatePreferences } = requireMain("./updater.js");
  assert.equal(unsupportedReason({ isPackaged: false, platform: "linux" }), "unsigned_dev");
  assert.equal(unsupportedReason({ isPackaged: true, platform: "linux" }), "linux_deb_manual");
  assert.equal(unsupportedReason({ isPackaged: true, platform: "linux", appImage: "fixture.AppImage" }), null);
  const settings = updatePreferences({});
  assert.equal(settings.updateChannel, "stable");
  assert.ok(Number.isInteger(settings.rolloutBucket) && settings.rolloutBucket >= 0 && settings.rolloutBucket < 100);
  assert.deepEqual(updatePreferences(settings), settings);
  const beta = fixtureRelease("1.4.0-beta.1");
  const fixture = updateFixture({ initial: beta });
  assert.equal((await fixture.controller.check()).status, "up_to_date");
  assert.deepEqual(fixture.calls, [["check", "stable"]]);
  await fixture.controller.setChannel("beta");
  assert.equal((await fixture.controller.check()).updateVersion, "1.4.0-beta.1");
  assert.deepEqual(fixture.calls.slice(1), [["channel", "beta"], ["check", "beta"], ["download", "1.4.0-beta.1"]]);
  fixture.release(fixtureRelease("1.4.0-alpha.2"));
  assert.equal((await fixture.controller.check()).status, "up_to_date");
  fixture.release(fixtureRelease("1.4.0"));
  assert.equal((await fixture.controller.check()).status, "downloaded");
  fixture.release(fixtureRelease("1.2.0"));
  assert.equal((await fixture.controller.check()).status, "up_to_date");
  for (const [bucket, percent, eligible] of [[4, 5, true], [5, 5, false], [24, 25, true], [25, 25, false], [99, 100, true]]) {
    const initial = fixtureRelease("1.4.0", { releaseNotes: `rolloutPercent: ${percent}` });
    const rollout = updateFixture({ bucket, initial });
    const state = await rollout.controller.check();
    assert.equal(state.rolloutPercent, percent);
    assert.equal(state.status, eligible ? "downloaded" : "blocked");
    assert.equal(rollout.calls.some(([action]) => action === "download"), eligible);
  }
  for (const policy of [{ rolloutPercent: 0 }, { rolloutPercent: 100, rolloutPaused: true },
    { releaseNotes: 'rolloutPercent: 25\n"rolloutPaused": true' }]) {
    const paused = updateFixture({ bucket: 0, initial: fixtureRelease("1.4.0", policy) });
    assert.equal((await paused.controller.check()).blockedReason, "rollout_paused");
    assert.equal(paused.calls.length, 1);
  }
  const cached = updateFixture();
  await cached.controller.check();
  cached.release(fixtureRelease("1.4.0", { rolloutPaused: true }));
  assert.equal((await cached.controller.install()).blockedReason, "rollout_paused");
  assert.ok(!cached.calls.some(([action]) => ["prepare", "install"].includes(action)));
});

test("updater retries network errors, refuses integrity failures and protects upgrade and rollback state", async () => {
  const fixture = updateFixture();
  fixture.checkError(new Error("net::ERR_INTERNET_DISCONNECTED"));
  assert.equal((await fixture.controller.check()).errorCode, "network_error");
  fixture.checkError(null);
  fixture.downloadError(new Error("ECONNRESET"));
  assert.equal((await fixture.controller.check()).errorCode, "network_error");
  fixture.downloadError(null);
  assert.equal((await fixture.controller.check()).status, "downloaded");
  const installed = await fixture.controller.install();
  assert.equal(installed.status, "installing");
  assert.equal(installed.rollbackAvailable, true);
  assert.equal(installed.previousVersion, "1.3.0");
  assert.equal(installed.migrationNotice, "upgrade_backup_preserved");
  assert.deepEqual(fixture.calls.slice(-5), [["check", "stable"], ["verify"],
    ["prepare", { from: "1.3.0", to: "1.4.0" }], ["verify"], ["install"]]);

  const next = updateFixture({ fromVersion: "1.4.0" });
  next.controller.setRecovery({ previousVersion: "1.3.0", rollbackAvailable: true,
    migrationNotice: "migration_reconciliation_required" });
  next.release(fixtureRelease("1.3.0"));
  assert.equal((await next.controller.check()).status, "up_to_date");
  next.release(fixtureRelease("1.4.1"));
  assert.equal((await next.controller.check()).status, "downloaded");
  assert.equal(next.controller.getState().migrationNotice, "migration_reconciliation_required");
  const blocked = updateFixture({ prepareInstall: async () => ({ blockedReason: "active_jobs" }) });
  await blocked.controller.check();
  assert.equal((await blocked.controller.install()).blockedReason, "active_jobs");
  assert.ok(!blocked.calls.some(([action]) => action === "install"));
  const counterfeit = updateFixture();
  counterfeit.downloadError(new Error("ERR_UPDATER_INVALID_SIGNATURE"));
  assert.equal((await counterfeit.controller.check()).errorCode, "signature_invalid");
  counterfeit.downloadError(null);
  assert.equal((await counterfeit.controller.check()).errorCode, "signature_invalid");
  assert.equal(counterfeit.calls.filter(([action]) => action === "download").length, 1);
  counterfeit.release(fixtureRelease("1.4.1"));
  assert.equal((await counterfeit.controller.check()).status, "downloaded");
  counterfeit.verifyError(new Error("checksum_mismatch"));
  assert.equal((await counterfeit.controller.install()).errorCode, "checksum_mismatch");
  assert.ok(!counterfeit.calls.some(([action]) => ["prepare", "install"].includes(action)));
});

test("Electron update adapter rejects altered bytes and waits for native signature verification", async () => {
  const { createElectronAdapter } = requireMain("./updater.js");
  const directory = await mkdtemp(path.join(tmpdir(), "harness-update-fixture-"));
  const file = path.join(directory, "fixture-update.zip");
  const info = fixtureRelease("1.4.0").updateInfo;
  try {
    const electron = new EventEmitter();
    const native = new EventEmitter();
    // Synthetic fixture artifact and signer responses. No real installers or signing identities are used.
    Object.assign(electron, { checkForUpdates: async () => ({ isUpdateAvailable: true, updateInfo: info }),
      downloadUpdate: async () => { electron.emit("update-downloaded", { downloadedFile: file }); return []; },
      configOnDisk: { value: Promise.resolve({ publisherName: ["Synthetic Publisher"] }) },
      verifySignature: async () => null,
    });
    native.checkForUpdates = () => native.emit("error", new Error("Application code signature invalid"));
    const mac = createElectronAdapter(electron, { nativeUpdater: native, platform: "darwin" });
    await mac.check("stable");
    assert.equal(electron.allowPrerelease, false);
    assert.equal(electron.autoDownload, false);
    assert.equal(electron.autoInstallOnAppQuit, false);
    await mac.check("beta");
    assert.equal(electron.allowPrerelease, true);
    assert.equal(electron.allowDowngrade, false);
    await writeFile(file, "synthetic tampered fixture");
    await assert.rejects(mac.download(info), /checksum_mismatch/);
    await writeFile(file, "synthetic update fixture");
    await assert.rejects(mac.download(info), /signature invalid/);
    native.checkForUpdates = () => native.emit("update-downloaded");
    assert.equal(await mac.download(info), file);
    electron.verifySignature = async () => "Synthetic untrusted publisher";
    const win = createElectronAdapter(electron, { platform: "win32" });
    await assert.rejects(win.download(info), /signature_invalid/);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("diagnostic ZIP exposes only enumerated offline data and strips every synthetic marker", async () => {
  const { diagnosticRedactor, makePreview, writeDiagnostics } = requireMain("./diagnostics.js");
  // Synthetic fixtures. Addresses come from the IPv4 and IPv6 documentation ranges.
  const markers = ["synthetic-history-token", "b7".repeat(32), "synthetic-memory-credential", "/fixture/user-data",
    "/fixture/workspace", "sk-synthetic-unknown", "ghp_synthetic_unknown", "gho_synthetic_unknown", "AIzaSyntheticTest",
    "xoxb-synthetic-unknown", "synthetic-bearer-value", "synthetic-header-value", "synthetic-assignment-value",
    "fixture-person@example.invalid", "192.0.2.55", "2001:db8::1", "synthetic-query-value", "synthetic-user",
    "synthetic-password", "C:\\Fixture\\synthetic-private", "\\\\synthetic-share\\dir", "synthetic task diff source trace"];
  const message = [...markers.slice(0, 10), `Bearer ${markers[10]}`, `X-Harness-Token: ${markers[11]}`,
    `password='${markers[12]}'`, markers[13], `${markers[14]}.`, `[${markers[15]}]`,
    `https://${markers[17]}:${markers[18]}@example.invalid/models?query=${markers[16]}`, ...markers.slice(19, 21),
    "127.0.0.1", "http://127.0.0.1:8000/v1?x=synthetic-loopback-query"].join("\n");
  const redact = diagnosticRedactor(markers.slice(0, 5));
  const clean = redact(message);
  assert.ok(markers.slice(0, 21).every(marker => !clean.includes(marker)));
  assert.ok(!clean.includes("synthetic-loopback-query"));
  assert.match(clean, /127\.0\.0\.1\nhttp:\/\/127\.0\.0\.1:8000/);
  assert.ok(!redact(encodeURIComponent(markers[3])).includes(encodeURIComponent(markers[3])));
  const allMarkers = [...markers, message];
  const timing = { stage: "backend_recovery", duration_ms: 42, status_code: 200, ok: true,
    timestamp: "2026-12-13T01:00:00.000Z", leaked: message };
  const workspace = { status: "running", token: markers[1], workspaceDir: markers[4],
    diagnostics: { schema_version: 1, app_backend_version: "1.3.0", platform: "linux", python_version: "3.12.0",
      source: message, diff: message, history: { degraded: true, degraded_reason: message },
      recent_errors: [{ component: "http", error_code: "request_failed", summary: message },
        { component: "http", error_code: "request_failed", summary: "Studio request failed" }] } };
  const preview = makePreview({ appVersion: "1.3.0", platform: "linux",
    update: { status: "error", channel: "stable", errorCode: "network_error", updateVersion: message, raw: message },
    workspaces: [workspace, { ...workspace, status: "crashed", lastExitCode: 1, lastExitSignal: "SIGKILL",
      lastErrorCode: message }, { ...workspace, status: "recovering", lastExitSignal: message }],
    stageTimings: [timing, { ...timing, stage: message }], secrets: markers.slice(0, 5),
  });
  const directory = await mkdtemp(path.join(tmpdir(), "harness-diagnostic-fixture-"));
  try {
    const output = path.join(directory, preview.suggestedFileName);
    const size = await writeDiagnostics(output, preview.files);
    const bytes = await readFile(output);
    assert.equal(size, bytes.length);
    assert.deepEqual(await readdir(directory), [preview.suggestedFileName]);
    if (!windows) assert.equal((await stat(output)).mode & 0o777, 0o600);
    const files = readDiagnosticsZip(bytes);
    assert.deepEqual([...files.keys()], ["manifest.json", "summary.json", "workspaces.json"]);
    const hits = [...files.values()].flatMap(content => allMarkers.filter(marker => content.includes(marker)));
    assert.equal(hits.length, 0);
    const rows = JSON.parse(files.get("workspaces.json"));
    assert.deepEqual(rows[0].backend.recent_errors.map(error => error.summary), ["[redacted]", "Studio request failed"]);
    assert.deepEqual(rows[1], { status: "crashed", offline: true, lastExitCode: 1, lastExitSignal: "SIGKILL", lastErrorCode: null });
    assert.deepEqual(rows[2], { status: "recovering", offline: true, lastExitCode: null, lastExitSignal: null, lastErrorCode: null });
    assert.equal(JSON.parse(files.get("manifest.json")).offline, true);
    assert.equal(JSON.parse(files.get("summary.json")).stageTimings.length, 1);
    const offline = makePreview({ appVersion: "1.3.0", platform: "linux", update: {}, workspaces: [], stageTimings: [], secrets: [] });
    assert.equal(offline.offline, true);
    assert.deepEqual(JSON.parse(offline.files[2].content), []);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});

test("packaged startup preserves upgrade backups and marks a failed migration or offline rollback for reconciliation", async () => {
  const directory = await mkdtemp(path.join(tmpdir(), "harness-rollback-fixture-"));
  const settingsFile = path.join(directory, "settings.json");
  const marker = path.join(directory, "budget.sqlite.reconciliation-required");
  const backup = "synthetic-upgrade-backup";
  const rawBudget = path.join(directory, "budget.sqlite");
  const backupBudget = path.join(directory, "upgrade-backups", backup, "budget.sqlite");
  const app = Object.assign(new EventEmitter(), {
    isPackaged: true, getVersion: () => "1.4.0", getPath: () => directory, whenReady: () => new Promise(() => {}),
  });
  const source = await read("main.js");
  const load = response => {
    const main = runInNewContext(source + `
      ({ initializeUpdater, checkUpdateStartup, state: () => updateController.getState(),
        backend(value) { workspaces.set("fixture", {}); studioStatus = async () => value; } });`, {
      __dirname: desktopDir, process: { platform: "linux", env: {}, on() {} },
      require: name => name === "electron" ? { app, protocol: { registerSchemesAsPrivileged() {} } } : requireMain(name),
    });
    main.backend(response);
    return main;
  };
  try {
    // Synthetic fixture bytes represent records created before and after the upgrade.
    await mkdir(path.dirname(backupBudget), { recursive: true });
    await writeFile(backupBudget, "synthetic pre-upgrade ledger");
    await writeFile(rawBudget, "synthetic ledger with newer spending records");
    const pendingUpgrade = { from: "1.3.0", to: "1.4.0", backup };
    await writeFile(settingsFile, JSON.stringify({ lastInstalledVersion: "1.3.0", pendingUpgrade }));
    const unhealthy = load({ active_job_count: 0, history: { degraded: true } });
    await unhealthy.initializeUpdater();
    await unhealthy.checkUpdateStartup();
    assert.equal(unhealthy.state().migrationNotice, "migration_reconciliation_required");
    assert.equal(unhealthy.state().rollbackAvailable, true);
    assert.equal(JSON.parse(await readFile(marker, "utf8")).required, true);
    assert.deepEqual(JSON.parse(await readFile(settingsFile, "utf8")).pendingUpgrade, pendingUpgrade);
    await rm(marker);
    const healthy = load({ active_job_count: 0, history: { degraded: false } });
    await healthy.initializeUpdater();
    await healthy.checkUpdateStartup();
    const state = JSON.parse(await readFile(settingsFile, "utf8"));
    assert.equal(state.lastInstalledVersion, "1.4.0");
    assert.equal(state.pendingUpgrade, null);
    assert.equal(state.previousVersion, "1.3.0");
    app.getVersion = () => "1.3.0";
    const rolledBack = load({ active_job_count: 0 });
    await rolledBack.initializeUpdater();
    assert.equal(rolledBack.state().migrationNotice, "rollback_reconciliation_required");
    assert.equal(rolledBack.state().previousVersion, "1.4.0");
    assert.equal(JSON.parse(await readFile(marker, "utf8")).required, true);
    assert.equal(await readFile(backupBudget, "utf8"), "synthetic pre-upgrade ledger");
    assert.equal(await readFile(rawBudget, "utf8"), "synthetic ledger with newer spending records");
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});
