// Steps an animation page frame by frame (window.seek / window.DURATION) and saves PNGs. Used by render.sh.
const { app, BrowserWindow } = require("electron");
const fs = require("fs"), path = require("path");
const [page, out, fps] = [process.env.PAGE, process.env.OUT, +process.env.FPS || 30];
app.disableHardwareAcceleration();
app.whenReady().then(async () => {
  const w = new BrowserWindow({ show: false, useContentSize: true, width: 1280, height: 720, webPreferences: { offscreen: true } });
  w.webContents.setFrameRate(60);
  await w.loadFile(page);
  await w.webContents.insertCSS(".wrap{padding:0!important;max-width:none!important}h1,.sub,.bar,.note{display:none!important}.frame{border-radius:0!important;box-shadow:none!important}body{overflow:hidden}");
  const dur = await w.webContents.executeJavaScript("document.fonts.ready.then(()=>new Promise(r=>setTimeout(r,500))).then(()=>DURATION)");
  fs.mkdirSync(out, { recursive: true });
  const n = Math.round(dur * fps);
  const list = process.env.FRAMES ? process.env.FRAMES.split(",").map(Number) : Array.from({ length: n + 1 }, (_, i) => i);
  for (const i of list) {
    await w.webContents.executeJavaScript(`seek(${i / fps}); new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))`);
    const img = await w.webContents.capturePage({ x: 0, y: 0, width: 1280, height: 720 });
    fs.writeFileSync(path.join(out, String(i).padStart(5, "0") + ".png"), img.toPNG());
    if (i % 150 === 0) console.log(`frame ${i}/${n}`, img.getSize());
  }
  app.quit();
});
