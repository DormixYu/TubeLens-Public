const { app, BrowserWindow, ipcMain, clipboard, shell, Menu, dialog } = require("electron");
const path = require("path");
const fs = require("fs");
const http = require("http");
const net = require("net");
const { spawn } = require("child_process");

const isDev = !app.isPackaged;
const projectRoot = path.resolve(__dirname, "..");

let backendProc = null;
let backendUrl = "";
let mainWindow = null;
let backendLog = "";
let quitting = false;

function prepareRuntime(res) {
  // The bundled Python and venv live inside the (possibly read-only, possibly
  // relocated) app bundle, while Python needs an absolute `home` in pyvenv.cfg.
  // So we keep the heavy files in Resources and build a tiny venv shim in
  // userData that points at them with fresh absolute paths on every launch.
  const basePython = path.join(res, "runtime", "python");
  const baseExe = path.join(basePython, "bin", "python3.12");
  const venvLib = path.join(res, "runtime", ".venv", "lib");
  const venvDir = path.join(app.getPath("userData"), "runtime", ".venv");
  const binDir = path.join(venvDir, "bin");
  fs.mkdirSync(binDir, { recursive: true });

  const cfgPath = path.join(venvDir, "pyvenv.cfg");
  const cfg = [
    `home = ${path.join(basePython, "bin")}`,
    `executable = ${baseExe}`,
    "implementation = CPython",
    "version_info = 3.12.13",
    "include-system-site-packages = false",
    "",
  ].join("\n");
  let prev = null;
  try {
    prev = fs.readFileSync(cfgPath, "utf8");
  } catch {
    /* first run */
  }
  if (prev !== cfg) fs.writeFileSync(cfgPath, cfg);

  const ensureLink = (linkPath, target) => {
    try {
      if (fs.readlinkSync(linkPath) === target) return;
    } catch {
      /* not a symlink yet */
    }
    try {
      fs.rmSync(linkPath, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
    fs.symlinkSync(target, linkPath);
  };
  ensureLink(path.join(binDir, "python"), baseExe);
  ensureLink(path.join(binDir, "python3"), "python");
  ensureLink(path.join(binDir, "python3.12"), "python");
  ensureLink(path.join(venvDir, "lib"), venvLib);
  return path.join(binDir, "python");
}

function resolvePaths() {
  if (isDev) {
    return {
      backendDir: path.join(projectRoot, "backend"),
      python: path.join(projectRoot, ".venv", "bin", "python"),
      dataDir: process.env.TUBELENS_DATA_DIR || path.join(projectRoot, "data"),
      extraPath: [],
    };
  }
  const res = process.resourcesPath;
  return {
    backendDir: path.join(res, "backend"),
    python: process.env.TUBELENS_PYTHON || prepareRuntime(res),
    dataDir: process.env.TUBELENS_DATA_DIR || path.join(app.getPath("userData"), "data"),
    // Bundled Node.js lets yt-dlp solve YouTube's JS challenges; Homebrew paths
    // are added because apps launched from Finder get a bare PATH.
    extraPath: [path.join(res, "runtime", "bin"), "/opt/homebrew/bin", "/usr/local/bin"],
  };
}

function httpGet(url, timeout = 1500) {
  return new Promise((resolve) => {
    const req = http.get(url, { timeout }, (res) => {
      let body = "";
      res.on("data", (c) => (body += c));
      res.on("end", () => resolve({ ok: res.statusCode === 200, body }));
    });
    req.on("error", () => resolve({ ok: false, body: "" }));
    req.on("timeout", () => {
      req.destroy();
      resolve({ ok: false, body: "" });
    });
  });
}

function isPortFree(port) {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.once("error", () => resolve(false));
    srv.once("listening", () => srv.close(() => resolve(true)));
    srv.listen(port, "127.0.0.1");
  });
}

