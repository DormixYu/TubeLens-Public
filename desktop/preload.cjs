const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("tubelens", {
  isDesktop: true,
  platform: process.platform,
  readClipboard: () => ipcRenderer.invoke("clipboard:read"),
  openExternal: (url) => ipcRenderer.invoke("shell:open-external", url),
  pickCookiesFileText: () => ipcRenderer.invoke("dialog:pick-cookies"),
  relaunch: () => ipcRenderer.invoke("app:relaunch"),
  onOpenImport: (cb) => {
    const handler = (_event, url) => {
      try {
        cb(typeof url === "string" ? url : "");
      } catch {
        /* ignore */
      }
    };
    ipcRenderer.on("menu:open-import", handler);
    return () => ipcRenderer.removeListener("menu:open-import", handler);
  },
});
