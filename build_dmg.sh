#!/usr/bin/env bash
set -euo pipefail

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
PIP_BIN="$ROOT_DIR/.venv/bin/pip"
PYINSTALLER_BIN="$ROOT_DIR/.venv/bin/pyinstaller"
APP_BUNDLE="$ROOT_DIR/dist/MacStats.app"
PLIST="$APP_BUNDLE/Contents/Info.plist"
DMG_ROOT="$ROOT_DIR/dist/dmg_root"
DMG_PATH="$ROOT_DIR/dist/MacStats-arm64.dmg"
PLIST_BUDDY="/usr/libexec/PlistBuddy"

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "Error: virtualenv python not found at $PYTHON_BIN" >&2
  exit 1
fi

if ! "$PYTHON_BIN" -m PyInstaller --version >/dev/null 2>&1; then
  echo "Installing pyinstaller into .venv..."
  "$PIP_BIN" install --quiet pyinstaller
fi

if [[ ! -f "$ROOT_DIR/assets/MacStats.icns" || ! -f "$ROOT_DIR/assets/menubarTemplate.png" || ! -f "$ROOT_DIR/assets/menubarTemplate@2x.png" || ! -f "$ROOT_DIR/assets/dmg-background.png" ]]; then
  echo "Generating MacStats.icns, menu bar template, and DMG assets..."
  "$PYTHON_BIN" "$ROOT_DIR/scripts/generate_icon.py"
fi

"$PYINSTALLER_BIN" \
  --name MacStats \
  --onedir \
  --windowed \
  --noconfirm \
  --clean \
  --icon "$ROOT_DIR/assets/MacStats.icns" \
  --add-data "$ROOT_DIR/assets/menubarTemplate.png:assets" \
  --add-data "$ROOT_DIR/assets/menubarTemplate@2x.png:assets" \
  --osx-bundle-identifier "bd.pro.imono.mac-stats" \
  --exclude-module tkinter \
  --exclude-module unittest \
  --exclude-module pydoc \
  --exclude-module test \
  --exclude-module curses \
  --exclude-module xmlrpc \
  --exclude-module doctest \
  --exclude-module idlelib \
  --exclude-module email.test \
  monitor.py

set_plist_key() {
  local key="$1"
  local type="$2"
  local value="$3"
  if "$PLIST_BUDDY" -c "Print :$key" "$PLIST" >/dev/null 2>&1; then
    "$PLIST_BUDDY" -c "Set :$key $value" "$PLIST"
  else
    "$PLIST_BUDDY" -c "Add :$key $type $value" "$PLIST"
  fi
}

set_plist_key "CFBundleIconFile" "string" "MacStats.icns"
set_plist_key "LSUIElement" "bool" "true"
set_plist_key "CFBundleShortVersionString" "string" "1.1.0"
set_plist_key "CFBundleVersion" "string" "1.1.0"
set_plist_key "NSHumanReadableCopyright" "string" "Copyright (c) 2026 Monowar Husain · iMono"

codesign --force --deep --sign - "$APP_BUNDLE"

for vol in /Volumes/MacStats*; do
  if [[ -d "$vol" ]]; then
    hdiutil detach "$vol" -force >/dev/null 2>&1 || true
  fi
done

rm -rf "$DMG_ROOT" "$DMG_PATH" "${DMG_PATH}.sha256"
mkdir -p "$DMG_ROOT"
ditto "$APP_BUNDLE" "$DMG_ROOT/MacStats.app"

if command -v create-dmg >/dev/null 2>&1; then
  create-dmg \
    --volname "MacStats" \
    --volicon "$ROOT_DIR/assets/MacStats.icns" \
    --background "$ROOT_DIR/assets/dmg-background.png" \
    --window-pos 200 120 \
    --window-size 600 360 \
    --icon-size 104 \
    --icon "MacStats.app" 165 185 \
    --hide-extension "MacStats.app" \
    --app-drop-link 435 185 \
    --no-internet-enable \
    "$DMG_PATH" \
    "$DMG_ROOT"
else
  ln -s /Applications "$DMG_ROOT/Applications"
  hdiutil create -volname "MacStats" -srcfolder "$DMG_ROOT" -ov -format UDZO "$DMG_PATH"
fi

rm -rf "$DMG_ROOT"
hdiutil verify "$DMG_PATH"
(cd "$(dirname "$DMG_PATH")" && shasum -a 256 "$(basename "$DMG_PATH")" > "$(basename "$DMG_PATH").sha256")

echo "Built DMG: $(ls -lh "$DMG_PATH" | awk '{print $5, $9}')"
echo "SHA-256:   $(cat "${DMG_PATH}.sha256")"
