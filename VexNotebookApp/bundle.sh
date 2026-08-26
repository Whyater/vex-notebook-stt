#!/bin/bash
# Builds VexNotebookApp and wraps the binary in a proper .app bundle so it
# launches as a real macOS GUI app (dock icon, menu bar, window focus).
set -euo pipefail

cd "$(dirname "$0")"

CONFIG="${1:-debug}"
APP_NAME="VEX Notebook"
BUILD_DIR=".build/${CONFIG}"
APP_DIR="${BUILD_DIR}/${APP_NAME}.app"

if [ "$CONFIG" = "release" ]; then
    swift build -c release
else
    swift build
fi

rm -rf "$APP_DIR"
mkdir -p "${APP_DIR}/Contents/MacOS" "${APP_DIR}/Contents/Resources"

cp "${BUILD_DIR}/VexNotebookApp" "${APP_DIR}/Contents/MacOS/${APP_NAME}"

# Bake in where the Python engine lives so the app can start it itself and the
# user never needs a terminal. Falls back to a search at runtime if this moves.
PROJECT_ROOT="$(cd .. && pwd)"
# The app runs the engine installed by scripts/install_engine.sh, NOT the development
# venv in the source tree. macOS TCC blocks a Finder-launched app from reading
# ~/Desktop, ~/Documents and ~/Downloads, and a headless child can't prompt for
# access — it just hangs. The runtime location is outside all of those.
RUNTIME_DIR="${HOME}/Library/Application Support/VEXNotebook/engine"
PYTHON_PATH="${RUNTIME_DIR}/bin/python3.11"
[ -x "$PYTHON_PATH" ] || PYTHON_PATH="${RUNTIME_DIR}/bin/python3"
ENGINE_PATH="${RUNTIME_DIR}/bin/vex-notebook"
if [ ! -x "$PYTHON_PATH" ]; then
    echo "warning: engine not installed. Run scripts/install_engine.sh first." >&2
fi

if [ -f AppIcon.icns ]; then
    cp AppIcon.icns "${APP_DIR}/Contents/Resources/AppIcon.icns"
    ICON_ENTRY='<key>CFBundleIconFile</key><string>AppIcon</string>'
else
    ICON_ENTRY=''
fi

cat > "${APP_DIR}/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>${APP_NAME}</string>
    <key>CFBundleDisplayName</key><string>${APP_NAME}</string>
    <key>CFBundleIdentifier</key><string>com.vexnotebook.stt</string>
    <key>CFBundleVersion</key><string>0.1.0</string>
    <key>CFBundleShortVersionString</key><string>0.1.0</string>
    <key>CFBundleExecutable</key><string>${APP_NAME}</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    ${ICON_ENTRY}
    <key>LSMinimumSystemVersion</key><string>14.0</string>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSSupportsAutomaticTermination</key><true/>
    <key>VEXEnginePath</key><string>${ENGINE_PATH}</string>
    <key>VEXPythonPath</key><string>${PYTHON_PATH}</string>
    <key>NSMicrophoneUsageDescription</key><string>VEX Notebook records your build sessions so it can transcribe them into engineering notebook entries.</string>
</dict>
</plist>
PLIST

codesign --force --deep --sign - "$APP_DIR" 2>/dev/null || true

echo "Built ${APP_DIR}"
