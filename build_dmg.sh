#!/usr/bin/env bash
set -euo pipefail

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

if [[ ! -f "$ROOT_DIR/assets/MacStats.icns" || ! -f "$ROOT_DIR/assets/menubarTemplate.png" || ! -f "$ROOT_DIR/assets/menubarTemplate@2x.png" ]]; then
  echo "Generating MacStats.icns and menu bar template assets..."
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
set_plist_key "CFBundleShortVersionString" "string" "1.0.0"
set_plist_key "CFBundleVersion" "string" "1.0.0"
set_plist_key "NSHumanReadableCopyright" "string" "Copyright (c) 2026 Monowar Husain · iMono"

codesign --force --deep --sign - "$APP_BUNDLE"

rm -rf "$DMG_ROOT"
mkdir -p "$DMG_ROOT"
ditto "$APP_BUNDLE" "$DMG_ROOT/MacStats.app"
ln -s /Applications "$DMG_ROOT/Applications"

hdiutil create -volname "MacStats" -srcfolder "$DMG_ROOT" -ov -format UDZO "$DMG_PATH"
rm -rf "$DMG_ROOT"

echo "Built DMG: $(ls -lh "$DMG_PATH" | awk '{print $5, $9}')"
