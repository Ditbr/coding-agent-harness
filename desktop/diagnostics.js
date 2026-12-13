"use strict";

const { randomUUID } = require("node:crypto");
const fs = require("node:fs/promises");
const { isIP } = require("node:net");
const path = require("node:path");
const { crc32, deflateRawSync } = require("node:zlib");

const fileNames = ["manifest.json", "summary.json", "workspaces.json"];
const platforms = ["darwin", "win32", "linux", "freebsd", "openbsd", "aix", "sunos"];
const stages = ["http", "solve", "provider_probe", "backend_start", "backend_recovery"];
const updateStatuses = ["unsupported", "idle", "checking", "up_to_date", "blocked", "downloading", "downloaded", "installing", "error"];
const updateBlocks = ["unsigned_dev", "linux_deb_manual", "rollout_paused", "outside_rollout", "release_changed",
  "active_jobs", "workspace_unavailable", "workspace_busy", "draft_confirmation_canceled"];
const updateErrors = ["signature_invalid", "checksum_mismatch", "network_error", "update_failed"];
const migrationNotices = ["signed_repair_required", "upgrade_backup_preserved", "rollback_reconciliation_required",
  "migration_reconciliation_required", "upgrade_start_failed"];
const exitSignals = ["SIGHUP", "SIGINT", "SIGQUIT", "SIGILL", "SIGTRAP", "SIGABRT", "SIGBUS", "SIGFPE",
  "SIGKILL", "SIGSEGV", "SIGPIPE", "SIGALRM", "SIGTERM", "SIGBREAK", "SIGSYS", "SIGXCPU", "SIGXFSZ"];
const summaries = new Map(Object.entries({
  request_failed: "Studio request failed", solve_failed: "Solve failed", provider_error: "Provider connection check failed",
  provider_auth_failed: "Provider authentication failed", provider_quota_exceeded: "Provider quota exceeded",
  provider_rate_limited: "Provider rate limited the request", provider_timeout: "Provider connection timed out",
  missing_git: "Git is unavailable", budget_limit_exceeded: "Budget limit exceeded",
  budget_reconciliation_required: "Budget ledger requires reconciliation",
}));
const enumValue = (value, supported, fallback = null) => supported.includes(value) ? value : fallback;
const integer = value => Number.isSafeInteger(value) && value >= 0 ? value : null;
const statusCode = value => Number.isInteger(value) && value >= 100 && value <= 599 ? value : null;
const diagnosticVersion = /^(\d{1,6}\.\d{1,6}\.\d{1,6}(?:-(?:alpha|beta|rc|dev)(?:\.\d{1,6}){0,3})?)(?:\+[\da-z.-]{1,64})?$/i;
const version = value => typeof value === "string" ? diagnosticVersion.exec(value)?.[1] ?? null : null;
const timestamp = value => typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(value) ? value : null;

