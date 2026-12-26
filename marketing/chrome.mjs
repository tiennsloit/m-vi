// Drives headless Chrome over its debugging port, with nothing to install.
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { once } from "node:events";

const CHROME = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";

/** A headless Chrome tab: { run(js), send(method, params), close() }. */
export async function open(page, waitReady = true) {
  const dir = mkdtempSync(join(tmpdir(), "mvi-video-"));
  const p = spawn(CHROME, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${dir}`, "--no-first-run",
    "--allow-file-access-from-files", "--window-size=1920,1080", "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
  process.once("exit", () => p.kill()); // also when the script crashes
  const url = await new Promise((ok, no) => {
    let s = "";
    p.stderr.on("data", (d) => { s += d; const m = s.match(/ws:\/\/[^\s]+/); if (m) ok(m[0]); });
    p.on("exit", () => no(new Error("Chrome did not start: " + s)));
  });
  const targets = await (await fetch(`http://${new URL(url).host}/json`)).json();
  const ws = new WebSocket(targets.find((t) => t.type === "page").webSocketDebuggerUrl);
  await once(ws, "open");
  let id = 0;
  const wait = new Map();
  ws.onmessage = (e) => { const m = JSON.parse(e.data); wait.get(m.id)?.(m); wait.delete(m.id); };
  const send = (method, params = {}) => new Promise((ok) => { wait.set(++id, ok); ws.send(JSON.stringify({ id, method, params })); });
  const run = async (expression) => {
    const r = await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (r.error || r.result.exceptionDetails) throw new Error(JSON.stringify(r.error || r.result.exceptionDetails));
    return r.result.result.value;
  };
  await send("Page.navigate", { url: page });
  for (let i = 0; waitReady && i < 200 && !(await run("!!window.ready").catch(() => false)); i++) await new Promise((r) => setTimeout(r, 50));
  if (waitReady) await run("window.ready");
  return {
    run, send,
    close: async () => { ws.close(); const gone = once(p, "exit"); p.kill(); await gone; rmSync(dir, { recursive: true, force: true, maxRetries: 5 }); },
  };
}
