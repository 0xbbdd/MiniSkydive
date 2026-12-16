#!/bin/bash
# Build a distributable macOS .dmg installer for MiniSkydive (app + embedded backend + Applications link).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ROOT="$(cd "$APP_DIR/.." && pwd)"

ARCH="$(uname -m)"
VOL_NAME="${SKYDIVE_VOL_NAME:-MiniSkydive}"
APP_NAME="${SKYDIVE_APP_NAME:-MiniSkydive.app}"
OUT_DIR="$ROOT/dist"
DMG_NAME="${SKYDIVE_DMG_NAME:-MiniSkydive-macOS-${ARCH}.dmg}"
DMG_PATH="$OUT_DIR/$DMG_NAME"

SIGN_ID="${SKYDIVE_SIGN_ID:-}"
if [ -z "$SIGN_ID" ]; then
  if security find-identity -v -p codesigning 2>/dev/null | grep -q '"Skydive-Agent Dev"'; then
    SIGN_ID="Skydive-Agent Dev"
  fi
fi

echo "==> Step 1/4: Building Release app bundle"
"$SCRIPT_DIR/bundle.sh"

mkdir -p "$OUT_DIR"
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/miniskydive-dmg.XXXXXXXX")"
trap 'rm -rf "$STAGE"' EXIT

DMG_ROOT="$STAGE/dmg"
mkdir -p "$DMG_ROOT"

echo "==> Step 2/4: Staging $APP_NAME with embedded Python backend"
DEST_APP="$DMG_ROOT/$APP_NAME"
cp -R "$APP_DIR/build/Skydive-Agent.app" "$DEST_APP"

BACKEND_DIR="$DEST_APP/Contents/Resources/backend"
mkdir -p "$BACKEND_DIR" "$BACKEND_DIR/models"
cp "$ROOT/pyproject.toml" "$BACKEND_DIR/pyproject.toml"
cp "$ROOT/config.toml" "$BACKEND_DIR/config.toml"
rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '*.pyo' --exclude '*.egg-info' --exclude '.DS_Store' \
  "$ROOT/src" "$BACKEND_DIR/"

# Bundle lightweight Silero VAD ONNX (~1.8 MB) directly so local VAD works offline out of the box
if [ -x "$ROOT/.venv/bin/python" ]; then
  SILERO_ONNX="$("$ROOT/.venv/bin/python" -c 'from skydive_agent.audio.vad import _locate_silero_onnx; print(_locate_silero_onnx())' 2>/dev/null || true)"
  if [ -n "$SILERO_ONNX" ] && [ -f "$SILERO_ONNX" ]; then
    cp "$SILERO_ONNX" "$BACKEND_DIR/models/silero_vad.onnx"
  fi
fi

cat > "$BACKEND_DIR/setup_runtime.sh" <<'SETUP'
#!/bin/bash
# First-launch bootstrap for standalone MiniSkydive.app installed from DMG.
set -euo pipefail
BACKEND_DIR="$(cd "$(dirname "$0")" && pwd)"
SUPPORT_DIR="${1:-$HOME/Library/Application Support/Skydive-Agent}"
VENV_DIR="$SUPPORT_DIR/venv"

mkdir -p "$SUPPORT_DIR"
if [ -x "$VENV_DIR/bin/python" ] && "$VENV_DIR/bin/python" -c "import skydive_agent, sherpa_onnx, onnxruntime" >/dev/null 2>&1; then
  exit 0
fi

# Stage read-only bundle backend into a writable temp dir so pip/uv never writes inside .app
TMP_BUILD="$(mktemp -d "${TMPDIR:-/tmp}/skydive-pkg.XXXXXXXX")"
trap 'rm -rf "$TMP_BUILD"' EXIT
cp -R "$BACKEND_DIR/pyproject.toml" "$BACKEND_DIR/src" "$TMP_BUILD/"

