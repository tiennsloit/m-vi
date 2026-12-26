// Captures the footage replay.html shows, into .media/ (not in git): the animation page, and cuts of m-vi-promo.mp4.
import { execFileSync } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { open } from "./chrome.mjs";

const out = new URL("./.media/", import.meta.url).pathname;
mkdirSync(out, { recursive: true });
// The page's first colours, before "make color like gucli.com, not red like that".
const RED = `:root{--bg:#120d0b!important;--ink:#f3eee9!important;--a:#ff4a1c!important;--af:#ff4a1c!important;--soft:#211a17!important;--mute:#a99f98!important;--panel:#211a17!important;--line:#3d332e!important;--disp:"Arial Narrow",sans-serif!important}
#rail{background:#ff4a1c!important}#rail .grp span{color:#111}#rail button{background:none;border:2px solid #111;color:#111}#rail button[aria-current=true]{background:#111;border-color:#111;color:#fff}`;
// The page's clock is ours: requestAnimationFrame waits to be stepped, CSS animations are set to the same time.
const CLOCK = `(()=>{let q=[],now=0;window.requestAnimationFrame=f=>q.push(f);window.go=ms=>{while(now<ms){now=Math.min(ms,now+50);const r=q;q=[];r.forEach(f=>f(now))}document.getAnimations().forEach(a=>{a.pause();a.currentTime=ms})}})()`;

async function clip(name, step, from, to, frames, css = "") {
  const c = await open("about:blank", false);
  await c.send("Page.enable");
  await c.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 860, deviceScaleFactor: 1, mobile: false });
  await c.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: "dark" }] });
  await c.send("Page.addScriptToEvaluateOnNewDocument", { source: CLOCK });
  await c.send("Page.navigate", { url: new URL("../docs/pipeline-animation.html", import.meta.url).href + "#" + step });
  await new Promise((r) => setTimeout(r, 1500));
  await c.run(`document.head.append(Object.assign(document.createElement('style'),{textContent:${JSON.stringify(css + "html{scrollbar-width:none;scroll-behavior:auto!important}")}}));document.getElementById('rail').scrollIntoView();0`);
  for (let i = 0; i < frames; i++) {
    await c.run(`go(${(from + ((to - from) * i) / (frames - 1)) * 1000})`);
    const s = await c.send("Page.captureScreenshot", { format: "jpeg", quality: 92 });
    writeFileSync(`${out}${name}-${i}.jpg`, Buffer.from(s.result.data, "base64"));
  }
  await c.close();
}
await Promise.all([
  clip("red", "data-cpt", 0.4, 7, 120, RED), clip("data", "data-cpt", 0.4, 7, 120),
  clip("train", "train-cpt", 0.4, 8.5, 60), clip("export", "export", 0.4, 8.5, 60),
]);
// Five two-second cuts of the finished video.
[1.5, 5.2, 18.6, 27.8, 43.2].forEach((t, k) => execFileSync("ffmpeg", ["-y", "-v", "error", "-ss", String(t), "-i", new URL("./m-vi-promo.mp4", import.meta.url).pathname,
  "-frames:v", "120", "-q:v", "2", "-start_number", "0", `${out}cut${k}-%d.jpg`]));
console.log("captured into .media/");
