#!/bin/sh
# Renders one animation page to a 1080p MP4: videos/render.sh progress-update
# Needs the repo's Electron (npm install) and ffmpeg.
set -e
cd "$(dirname "$0")/.."
name=${1:?usage: videos/render.sh <folder under videos/>}
frames=$(mktemp -d)
PAGE="$PWD/videos/$name/index.html" OUT="$frames" FPS=30 ./node_modules/.bin/electron videos/capture.js
ffmpeg -y -loglevel error -framerate 30 -i "$frames/%05d.png" -vf "scale=1920:1080:flags=lanczos" \
  -c:v libx264 -preset slow -crf 18 -pix_fmt yuv420p -movflags +faststart "videos/$name.mp4"
rm -rf "$frames"
echo "Saved videos/$name.mp4"