async function pickPort(preferred) {
  if (await isPortFree(preferred)) return preferred;
  for (let p = preferred + 1; p < preferred + 40; p++) {
    if (await isPortFree(p)) return p;
  }
  throw new Error("未找到可用的本地服务端口");
}

function isTubeLens(response) {
  if (!response.ok) return false;
  try {
    const health = JSON.parse(response.body);
    return health.ok === true && health.service === "tubelens";
  } catch {
    return false;
  }
}

async function waitForHealth(url, timeoutMs = 120000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const r = await httpGet(url + "/api/health", 1200);
    if (!backendProc || backendProc.exitCode !== null) return false;
    if (isTubeLens(r)) return true;
    await new Promise((r2) => setTimeout(r2, 350));
  }
  return false;
}

function appendLog(line) {
  try {
    const dir = path.join(app.getPath("userData"), "logs");
    fs.mkdirSync(dir, { recursive: true });
    fs.appendFileSync(path.join(dir, "backend.log"), line);
  } catch {
    /* ignore */
  }
}

async function ensureBackend() {
  // Reuse an already running local backend (e.g. started via ./start.sh in development).
  const existing = await httpGet("http://127.0.0.1:8787/api/health", 800);
  if (isTubeLens(existing)) {
    backendUrl = "http://127.0.0.1:8787";
    return backendUrl;
  }

  const p = resolvePaths();
  const port = await pickPort(8787);
  backendUrl = `http://127.0.0.1:${port}`;
  if (!fs.existsSync(p.python)) {
    throw new Error(`找不到内置 Python 运行时：${p.python}`);
  }
  fs.mkdirSync(p.dataDir, { recursive: true });

  const env = {
    ...process.env,
    PATH: [...(p.extraPath || []), process.env.PATH || "/usr/bin:/bin:/usr/sbin:/sbin"].join(":"),
    TUBELENS_DATA_DIR: p.dataDir,
    TUBELENS_HOST: "127.0.0.1",
    TUBELENS_PORT: String(port),
    PYTHONUNBUFFERED: "1",
    PYTHONIOENCODING: "utf-8",
  };
  appendLog(`\n[${new Date().toISOString()}] starting backend: ${p.python} -m uvicorn app.main:app --port ${port} (cwd=${p.backendDir}, data=${p.dataDir})\n`);
  backendProc = spawn(p.python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
    cwd: p.backendDir,
    env,
    stdio: ["ignore", "pipe", "pipe"],
  });
  backendProc.stdout.on("data", (d) => appendLog(d.toString()));
  backendProc.stderr.on("data", (d) => appendLog(d.toString()));
  backendProc.on("error", (err) => {
    appendLog(`backend error: ${err.message}\n`);
    backendProc = null;
    backendUrl = "";
  });
  backendProc.on("exit", (code, signal) => {
    appendLog(`[${new Date().toISOString()}] backend exited code=${code} signal=${signal}\n`);
    if (!quitting) {
      backendProc = null;
      backendUrl = "";
    }
  });

  const ok = await waitForHealth(backendUrl, 120000);
  if (!ok) {
    backendLog = path.join(app.getPath("userData"), "logs", "backend.log");
    throw new Error("本地服务启动失败");
  }
  return backendUrl;
}

function errorPage(message) {
  const html = `<!doctype html><meta charset="utf-8"><style>
    body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;background:transparent;font-family:-apple-system,"PingFang SC",sans-serif;color:#1d1d1f}
    .box{max-width:460px;padding:28px;border-radius:14px;background:rgba(255,255,255,.72);border:1px solid rgba(255,255,255,.7);box-shadow:0 14px 34px -14px rgba(0,0,0,.25)}
    h1{font-size:18px;margin:0 0 8px}p{font-size:13px;color:#6e6e73;line-height:1.6;margin:0 0 6px}code{font-size:11px;word-break:break-all}
  </style><div class="box"><h1>TubeLens 无法启动本地服务</h1><p>${String(message).replace(/</g, "&lt;")}</p><p>日志文件：<code>${backendLog || "—"}</code></p></div>`;
  return "data:text/html;charset=utf-8," + encodeURIComponent(html);
}

