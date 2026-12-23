const { app, BrowserWindow, ipcMain, safeStorage } = require("electron");
const fs = require("fs");
const path = require("path");
const remote = require("./remote");
const cloud = require("./cloud");

if (process.env.MVI_USER_DATA) app.setPath("userData", process.env.MVI_USER_DATA);

const dataDir = () => app.getPath("userData");
const settingsFile = () => path.join(dataDir(), "settings.json");

const DEFAULT_PCS = [
  { name: "PC 1 · 2× Quadro M6000", host: "", port: 22, user: "", remember: true,
    profile: { model: "Qwen/Qwen3-4B-Base", seq_len: 512, cpt_tokens_m: 100, sft_max_rows: 30000, batch_size: 1, grad_accum: 16, lora_r: 16, lr: 0.0001, eval_limit: 500 } },
  { name: "PC 2 · GTX 1080 Ti", host: "", port: 22, user: "", remember: true,
    profile: { model: "Qwen/Qwen3-0.6B-Base", seq_len: 512, cpt_tokens_m: 5, sft_max_rows: 5000, batch_size: 1, grad_accum: 16, lora_r: 16, lr: 0.0001, eval_limit: 300 } },
];

let pcs;
const passwords = []; // in memory; persisted only encrypted, and only with "remember"

function load() {
  let saved = [];
  try { saved = JSON.parse(fs.readFileSync(settingsFile(), "utf8")); } catch {}
  pcs = DEFAULT_PCS.map((d, i) => ({ ...d, ...saved[i], profile: { ...d.profile, ...(saved[i] || {}).profile } }));
  pcs.forEach((pc, i) => {
    passwords[i] = "";
    if (pc.passwordEnc && safeStorage.isEncryptionAvailable()) {
      try { passwords[i] = safeStorage.decryptString(Buffer.from(pc.passwordEnc, "base64")); } catch {}
    }
  });
}

function persist() {
  pcs.forEach((pc, i) => {
    delete pc.passwordEnc;
    if (pc.remember && passwords[i] && safeStorage.isEncryptionAvailable()) {
      pc.passwordEnc = safeStorage.encryptString(passwords[i]).toString("base64");
    }
  });
  fs.writeFileSync(settingsFile(), JSON.stringify(pcs, null, 2), { mode: 0o600 });
}

const conn = (i) => ({ host: pcs[i].host, port: pcs[i].port, user: pcs[i].user, password: passwords[i] });

function handle(channel, fn) {
  ipcMain.handle(channel, async (_e, ...args) => {
    try { return { ok: true, value: await fn(...args) }; }
    catch (e) { return { ok: false, error: e.message || String(e) }; }
  });
}

function index(i) {
  if (i !== 0 && i !== 1) throw new Error("bad PC index");
  return i;
}

const view = () => pcs.map(({ passwordEnc, ...pc }, i) => ({ ...pc, hasPassword: !!passwords[i] }));

handle("pcs:get", () => ({
  pcs: view(),
  firstRun: !fs.existsSync(settingsFile()),
  steps: JSON.parse(fs.readFileSync(path.join(__dirname, "..", "remote", "steps.json"), "utf8")),
}));

handle("cloud:save", () => cloud.save(pcs, passwords));

handle("cloud:load", async () => {
  const r = await cloud.load();
  if (!r) return null;
  pcs = DEFAULT_PCS.map((d, i) => ({ ...d, ...r.pcs[i], profile: { ...d.profile, ...(r.pcs[i] || {}).profile } }));
  pcs.forEach((_, i) => (passwords[i] = r.passwords[i] || ""));
  persist();
  return { pcs: view(), savedAt: r.savedAt, savedBy: r.savedBy, bucket: r.bucket, warning: r.warning };
});

handle("pcs:save", (i, form) => {
  const pc = pcs[index(i)];
  Object.assign(pc, {
    name: String(form.name || "").trim() || DEFAULT_PCS[i].name,
    host: String(form.host || "").trim(), port: Number(form.port) || 22, user: String(form.user || "").trim(),
    remember: !!form.remember, profile: { ...pc.profile, ...form.profile },
  });
  if (form.password) passwords[i] = String(form.password);
  if (form.forget) passwords[i] = "";
  persist();
  return { hasPassword: !!passwords[i] };
});

handle("ssh:fixTunnel", (i) => remote.setupTunnel(conn(index(i))));
handle("agent:install", (i) => remote.install(conn(index(i)), dataDir()));
handle("agent:status", (i, logId) => remote.agent(conn(index(i)), dataDir(), "status", { log: logId || null }));
handle("agent:add", async (i, steps, startAt) => {
  const c = conn(index(i));
  await remote.agent(c, dataDir(), "config", { profile: pcs[i].profile });
  return remote.agent(c, dataDir(), "add", { steps, start_at: startAt || null });
});
handle("agent:stop", (i, id) => remote.agent(conn(index(i)), dataDir(), "stop", { id }));
handle("agent:pause", (i, id) => remote.agent(conn(index(i)), dataDir(), "pause", { id }));
handle("agent:resume", (i, id) => remote.agent(conn(index(i)), dataDir(), "resume", { id }));
handle("agent:pauses", (i, args) => {
  const a = args || {};
  if (!["add", "remove", "add_weekly", "update_weekly"].includes(a.action)) throw new Error("unknown action");
  const out = { action: a.action, id: String(a.id || "") };
  if (a.action === "add") Object.assign(out, { start: Number(a.start) || 0, end: Number(a.end) || 0 });
  if (a.action.endsWith("weekly")) {  // "07:00"-style times, Mon=0 days; the agent checks them again
    for (const k of ["start", "end"]) if (k in a) out[k] = String(a[k]);
    if ("days" in a) out.days = (Array.isArray(a.days) ? a.days : []).map(Number).filter((d) => d >= 0 && d <= 6);
    if ("on" in a) out.on = !!a.on;
  }
  return remote.agent(conn(index(i)), dataDir(), "pauses", out);
});
handle("agent:clear", (i) => remote.agent(conn(index(i)), dataDir(), "clear"));
handle("agent:services", (i, action, id, on) => {
  const k = index(i);
  if (!["list", "start", "stop", "autostart", "forget"].includes(action)) throw new Error("unknown action");
  // the saved PC password doubles as the sudo password for systemd services; it travels on stdin only
  return remote.agent(conn(k), dataDir(), "services", { action, id: String(id || ""), on: !!on, sudo_password: action === "list" ? "" : passwords[k] || "" });
});
handle("agent:schedule", (i, schedule) => remote.agent(conn(index(i)), dataDir(), "config", { schedule }));

function createWindow() {
  const win = new BrowserWindow({
    width: 1280, height: 860, minWidth: 1000, minHeight: 640,
    title: "m-vi Deploy", backgroundColor: "#0f1115", icon: path.join(__dirname, "icon.png"),
    webPreferences: { preload: path.join(__dirname, "preload.js"), contextIsolation: true, nodeIntegration: false, sandbox: true },
  });
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  win.loadFile(path.join(__dirname, "index.html"));
}

app.whenReady().then(() => {
  if (process.platform === "darwin" && !app.isPackaged) app.dock.setIcon(path.join(__dirname, "icon.png"));
  load();
  createWindow();
  app.on("activate", () => { if (!BrowserWindow.getAllWindows().length) createWindow(); });
});
app.on("window-all-closed", () => app.quit());
