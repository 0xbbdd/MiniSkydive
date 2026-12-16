#!/bin/sh
# Build Skydive-Agent.app into app/build/ and register the local Python brain path.
set -eu
cd "$(dirname "$0")/.."
ROOT="$(cd .. && pwd)"

CONFIG="${SKYDIVE_CONFIG:-release}"
SIGN_ID="${SKYDIVE_SIGN_ID:-}"
if [ -z "$SIGN_ID" ]; then
  # Auto-use a local self-signed dev cert if present so macOS TCC preserves permissions across rebuilds
  if security find-identity -v -p codesigning 2>/dev/null | grep -q '"Skydive-Agent Dev"'; then
    SIGN_ID="Skydive-Agent Dev"
  fi
fi
OUT="build"

echo "==> swift build -c $CONFIG (FreefallApp -> Skydive-Agent.app)"
swift build -c "$CONFIG" --product FreefallApp
BIN="$(swift build -c "$CONFIG" --show-bin-path)"

mkdir -p "$OUT"
APP="$OUT/Skydive-Agent.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN/FreefallApp" "$APP/Contents/MacOS/Skydive-Agent"
cp "Resources/Freefall-Info.plist" "$APP/Contents/Info.plist"
if [ ! -f "Resources/AppIcon.icns" ] && [ -x "$ROOT/.venv/bin/python" ]; then
  "$ROOT/.venv/bin/python" "scripts/make_icon.py"
fi
if [ -f "Resources/AppIcon.icns" ]; then
  cp "Resources/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
fi
if [ -f "Resources/BrandMark.png" ]; then
  cp "Resources/BrandMark.png" "$APP/Contents/Resources/BrandMark.png"
fi
printf 'APPL????' > "$APP/Contents/PkgInfo"

if [ -n "$SIGN_ID" ]; then
  codesign --force --options runtime --timestamp --entitlements "Resources/Freefall.entitlements" --sign "$SIGN_ID" "$APP"
else
  codesign --force --options runtime --entitlements "Resources/Freefall.entitlements" --sign - "$APP"
fi
codesign --verify --strict "$APP"
plutil -lint "$APP/Contents/Info.plist" >/dev/null

# Register the project root & venv Python so Skydive-Agent.app always finds its brain
SUPPORT_DIR="$HOME/Library/Application Support/Skydive-Agent"
mkdir -p "$SUPPORT_DIR"
cat > "$SUPPORT_DIR/brain.json" <<JSON
{
  "python": "$ROOT/.venv/bin/python",
  "root": "$ROOT"
}
JSON

echo "==> done: $ROOT/app/$APP"
echo "    registered brain: $ROOT/.venv/bin/python"