function createWindow() {
  const isMac = process.platform === "darwin";
  mainWindow = new BrowserWindow({
    width: 1380,
    height: 880,
    minWidth: 1040,
    minHeight: 680,
    title: "TubeLens",
    show: false,
    backgroundColor: isMac ? "#00000000" : "#e4e7ec",
    titleBarStyle: isMac ? "hiddenInset" : "default",
    trafficLightPosition: isMac ? { x: 16, y: 18 } : undefined,
    vibrancy: isMac ? "under-window" : undefined,
    visualEffectState: isMac ? "active" : undefined,
    webPreferences: {
      preload: path.join(__dirname, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
      backgroundThrottling: false,
    },
  });

  const win = mainWindow;
  win.once("ready-to-show", () => win.show());
  win.once("closed", () => {
    if (mainWindow === win) mainWindow = null;
  });
  const captureArg = process.argv.find((a) => a.startsWith("--capture="));
  const captureFlag = path.join(app.getPath("userData"), "capture.txt");
  let capturePath = (captureArg && captureArg.slice("--capture=".length)) || process.env.TUBELENS_CAPTURE || "";
  if (!capturePath) {
    try {
      capturePath = fs.readFileSync(captureFlag, "utf8").trim();
    } catch {
      /* no capture requested */
    }
  }
  if (capturePath) {
    // Verification hook: render once, save a PNG screenshot, then stay open.
    mainWindow.webContents.once("did-finish-load", () => {
      appendLog(`[${new Date().toISOString()}] capture: page loaded, scheduling screenshot\n`);
      setTimeout(async () => {
        try {
          let png = null;
          try {
            mainWindow.webContents.debugger.attach("1.3");
            const shot = await mainWindow.webContents.debugger.sendCommand("Page.captureScreenshot", { format: "png" });
            png = Buffer.from(shot.data, "base64");
            mainWindow.webContents.debugger.detach();
          } catch {
            const img = await mainWindow.webContents.capturePage();
            png = img.toPNG();
          }
          fs.writeFileSync(capturePath, png);
          try {
            fs.rmSync(captureFlag, { force: true });
          } catch {
            /* ignore */
          }
          appendLog(`[${new Date().toISOString()}] capture saved: ${capturePath}\n`);
        } catch (err) {
          appendLog(`[${new Date().toISOString()}] capture failed: ${err}\n`);
        }
      }, 3500);
    });
  }
  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) shell.openExternal(url);
    return { action: "deny" };
  });
  mainWindow.webContents.on("will-navigate", (e, url) => {
    if (backendUrl && new URL(url).origin === backendUrl) return;
    e.preventDefault();
    if (/^https?:\/\//i.test(url)) {
      shell.openExternal(url);
    }
  });
  return mainWindow;
}