function diagnosticRedactor(secrets) {
  const variants = new Set();
  for (const secret of secrets) {
    if (typeof secret !== "string" || !secret) continue;
    variants.add(secret);
    variants.add(JSON.stringify(secret).slice(1, -1));
    try {
      const encoded = encodeURIComponent(secret);
      variants.add(encoded);
      variants.add(encoded.replace(/%20/g, "+"));
      variants.add(encoded.replace(/%[0-9A-F]{2}/g, part => part.toLowerCase()));
    } catch { /* A string with an unpaired surrogate has no URI representation. */ }
  }
  const escaped = [...variants].sort((a, b) => b.length - a.length).map(value => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const known = escaped.length ? new RegExp(escaped.join("|"), "g") : null;
  const redact = "[redacted]";
  return value => (known ? value.replace(known, redact) : value)
    .replace(/\bbearer\s+[^\s,;"']+/gi, redact)
    .replace(/\b[\w-]*(?:key|token|secret|password)["']?\s*[:=]\s*(?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|[^\s,;]+)/gi, redact)
    .replace(/\b(?:sk-|ghp_|gho_|AIza|xox[a-z]*-)[\w-]+\b|[a-f0-9]{32,}/gi, redact)
    .replace(/\b[a-z][a-z\d+.-]*:\/\/[^\s"'<>]+/gi, url => {
      // Keep only a loopback origin. Userinfo, path, query and fragment can all carry private data.
      try {
        const parsed = new URL(url);
        if (["127.0.0.1", "[::1]", "localhost"].includes(parsed.hostname)) {
          return `${parsed.protocol}//${parsed.host}`;
        }
      } catch { /* Treat a malformed URL as private as well. */ }
      return redact;
    })
    .replace(/\?[^\s"'<>]*/g, redact)
    .replace(/\b[\w.!#$%&'*+/=?^`{|}~-]+@[\w.-]+\.[a-z]{2,}\b/gi, redact)
    .replace(/(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)/g, ip => ip === "127.0.0.1" ? ip : redact)
    .replace(/\[?[a-f0-9:.]*:[a-f0-9:.]*:[a-f0-9:.]+\]?/gi, candidate => {
      const ip = candidate.replace(/^\[|\]$/g, "");
      return isIP(ip) === 6 && ip !== "::1" ? redact : candidate;
    })
    .replace(/["'](?:[a-z]:[\\/]|\\\\|\/)[^"'\r\n]+["']|(?<!\w)(?:[a-z]:[\\/]|\\\\)[^\s"'<>]+/gi, redact)
    .replace(/(?<![:/])\/(?!\/)[^\s"'<>]+|(?<!:)\/\/[^\s"'<>]+/g, redact);
}

function timings(items) {
  return Array.isArray(items) ? items.slice(-30).filter(item => item && stages.includes(item.stage)).map(item => ({
    stage: item.stage, duration_ms: integer(item.duration_ms), status_code: statusCode(item.status_code),
    ok: item.ok === true, timestamp: timestamp(item.timestamp),
  })) : [];
}

function backendDiagnostics(value) {
  if (value?.schema_version !== 1) return null;
  return {
    schema_version: 1, app_backend_version: version(value.app_backend_version), platform: enumValue(value.platform, platforms),
    python_version: version(value.python_version), restricted: value.restricted === true, uptime_ms: integer(value.uptime_ms),
    git_status: enumValue(value.git_status, ["ready", "restricted", "missing_git", "not_a_repo", "permission_denied"]),
    llm_configured: value.llm_configured === true, active_job_count: integer(value.active_job_count),
    history: {
      schema_version: integer(value.history?.schema_version), persisted_count: integer(value.history?.persisted_count),
      degraded: value.history?.degraded === true,
      degraded_reason: enumValue(value.history?.degraded_reason, ["storage_unavailable"]),
    },
    budget: {
      daily_limit_configured: value.budget?.daily_limit_configured === true,
      monthly_limit_configured: value.budget?.monthly_limit_configured === true,
      reconciliation_required: value.budget?.reconciliation_required === true,
      unreconciled_count: integer(value.budget?.unreconciled_count),
    },
    stage_timings: timings(value.stage_timings),
    recent_errors: Array.isArray(value.recent_errors) ? value.recent_errors.slice(-20)
      .filter(item => item && summaries.has(item.error_code) && stages.includes(item.component)).map(item => ({
        timestamp: timestamp(item.timestamp), error_code: item.error_code, status_code: statusCode(item.status_code),
        component: item.component, summary: item.summary === summaries.get(item.error_code) ? item.summary : "[redacted]",
      })) : [],
  };
}

function redactValues(value, redact) {
  if (typeof value === "string") return redact(value);
  if (Array.isArray(value)) return value.map(item => redactValues(item, redact));
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, redactValues(item, redact)]));
  }
  return value;
}

function makePreview({ appVersion, platform, update, workspaces, stageTimings, secrets, now = new Date() }) {
  const redact = diagnosticRedactor(secrets);
  const generatedAt = now.toISOString();
  const suggestedFileName = `harness-diagnostics-${generatedAt.slice(0, 10)}.zip`;
  const rows = workspaces.map(workspace => {
    const backend = workspace.status === "running" ? backendDiagnostics(workspace.diagnostics) : null;
    return {
      status: enumValue(workspace.status, ["running", "recovering", "crashed"], "crashed"),
      offline: backend === null,
      lastExitCode: Number.isSafeInteger(workspace.lastExitCode) ? workspace.lastExitCode : null,
      lastExitSignal: enumValue(workspace.lastExitSignal, exitSignals),
      lastErrorCode: enumValue(workspace.lastErrorCode, ["backend_exited", "backend_restart_failed"]),
      ...(backend ? { backend } : {}),
    };
  });
  const offline = rows.length === 0 || rows.some(row => row.offline);
  const values = [
    { schema_version: 1, generatedAt, offline, files: fileNames },
    { appVersion: version(appVersion), platform: enumValue(platform, platforms), stageTimings: timings(stageTimings), update: {
      status: enumValue(update.status, updateStatuses), channel: enumValue(update.channel, ["stable", "beta"]),
      blockedReason: enumValue(update.blockedReason, updateBlocks), errorCode: enumValue(update.errorCode, updateErrors),
      updateVersion: version(update.updateVersion), previousVersion: version(update.previousVersion),
      rollbackAvailable: update.rollbackAvailable === true, migrationNotice: enumValue(update.migrationNotice, migrationNotices),
    } },
    rows,
  ];
  return { generatedAt, offline, suggestedFileName, files: fileNames.map((name, index) => ({
    name, content: JSON.stringify(redactValues(values[index], redact), null, 2) + "\n",
  })) };
}

function diagnosticsZip(files) {
  const local = [];
  const central = [];
  let offset = 0;
  for (const { name, content } of files) {
    if (!fileNames.includes(name)) throw new Error("Invalid diagnostics ZIP entry");
    const filename = Buffer.from(name);
    const data = Buffer.from(content);
    const compressed = deflateRawSync(data);
    const method = compressed.length < data.length ? 8 : 0;
    const body = method ? compressed : data;
    const header = Buffer.alloc(30);
    header.writeUInt32LE(0x04034b50, 0);
    header.writeUInt16LE(20, 4);
    header.writeUInt16LE(method, 8);
    header.writeUInt16LE(33, 12); // DOS date 1980-01-01
    header.writeUInt32LE(crc32(data), 14);
    header.writeUInt32LE(body.length, 18);
    header.writeUInt32LE(data.length, 22);
    header.writeUInt16LE(filename.length, 26);
    local.push(header, filename, body);

    const directory = Buffer.alloc(46);
    directory.writeUInt32LE(0x02014b50, 0);
    directory.writeUInt16LE(0x0314, 4); // ZIP 2.0, Unix permissions
    header.copy(directory, 6, 4);
    directory.writeUInt32LE(0x81800000, 38); // regular file, 0600
    directory.writeUInt32LE(offset, 42);
    central.push(directory, filename);
    offset += header.length + filename.length + body.length;
  }
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(files.length, 8);
  end.writeUInt16LE(files.length, 10);
  end.writeUInt32LE(central.reduce((length, bytes) => length + bytes.length, 0), 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...local, ...central, end]);
}

async function writeDiagnostics(file, files) {
  const output = diagnosticsZip(files);
  const temporary = path.join(path.dirname(file), `.harness-diagnostics-${randomUUID()}.tmp`);
  try {
    const handle = await fs.open(temporary, "wx", 0o600);
    try {
      await handle.writeFile(output);
      await handle.sync();
    } finally {
      await handle.close();
    }
    await fs.rename(temporary, file);
  } finally {
    await fs.unlink(temporary).catch(() => {});
  }
  return output.length;
}

module.exports = { diagnosticRedactor, makePreview, writeDiagnostics };
