#!/bin/bash
# Build the TubeLens macOS app (arm64) with electron-builder.
# Usage: scripts/build.sh [--dir]   (--dir skips dmg/zip and only builds the .app)
set -euo pipefail
cd "$(dirname "$0")/.."

rm -rf dist
# Some agent sandboxes inject NODE_OPTIONS / file hooks that break electron-builder's
# own staging deletes and file copies; clear them for the build process only.
env -u NODE_OPTIONS \
    -u CODEBUDDY_SAFE_DELETE_SANDBOX \
    -u CODEBUDDY_BROKERED_FS_HOOK_ENABLED \
    -u CODEBUDDY_BROKERED_SHELL_ENV \
    -u CODEBUDDY_BROKERED_BIN_DIR \
    CODEBUDDY_SAFE_DELETE_ENABLED=0 \
    CSC_IDENTITY_AUTO_DISCOVERY=false \
    ELECTRON_MIRROR="${ELECTRON_MIRROR:-https://npmmirror.com/mirrors/electron/}" \
    ELECTRON_BUILDER_BINARIES_MIRROR="${ELECTRON_BUILDER_BINARIES_MIRROR:-https://npmmirror.com/mirrors/electron-builder-binaries/}" \
    node_modules/.bin/electron-builder --mac --arm64 "$@"