function buildMenu() {
  const isMac = process.platform === "darwin";
  const template = [
    ...(isMac
      ? [
          {
            label: "TubeLens",
            submenu: [
              { role: "about", label: "关于 TubeLens" },
              { type: "separator" },
              { role: "hide", label: "隐藏 TubeLens" },
              { role: "hideOthers", label: "隐藏其他" },
              { role: "unhide", label: "显示全部" },
              { type: "separator" },
              { role: "quit", label: "退出 TubeLens" },
            ],
          },
        ]
      : []),
    {
      label: "文件",
      submenu: [
        {
          label: "导入链接…",
          accelerator: "CmdOrCtrl+N",
          click: () => mainWindow && mainWindow.webContents.send("menu:open-import"),
        },
        {
          label: "粘贴并导入链接",
          accelerator: "CmdOrCtrl+Shift+V",
          click: () => mainWindow && mainWindow.webContents.send("menu:open-import", clipboard.readText()),
        },
        { type: "separator" },
        isMac ? { role: "close", label: "关闭窗口" } : { role: "quit", label: "退出" },
      ],
    },
    {
      label: "编辑",
      submenu: [
        { role: "undo", label: "撤销" },
        { role: "redo", label: "重做" },
        { type: "separator" },
        { role: "cut", label: "剪切" },
        { role: "copy", label: "拷贝" },
        { role: "paste", label: "粘贴" },
        { role: "selectAll", label: "全选" },
      ],
    },
    {
      label: "显示",
      submenu: [
        { role: "reload", label: "重新载入" },
        { role: "toggleDevTools", label: "开发者工具" },
        { type: "separator" },
        { role: "resetZoom", label: "实际大小" },
        { role: "zoomIn", label: "放大" },
        { role: "zoomOut", label: "缩小" },
        { type: "separator" },
        { role: "togglefullscreen", label: "切换全屏" },
      ],
    },
    {
      label: "窗口",
      submenu: [
        { role: "minimize", label: "最小化" },
        { role: "zoom", label: "缩放" },
        ...(isMac ? [{ type: "separator" }, { role: "front", label: "前置全部窗口" }] : []),
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

const gotLock = app.requestSingleInstanceLock();
if (!gotLock) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore();
      mainWindow.focus();
    }
  });

  app.whenReady().then(async () => {
    appendLog(`\n[${new Date().toISOString()}] app ready argv=${JSON.stringify(process.argv.slice(1))} packaged=${app.isPackaged}\n`);
    ipcMain.handle("clipboard:read", () => clipboard.readText());
    ipcMain.handle("shell:open-external", (_e, url) => {
      const target = String(url || "");
      if (/^https?:\/\//i.test(target) || target.startsWith("x-apple.systempreferences:")) {
        return shell.openExternal(target);
      }
      return null;
    });
    // Pick a cookies.txt the user already exported; the dialog grants access to it,
    // so this path works even when Full Disk Access is not granted to the app.
    ipcMain.handle("dialog:pick-cookies", async () => {
      const res = await dialog.showOpenDialog(mainWindow || undefined, {
        title: "选择 Cookies 文件",
        properties: ["openFile"],
        filters: [
          { name: "Cookies", extensions: ["txt", "json"] },
          { name: "所有文件", extensions: ["*"] },
        ],
      });
      if (res.canceled || !res.filePaths || !res.filePaths.length) return "";
      const p = res.filePaths[0];
      const st = await fs.promises.stat(p);
      if (!st.isFile()) throw new Error("请选择普通文本文件");
      if (st.size > 5 * 1024 * 1024) throw new Error("文件过大，请选择 cookies.txt");
      return fs.promises.readFile(p, "utf8");
    });
    // Restart the app so a freshly granted macOS permission takes effect.
    ipcMain.handle("app:relaunch", () => {
      app.relaunch();
      app.quit();
      return true;
    });
    buildMenu();
    const win = createWindow();
    try {
      await ensureBackend();
      await win.loadURL(backendUrl + "/");
    } catch (err) {
      appendLog(`[${new Date().toISOString()}] startup error: ${err && err.stack ? err.stack : err}\n`);
      await win.loadURL(errorPage(err && err.message ? err.message : String(err)));
    }
    app.on("activate", async () => {
      if (BrowserWindow.getAllWindows().length === 0) {
        const w = createWindow();
        try {
          if (!backendUrl) await ensureBackend();
          await w.loadURL(backendUrl + "/");
        } catch (err) {
          await w.loadURL(errorPage(err && err.message ? err.message : String(err)));
        }
      }
    });
  });

  app.on("before-quit", () => {
    quitting = true;
    if (backendProc) {
      try {
        backendProc.kill("SIGTERM");
      } catch {
        /* ignore */
      }
    }
  });

  app.on("window-all-closed", () => {
    if (process.platform !== "darwin") app.quit();
  });
}
