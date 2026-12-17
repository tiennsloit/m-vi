#!/usr/bin/env bash
# Builds the signed + notarized macOS DMGs and the Windows installer, checks them,
# and publishes them as a GitHub release named after the version in package.json.
#
# Needs on this Mac: the "Developer ID Application" certificate in the keychain,
# an App Store Connect API key in ~/.appstoreconnect/private_keys/AuthKey_<id>.p8,
# ASC_ISSUER_ID in the environment, and gh logged in.
set -euo pipefail
cd "$(dirname "$0")/.."

V=$(node -p 'require("./package.json").version')
TAG="v$V"
REPO=tiennsloit/m-vi

if [ -n "$(git status --porcelain)" ]; then echo "Commit your changes first."; exit 1; fi
if gh release view "$TAG" -R "$REPO" >/dev/null 2>&1; then echo "$TAG already exists: bump the version in package.json."; exit 1; fi
security find-identity -v -p codesigning | grep -q "Developer ID Application" || { echo "No Developer ID Application certificate in the keychain."; exit 1; }

KEY=$(ls ~/.appstoreconnect/private_keys/AuthKey_*.p8 2>/dev/null | head -1)
[ -n "$KEY" ] || { echo "No App Store Connect API key in ~/.appstoreconnect/private_keys."; exit 1; }
: "${ASC_ISSUER_ID:?Set ASC_ISSUER_ID (App Store Connect > Users and Access > Integrations)}"
export APPLE_API_KEY="$KEY"
export APPLE_API_KEY_ID=$(basename "$KEY" .p8 | sed 's/^AuthKey_//')
export APPLE_API_ISSUER="$ASC_ISSUER_ID"

rm -rf release
echo "== macOS: build, sign, notarize (a few minutes)"
npx electron-builder --mac --publish never
echo "== Windows: build"
npx electron-builder --win --publish never

echo "== Checking the macOS builds"
# electron-builder notarizes the app inside; the DMG itself is notarized and stapled here.
for dmg in release/*.dmg; do
  echo "-- notarizing $(basename "$dmg")"
  xcrun notarytool submit "$dmg" --key "$APPLE_API_KEY" --key-id "$APPLE_API_KEY_ID" --issuer "$APPLE_API_ISSUER" --wait
  xcrun stapler staple "$dmg"
  spctl -a -t open --context context:primary-signature -v "$dmg"
done
for app in release/mac*/"m-vi Deploy.app"; do
  codesign --verify --deep --strict "$app"
  spctl -a -t exec -v "$app"
  xcrun stapler validate "$app"
done

ASSETS=(release/*.dmg release/*.exe)
(cd release && shasum -a 256 *.dmg *.exe > SHA256SUMS.txt)
ASSETS+=(release/SHA256SUMS.txt)
echo "== Publishing $TAG"
git push origin HEAD
gh release create "$TAG" -R "$REPO" --target "$(git rev-parse HEAD)" --title "m-vi Deploy $V" --notes "macOS: open the DMG for your Mac (arm64 = Apple Silicon, x64 = Intel) and drag the app to Applications. Signed and notarized.

Windows 11: run the .exe installer. It is not code-signed yet, so SmartScreen may say \"Windows protected your PC\": choose More info, then Run anyway.

After installing on another computer: run \`aws configure\` with the same AWS access, then open the app. It loads both PCs from S3." "${ASSETS[@]}"
echo "Done: https://github.com/$REPO/releases/tag/$TAG"