export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
echo "[MiniSkydive] Bootstrapping local Python runtime into $VENV_DIR ..."
if command -v uv >/dev/null 2>&1; then
  uv venv --python 3.12 "$VENV_DIR" || uv venv "$VENV_DIR"
  uv pip install --python "$VENV_DIR/bin/python" --quiet "$TMP_BUILD"
  if [ ! -f "$BACKEND_DIR/models/silero_vad.onnx" ]; then
    uv pip install --python "$VENV_DIR/bin/python" --quiet --no-deps silero-vad || true
  fi
else
  PY_BIN="$(command -v python3.12 || command -v python3.11 || command -v python3 || true)"
  if [ -z "$PY_BIN" ]; then
    echo "[MiniSkydive] ERROR: Python 3.11+ or uv is required on first launch." >&2
    exit 1
  fi
  "$PY_BIN" -m venv "$VENV_DIR"
  "$VENV_DIR/bin/pip" install --quiet --upgrade pip
  "$VENV_DIR/bin/pip" install --quiet "$TMP_BUILD"
  if [ ! -f "$BACKEND_DIR/models/silero_vad.onnx" ]; then
    "$VENV_DIR/bin/pip" install --quiet --no-deps silero-vad || true
  fi
fi
echo "[MiniSkydive] Runtime ready."
SETUP
chmod +x "$BACKEND_DIR/setup_runtime.sh"

# Re-sign the staged .app cleanly after adding Contents/Resources/backend
if [ -n "$SIGN_ID" ]; then
  codesign --force --options runtime --timestamp --entitlements "$APP_DIR/Resources/MiniSkydive.entitlements" --sign "$SIGN_ID" "$DEST_APP"
else
  codesign --force --entitlements "$APP_DIR/Resources/MiniSkydive.entitlements" --sign - "$DEST_APP"
fi
codesign --verify --strict "$DEST_APP"
plutil -lint "$DEST_APP/Contents/Info.plist" >/dev/null

# Standard macOS DMG layout: App + Applications symlink + Quick Start note
ln -s /Applications "$DMG_ROOT/Applications"

cat > "$DMG_ROOT/Quick Start.txt" <<'TXT'
MiniSkydive — You Speak, I Act (macOS 14+)
===========================================

1. Drag "MiniSkydive.app" into "Applications".
2. Launch MiniSkydive from Applications (first launch automatically prepares
   the local Python runtime inside ~/Library/Application Support/Skydive-Agent).
3. Grant macOS permissions when prompted:
   - Screen Recording
   - Accessibility
   - Microphone
4. Click the Key icon on the Floating Bar (or open Settings -> API & Model)
   to configure your Vision Reasoning LLM API Key and ASR API Key independently.

Shortcuts:
  Ctrl+Space  Mute / resume 7x24 voice listening
  Opt+Space   Show / hide the floating bar
  Opt+D       Toggle on-screen Metal drawing mode
  Esc         Clear screen ink / stop current task
  Esc x 2     Pause 7x24 session
TXT

if [ -f "$APP_DIR/Resources/AppIcon.icns" ]; then
  cp "$APP_DIR/Resources/AppIcon.icns" "$DMG_ROOT/.VolumeIcon.icns"
  if command -v SetFile >/dev/null 2>&1; then
    SetFile -a C "$DMG_ROOT" || true
  fi
fi

echo "==> Step 3/4: Creating compressed UDZO disk image -> $DMG_PATH"
rm -f "$DMG_PATH"
hdiutil create \
  -volname "$VOL_NAME" \
  -srcfolder "$DMG_ROOT" \
  -ov \
  -format UDZO \
  -imagekey zlib-level=9 \
  "$DMG_PATH"

echo "==> Step 4/4: Verifying disk image integrity"
hdiutil verify "$DMG_PATH"
SIZE="$(du -h "$DMG_PATH" | awk '{print $1}')"
SHA="$(shasum -a 256 "$DMG_PATH" | awk '{print $1}')"
echo "==> DMG ready: $DMG_PATH ($SIZE)"
echo "    SHA-256: $SHA"
