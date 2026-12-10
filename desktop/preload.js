"use strict";

const { contextBridge, ipcRenderer } = require("electron");

if (process.isMainFrame && location.href === "harness-studio://workbench/index.html") {
  contextBridge.exposeInMainWorld("harnessDesktop", {
    getSession: () => ipcRenderer.invoke("harness:get-session"),
    pickDirectory: () => ipcRenderer.invoke("harness:pick-directory"),
    pickFile: () => ipcRenderer.invoke("harness:pick-file"),
    copyText: text => ipcRenderer.invoke("harness:copy-text", text),
    setWorkspace: directory => ipcRenderer.invoke("harness:set-workspace", directory),
    selectWorkspace: workspaceId => ipcRenderer.invoke("harness:select-workspace", workspaceId),
    closeWorkspace: workspaceId => ipcRenderer.invoke("harness:close-workspace", workspaceId),
    browser: payload => ipcRenderer.invoke("harness:browser", payload),
    onBrowserState: listener => {
      const receive = (_event, state) => listener(state);
      ipcRenderer.on("harness:browser-state", receive);
      return () => ipcRenderer.removeListener("harness:browser-state", receive);
    },
  });
}
