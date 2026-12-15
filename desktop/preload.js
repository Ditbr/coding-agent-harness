"use strict";

const { contextBridge, ipcRenderer } = require("electron");

if (process.isMainFrame && location.href === "harness-studio://workbench/index.html") {
  contextBridge.exposeInMainWorld("harnessDesktop", {
    getSession: () => ipcRenderer.invoke("harness:get-session"),
    pickDirectory: () => ipcRenderer.invoke("harness:pick-directory"),
    pickFile: () => ipcRenderer.invoke("harness:pick-file"),
    copyText: text => ipcRenderer.invoke("harness:copy-text", text),
    setWorkspace: directory => ipcRenderer.invoke("harness:set-workspace", directory),
    trustWorkspace: workspaceId => ipcRenderer.invoke("harness:trust-workspace", workspaceId),
    selectWorkspace: workspaceId => ipcRenderer.invoke("harness:select-workspace", workspaceId),
    closeWorkspace: workspaceId => ipcRenderer.invoke("harness:close-workspace", workspaceId),
    restartWorkspace: workspaceId => ipcRenderer.invoke("harness:restart-workspace", workspaceId),
    getUpdateState: () => ipcRenderer.invoke("harness:get-update-state"),
    checkForUpdates: () => ipcRenderer.invoke("harness:check-updates"),
    setUpdateChannel: channel => ipcRenderer.invoke("harness:set-update-channel", channel),
    installUpdate: () => ipcRenderer.invoke("harness:install-update"),
    previewDiagnostics: () => ipcRenderer.invoke("harness:preview-diagnostics"),
    exportDiagnostics: () => ipcRenderer.invoke("harness:export-diagnostics"),
    getCredentialsStatus: payload => ipcRenderer.invoke("harness:get-credentials-status", payload),
    saveCredentials: payload => ipcRenderer.invoke("harness:save-credentials", payload),
    clearCredentials: payload => ipcRenderer.invoke("harness:clear-credentials", payload),
    browser: payload => ipcRenderer.invoke("harness:browser", payload),
    onBrowserState: listener => {
      const receive = (_event, state) => listener(state);
      ipcRenderer.on("harness:browser-state", receive);
      return () => ipcRenderer.removeListener("harness:browser-state", receive);
    },
    onSessionChanged: listener => {
      const receive = (_event, state) => listener(state);
      ipcRenderer.on("harness:session-changed", receive);
      return () => ipcRenderer.removeListener("harness:session-changed", receive);
    },
    onUpdateState: listener => {
      const receive = (_event, state) => listener(state);
      ipcRenderer.on("harness:update-state", receive);
      return () => ipcRenderer.removeListener("harness:update-state", receive);
    },
  });
}
