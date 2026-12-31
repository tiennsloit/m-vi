# Videos

Animated explainers, each a page that plays like a video. Open `index.html` in a browser to watch and scrub it.

- `progress-update/`: for the marketing team. About 68 seconds, English titles with Vietnamese subtitles.
- `cpt-results/`: the internal version, with the CPT scores, likely causes and the SFT experiment plan. About 72 seconds.

Render one to a 1080p MP4 (needs `npm install` and ffmpeg):

    videos/render.sh progress-update

Each page exposes `window.DURATION` and `window.seek(t)`. `capture.js` steps through them in Electron and ffmpeg joins the frames.
