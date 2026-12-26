// Renders a page's frame(t) frame by frame in headless Chrome and pipes the frames into ffmpeg (nothing is saved per frame).
//   node render.mjs stills <dir> <t,t,...> [page.html]        a few JPEGs to look at
//   node render.mjs video <audio.wav> <out.mp4> [page.html]   the full video, 1080p60
// page.html is video.html (the default) or replay.html.
import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { once } from "node:events";
import { open } from "./chrome.mjs";

const FPS = 60, WORKERS = 4;
const [mode, a, b, file = "video.html"] = process.argv.slice(2);
const page = new URL(`./${file}#render`, import.meta.url).href;
const frame = async (c, t) => Buffer.from(await c.run(`frame(${t})`), "base64");

if (mode === "stills") {
  const c = await open(page);
  for (const t of b.split(",")) writeFileSync(join(a, `f${t.padStart(5, "0")}.jpg`), await frame(c, +t));
  await c.close();
} else if (mode === "video") {
  const cs = await Promise.all(Array.from({ length: WORKERS }, () => open(page)));
  const DUR = await cs[0].run("DUR");
  // light grain hides banding in the dark gradients
  const ff = spawn("ffmpeg", ["-y", "-loglevel", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", String(FPS), "-i", "-", "-i", a,
    "-vf", "scale=in_range=full:out_range=tv:in_color_matrix=bt601:out_color_matrix=bt709,noise=alls=3:allf=t,format=yuv420p",
    "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-maxrate", "24M", "-bufsize", "48M", "-profile:v", "high",
    "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
    "-c:a", "aac", "-b:a", "256k", "-t", String(DUR), "-movflags", "+faststart", b], { stdio: ["pipe", "inherit", "inherit"] });
  const done = once(ff, "exit");
  const N = FPS * DUR;
  for (let i = 0; i < N; i += WORKERS) {
    const fs = await Promise.all(cs.map((c, k) => (i + k < N ? frame(c, (i + k) / FPS) : null)));
    for (const f of fs) if (f && !ff.stdin.write(f)) await once(ff.stdin, "drain");
    if (i % 600 === 0) console.log(`${i}/${N}`);
  }
  ff.stdin.end();
  const [code] = await done;
  await Promise.all(cs.map((c) => c.close()));
  console.log(code === 0 ? `Done: ${b}` : `ffmpeg failed (${code})`);
  process.exit(code);
} else console.log("usage: render.mjs stills <dir> <times> [page.html] | video <audio.wav> <out.mp4> [page.html]");
