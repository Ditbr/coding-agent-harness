"use strict";

const { createHash, randomInt } = require("node:crypto");
const { createReadStream } = require("node:fs");
const semver = require("semver");

function updatePreferences(saved) {
  return {
    updateChannel: saved.updateChannel === "beta" ? "beta" : "stable",
    rolloutBucket: Number.isInteger(saved.rolloutBucket) && saved.rolloutBucket >= 0 && saved.rolloutBucket < 100
      ? saved.rolloutBucket : randomInt(100),
  };
}

function rollout(info, bucket) {
  const notes = typeof info.releaseNotes === "string" ? info.releaseNotes :
    info.releaseNotes?.find?.(entry => entry?.version === info.version)?.note ?? "";
  const percentInNotes = typeof notes === "string"
    ? notes.match(/\brolloutPercent["']?\s*[:=]\s*["']?([^"'\s<,}\]]+)/i)?.[1]?.replace(/%$/, "") : null;
  const pausedInNotes = typeof notes === "string" && /\brolloutPaused["']?\s*[:=]\s*["']?true\b/i.test(notes);
  const rawPercent = info.rolloutPercent ?? percentInNotes ?? info.stagingPercentage ?? 100;
  const percent = typeof rawPercent === "string" && /^\d{1,3}$/.test(rawPercent) ? Number(rawPercent) : rawPercent;
  const rolloutPercent = Number.isInteger(percent) && percent >= 0 && percent <= 100 ? percent : 0;
  const rolloutPaused = pausedInNotes || info.rolloutPaused === true || /^true$/i.test(info.rolloutPaused);
  return { rolloutPercent, rolloutPaused, eligible: !rolloutPaused && rolloutPercent > 0 && bucket < rolloutPercent };
}

function updateError(error) {
  const detail = `${error?.code ?? ""} ${error?.message ?? ""}`;
  if (/signatur|signing|code.?sign|unsigned|err_updater_invalid_publisher/i.test(detail)) return "signature_invalid";
  if (/checksum|sha512|digest.?mismatch|hash.?mismatch|integrity check/i.test(detail)) return "checksum_mismatch";
  if (/net::err_|econn|enet|ehost|enotfound|eai_again|etimedout|socket|network|offline|timed?\s*out/i.test(detail)) {
    return "network_error";
  }
  return "update_failed";
}

function canReceive(version, currentVersion, channel) {
  if (typeof version !== "string" || !semver.valid(version) || !semver.gt(version, currentVersion)) return false;
  const prerelease = semver.prerelease(version);
  return !prerelease || (channel === "beta" && prerelease[0] === "beta");
}

function unsupportedReason({ isPackaged, platform, appImage }) {
  if (!isPackaged) return "unsigned_dev";
  if (platform === "linux" && !appImage) return "linux_deb_manual";
  return null;
}

function updateFailure(code) {
  return Object.assign(new Error(code), { code });
}

function assetIdentity(info) {
  const assets = Array.isArray(info.files) ? info.files : [info];
  if (!assets.length || assets.some(file => !file || !/^[A-Za-z0-9+/]{86}==$/.test(file.sha512))) {
    throw updateFailure("checksum_mismatch");
  }
  return JSON.stringify(assets.map(file => [file.url ?? file.path, file.sha512, file.size ?? null]).sort());
}

async function verifyArtifact(file, info) {
  if (!file) throw updateFailure("checksum_mismatch");
  const hash = createHash("sha512");
  for await (const bytes of createReadStream(file)) hash.update(bytes);
  const digest = hash.digest("base64");
  if (!(info.files ?? [info]).some(asset => asset.sha512 === digest)) throw updateFailure("checksum_mismatch");
}

function createElectronAdapter(updater, { nativeUpdater, platform }) {
  updater.autoDownload = false;
  updater.autoInstallOnAppQuit = false;
  updater.disableWebInstaller = true;
  updater.logger = null;
  // Use the persisted application bucket, including when the feed publishes stagingPercentage.
  updater.isUserWithinRollout = () => true;
  updater.on("error", () => {}); // The operation promises carry failures to the controller.
  return {
    async check(channel) {
      updater.channel = channel === "beta" ? "beta" : "latest";
      updater.allowPrerelease = channel === "beta";
      updater.allowDowngrade = false;
      return updater.checkForUpdates();
    },
    async download(info) {
      let downloadedFile;
      const downloaded = event => { downloadedFile = event.downloadedFile; };
      updater.on("update-downloaded", downloaded);
      try {
        if (platform === "win32") {
          const publisher = (await updater.configOnDisk.value).publisherName;
          if (!(Array.isArray(publisher) ? publisher.length && publisher.every(Boolean) : publisher)) {
            throw updateFailure("signature_invalid");
          }
        }
        const paths = await updater.downloadUpdate();
        const file = downloadedFile ?? paths[0];
        await verifyArtifact(file, info);
        if (platform === "win32" && await updater.verifySignature(file) != null) {
          throw updateFailure("signature_invalid");
        }
        if (platform === "darwin") {
          // electron-updater's event describes the cached zip. Squirrel verifies the app signature separately.
          updater.squirrelDownloadedUpdate = false;
          await new Promise((resolve, reject) => {
            const timer = setTimeout(() => finish(updateFailure("network_error")), 120_000);
            const verified = () => finish();
            function finish(error) {
              clearTimeout(timer);
              nativeUpdater.off("update-downloaded", verified);
              nativeUpdater.off("error", finish);
              if (error) reject(error);
              else resolve();
            }
            nativeUpdater.once("update-downloaded", verified);
            nativeUpdater.once("error", finish);
            try { nativeUpdater.checkForUpdates(); } catch (error) { finish(error); }
          });
        }
        return file;
      } finally {
        updater.off("update-downloaded", downloaded);
      }
    },
    verify: verifyArtifact,
    install(onError) {
      const failed = error => onError(error);
      updater.once("error", failed);
      try {
        updater.quitAndInstall();
      } catch (error) {
        updater.off("error", failed);
        throw error;
      }
    },
  };
}

