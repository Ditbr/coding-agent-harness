import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { readFile, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import test from "node:test";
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
  assert.equal(manifest.version, "1.2.0");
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
  const executable = windows
    ? path.join(root, ".venv", "Scripts", "coding-harness.exe")
    : path.join(root, ".venv", "bin", "coding-harness");
  const token = randomBytes(32).toString("hex");
  const child = spawn(executable, [
    "desktop", "serve", "--host", "127.0.0.1", "--port", "0",
    "--repo", workspace, "--runs-dir", path.join(workspace, "runs"),
    "--token-env", "HARNESS_DESKTOP_TOKEN", "--print-ready-json",
  ], {
    cwd: workspace, detached: true, windowsHide: true, stdio: ["ignore", "pipe", "ignore"],
    env: { ...process.env, HARNESS_DESKTOP_TOKEN: token },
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
