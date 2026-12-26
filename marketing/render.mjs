// Renders video.html frame by frame in headless Chrome and pipes the frames into ffmpeg (nothing is saved per frame).
//   node render.mjs stills <dir> <t,t,...>        a few JPEGs to look at
//   node render.mjs video <audio.wav> <out.mp4>   the full video, 1080p60
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { once } from "node:events";

const CHROME = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const FPS = 60, DUR = 52, WORKERS = 4;
const page = new URL("./video.html#render", import.meta.url).href;

async function open() {
  const dir = mkdtempSync(join(tmpdir(), "mvi-video-"));
  const p = spawn(CHROME, ["--headless=new", "--remote-debugging-port=0", `--user-data-dir=${dir}`, "--no-first-run",
    "--allow-file-access-from-files", "--window-size=1920,1080", "about:blank"], { stdio: ["ignore", "ignore", "pipe"] });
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
  for (let i = 0; i < 100 && !(await run("!!window.ready")); i++) await new Promise((r) => setTimeout(r, 50));
  await run("window.ready");
  return {
    frame: async (t) => Buffer.from(await run(`frame(${t})`), "base64"),
    close: async () => { ws.close(); const gone = once(p, "exit"); p.kill(); await gone; rmSync(dir, { recursive: true, force: true, maxRetries: 5 }); },
  };
}

const [mode, a, b] = process.argv.slice(2);
if (mode === "stills") {
  const c = await open();
  for (const t of b.split(",")) writeFileSync(join(a, `f${t.padStart(5, "0")}.jpg`), await c.frame(+t));
  await c.close();
} else if (mode === "video") {
  // light grain hides banding in the dark gradients
  const ff = spawn("ffmpeg", ["-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", String(FPS), "-i", "-", "-i", a,
    "-vf", "scale=in_range=full:out_range=tv:in_color_matrix=bt601:out_color_matrix=bt709,noise=alls=3:allf=t,format=yuv420p",
    "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-maxrate", "24M", "-bufsize", "48M", "-profile:v", "high",
    "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
    "-c:a", "aac", "-b:a", "256k", "-t", String(DUR), "-movflags", "+faststart", b], { stdio: ["pipe", "inherit", "inherit"] });
  const done = once(ff, "exit");
  const cs = await Promise.all(Array.from({ length: WORKERS }, open));
  const N = FPS * DUR;
  for (let i = 0; i < N; i += WORKERS) {
    const fs = await Promise.all(cs.map((c, k) => (i + k < N ? c.frame((i + k) / FPS) : null)));
    for (const f of fs) if (f && !ff.stdin.write(f)) await once(ff.stdin, "drain");
    if (i % 600 === 0) console.log(`${i}/${N}`);
  }
  ff.stdin.end();
  const [code] = await done;
  await Promise.all(cs.map((c) => c.close()));
  console.log(code === 0 ? `Done: ${b}` : `ffmpeg failed (${code})`);
  process.exit(code);
} else console.log("usage: render.mjs stills <dir> <times> | video <audio.wav> <out.mp4>");