function createUpdater({ adapter, appVersion, preferences, unsupported, persistChannel, publish, prepareInstall }) {
  let state = { appVersion, channel: preferences.updateChannel, status: unsupported ? "unsupported" : "idle",
    blockedReason: unsupported, errorCode: null, updateVersion: null, previousVersion: null,
    rolloutPercent: null, rolloutPaused: false, rollbackAvailable: false, migrationNotice: null };
  let operation;
  let candidate;
  const rejected = new Map();
  const getState = () => ({ ...state });
  function set(patch) {
    state = { ...state, ...patch };
    publish(getState());
    return getState();
  }
  function exclusive(action) {
    if (operation) return operation;
    operation = Promise.resolve().then(action).finally(() => { operation = null; });
    return operation;
  }
  function failure(error, version) {
    const errorCode = updateError(error);
    const unsafe = errorCode === "signature_invalid" || errorCode === "checksum_mismatch";
    if (unsafe && version) rejected.set(version, errorCode);
    candidate = null;
    return set({ status: "error", errorCode, blockedReason: null,
      ...(unsafe ? { migrationNotice: state.migrationNotice ?? "signed_repair_required" } : {}) });
  }
  function eligibility(result) {
    const info = result?.updateInfo;
    if (!result?.isUpdateAvailable || !canReceive(info?.version, appVersion, state.channel)) return null;
    if (info.tag && semver.valid(info.tag) !== semver.valid(info.version)) throw updateFailure("update_failed");
    return { info, ...rollout(info, preferences.rolloutBucket) };
  }
  function check() {
    return exclusive(async () => {
      if (unsupported || state.status === "installing") return getState();
      set({ status: "checking", errorCode: null, blockedReason: null });
      let version;
      try {
        const release = eligibility(await adapter.check(state.channel));
        if (!release) {
          candidate = null;
          return set({ status: "up_to_date", updateVersion: null, rolloutPercent: null, rolloutPaused: false });
        }
        const { info, eligible, rolloutPercent, rolloutPaused } = release;
        version = info.version;
        set({ updateVersion: version, rolloutPercent, rolloutPaused });
        if (!eligible) {
          candidate = null;
          return set({ status: "blocked", blockedReason: rolloutPaused || !rolloutPercent ? "rollout_paused" : "outside_rollout" });
        }
        if (rejected.has(version)) return failure(updateFailure(rejected.get(version)), version);
        const identity = assetIdentity(info);
        if (candidate?.info.version === version && candidate.identity === identity) {
          await adapter.verify(candidate.file, info);
          return set({ status: "downloaded" });
        }
        set({ status: "downloading" });
        const file = await adapter.download(info);
        candidate = { info, identity, file };
        return set({ status: "downloaded" });
      } catch (error) {
        return failure(error, version);
      }
    });
  }
  function setChannel(channel) {
    if (!["stable", "beta"].includes(channel)) throw new Error("Invalid update channel");
    if (operation) return operation.then(() => setChannel(channel));
    return exclusive(async () => {
      if (state.status === "installing" || state.channel === channel) return getState();
      await persistChannel(channel);
      candidate = null;
      return set({ channel, status: unsupported ? "unsupported" : "idle", blockedReason: unsupported,
        updateVersion: null, errorCode: null, rolloutPercent: null, rolloutPaused: false });
    });
  }
  function install() {
    if (operation) return operation.then(install);
    return exclusive(async () => {
      if (!candidate || state.status === "installing") return getState();
      const { info, identity, file } = candidate;
      let preparation;
      try {
        // Refresh release metadata so a pause applies even to a previously downloaded artifact.
        const release = eligibility(await adapter.check(state.channel));
        if (!release || release.info.version !== info.version || assetIdentity(release.info) !== identity) {
          candidate = null;
          return set({ status: "blocked", blockedReason: "release_changed" });
        }
        if (!release.eligible) {
          candidate = null;
          return set({ status: "blocked", blockedReason: release.rolloutPaused || !release.rolloutPercent
            ? "rollout_paused" : "outside_rollout", rolloutPercent: release.rolloutPercent, rolloutPaused: release.rolloutPaused });
        }
        await adapter.verify(file, info);
        preparation = await prepareInstall({ from: appVersion, to: info.version });
        if (preparation.blockedReason) return set({ status: "blocked", blockedReason: preparation.blockedReason });
        await adapter.verify(file, info);
        set({ status: "installing", blockedReason: null, previousVersion: appVersion,
          migrationNotice: "upgrade_backup_preserved", rollbackAvailable: true });
        adapter.install(error => {
          failure(error, info.version);
          void preparation.recover().catch(() => {});
        });
        return getState();
      } catch (error) {
        if (preparation?.recover) await preparation.recover().catch(() => {});
        return failure(error, info.version);
      }
    });
  }
  const rejectRelease = version => rejected.set(version, "update_failed");
  return { getState, check, setChannel, install, setRecovery: set, rejectRelease };
}

module.exports = { createElectronAdapter, createUpdater, unsupportedReason, updatePreferences };
